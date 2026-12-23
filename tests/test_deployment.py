from pathlib import Path
import json
import os
import shutil
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import zipfile

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
from core import Bridge
from deployment import (atomic_json, configure_machine, create_source_archive, diagnose,
                        input_manifest, load_config, runtime_environment, VERSIONS)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        base = PACKAGE.parents[1] / ".local/tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="部署 空格-", dir=base)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def install(self, root, version="B5", release=None):
        metadata = root / "resources/airtop/metadata/versioninfo.prop"
        metadata.parent.mkdir(parents=True)
        metadata.write_text("version=" + (release or VERSIONS[version]) + "\n", encoding="utf-8")
        (root / "airtop.jar").write_bytes(b"test artifact, never executed")
        for kind, columns in (("Airport", "ICAOID Name" if version == "B5" else "ID Name"), ("Waypoint", "ID 2DLocation")):
            path = root / "resources/airtop/profile/default-project" / (kind + ".csv")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#Header:" + kind.lower() + "-version1.0\n#" + columns + "\n#LineCount=0\n", encoding="utf-8")

    def config(self, root=None, extra=None):
        root = root or self.root
        path = root / "config/machine.json"
        value = {"project_root": "..", "jobs_root": "${PROJECT_ROOT}/experiments/jobs",
                 "installations": {"B5": {"source_root": "${PROJECT_ROOT}/软件 安装", "runtime_enabled": False}},
                 "procedure_source_roots": ["${PROJECT_ROOT}/inputs"]}
        if extra:
            value.update(extra)
        atomic_json(path, value)
        return path

    def test_two_relocated_roots_and_chinese_spaces(self):
        first = self.root / "第一台 目录"
        second = self.root / "第二台 不同目录"
        self.install(first / "软件 安装")
        first_config = self.config(first)
        shutil.copytree(first, second)
        first_loaded = load_config(first_config, environment={})
        second_loaded = load_config(second / "config/machine.json", environment={})
        self.assertEqual(Path(first_loaded["jobs_root"]), first / "experiments/jobs")
        self.assertEqual(Path(second_loaded["installations"]["B5"]["source_root"]), second / "软件 安装")
        self.assertNotIn(str(first), json.dumps(second_loaded))
        self.assertTrue(diagnose(second_loaded, check_java=False)["installations"][0]["recognized_adapter"])

    def test_explicit_environment_overrides_only_paths(self):
        path = self.config()
        override = self.root / "指定 安装"
        value = load_config(path, environment={"AIRTOP_B5_SOURCE_ROOT": str(override), "AIRTOP_JOBS_ROOT": str(self.root / "独立jobs"), "AIRTOP_B5_RUNTIME_ENABLED": "true"})
        self.assertEqual(value["installations"]["B5"]["source_root"], str(override))
        self.assertFalse(value["installations"]["B5"]["runtime_enabled"])

    def test_unresolved_variable_and_nonboolean_enable_are_rejected(self):
        path = self.config(extra={"jobs_root": "${NOT_DEFINED}/jobs"})
        with self.assertRaisesRegex(ValueError, "Unresolved"):
            load_config(path, environment={})
        value = json.loads(path.read_text(encoding="utf-8"))
        value["jobs_root"] = "jobs"
        value["installations"]["B5"]["runtime_enabled"] = "false"
        atomic_json(path, value)
        with self.assertRaisesRegex(ValueError, "JSON boolean"):
            load_config(path, environment={})

    def test_unknown_release_is_read_only_and_cannot_create_projects(self):
        root = self.root / "软件 安装"
        self.install(root, release="2026.5.2.2")
        bridge = Bridge(self.config())
        diagnostic = bridge.inspect_installations()["installations"][0]
        self.assertEqual(diagnostic["mode"], "read_only_diagnostics")
        self.assertFalse(diagnostic["runtime_ready"])
        with self.assertRaisesRegex(ValueError, "does not match"):
            bridge.create_project("B5")

    def test_b54_execution_stays_blocked_even_if_enabled(self):
        self.install(self.root / "正式 安装", version="B54")
        value = {"installations": {"B54": {"source_root": str(self.root / "正式 安装"), "runtime_enabled": True}}}
        diagnostic = diagnose(load_config(self.config(extra=value)), check_java=False)["installations"][0]
        self.assertFalse(diagnostic["runtime_ready"])
        self.assertIn("not been validated", diagnostic["runtime_block_reason"])

    def test_configuration_write_is_idempotent_and_retains_backup(self):
        path = self.root / "config.json"
        atomic_json(path, {"before": 1})
        before = path.read_bytes()
        changed = atomic_json(path, {"after": 2}, backup=True)
        self.assertEqual(Path(changed["backup"]).read_bytes(), before)
        unchanged = atomic_json(path, {"after": 2}, backup=True)
        self.assertFalse(unchanged["changed"])
        self.assertEqual(len(list(self.root.glob("config.json.before-*"))), 1)

    def test_bootstrap_generates_only_local_connections_and_runtime_state(self):
        package = self.root / "可搬运 插件"
        package.mkdir()
        installation = self.root / "本机 安装"
        self.install(installation)
        result = configure_machine(self.root, {"B5": str(installation)}, package=package, python=sys.executable)
        before = [item["path"] for item in result["writes"]]
        self.assertTrue(all(Path(path).is_relative_to(self.root) for path in before))
        config = load_config(result["config"])
        state = runtime_environment(config, "B5")
        for key in ("TEMP", "TMP", "TMPDIR", "PIP_CACHE_DIR"):
            self.assertTrue(Path(state["env"][key]).is_relative_to(self.root))
        connection = json.loads(Path(result["connection"]).read_text(encoding="utf-8"))
        self.assertEqual(connection["mcpServers"]["airtop"]["args"][-1], result["config"])
        codex = tomllib.loads(Path(result["codex_connection"]).read_text(encoding="utf-8"))["mcp_servers"]["airtop"]
        for key in ("command", "args", "cwd", "env"):
            self.assertEqual(codex[key], connection["mcpServers"]["airtop"][key])
        repeat = configure_machine(self.root, {"B5": str(installation)}, package=package, python=sys.executable)
        self.assertFalse(any(item["changed"] for item in repeat["writes"]))

    def test_source_archive_excludes_licenses_application_jobs_and_machine_settings(self):
        package = self.root / "plugin"
        package.mkdir()
        (package / "server.py").write_text("# authored server\n", encoding="utf-8")
        (package / "config.local.json").write_text("{}", encoding="utf-8")
        (package / "config.local.json.before-123").write_text("{}", encoding="utf-8")
        (package / "LICENSE").write_text("Source license", encoding="utf-8")
        (package / "experiments/jobs/test").mkdir(parents=True)
        (package / "experiments/jobs/test/project.json").write_text("{}", encoding="utf-8")
        (package / "config").mkdir()
        (package / "config/mcp.local.json").write_text("{}", encoding="utf-8")
        (package / "license.lic").write_bytes(b"license")
        (package / "airtop.jar").write_bytes(b"application")
        (package / ".venv").mkdir()
        (package / ".venv/fixture.py").write_text("# dependency", encoding="utf-8")
        output = self.root / "dist/plugin.zip"
        create_source_archive(output, package, self.root)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.namelist(), ["airtop-mcp/LICENSE", "airtop-mcp/server.py"])

    def test_input_identity_excludes_reports_but_changes_for_model_edits(self):
        job = self.root / "job"
        (job / "data/report").mkdir(parents=True)
        (job / "model.prj").write_text("a=1", encoding="utf-8")
        (job / "data/FlightPlan.csv").write_text("flight=1", encoding="utf-8")
        before = input_manifest(job)["sha256"]
        (job / "data/report/result.csv").write_text("result", encoding="utf-8")
        self.assertEqual(input_manifest(job)["sha256"], before)
        (job / "data/FlightPlan.csv").write_text("flight=2", encoding="utf-8")
        self.assertNotEqual(input_manifest(job)["sha256"], before)

    def test_results_are_marked_stale_after_revision_or_new_run(self):
        bridge = Bridge(self.config())
        directory = bridge.jobs / "fixture"
        directory.mkdir()
        atomic_json(directory / "project.json", {"project_id": "fixture", "version": "B5", "model_revision": "revision2"})
        atomic_json(directory / "results.json", {"state": "succeeded", "run_id": "old", "model_revision": "revision1"})
        atomic_json(directory / "run.json", {"state": "queued", "run_id": "new"})
        result = bridge.read_results("fixture")
        self.assertEqual(result["state"], "stale")
        self.assertFalse(result["current_results"])
        self.assertEqual(len(result["stale_reasons"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
