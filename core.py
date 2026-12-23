"""Version-aware local AirTOp project operations. Does not modify installations."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from deployment import VERSIONS, diagnose, diagnose_installation, input_manifest, load_config
from project_lock import project_lock


IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_text(path: Path):
    return path.read_text(encoding="utf-8-sig", errors="strict")


def write_json(path: Path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def split_fields(line: str):
    """Split only unescaped top-level semicolons; retain nested escaping."""
    fields, current, escaped = [], [], False
    for char in line:
        if char == ";" and not escaped:
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
        if char == "\\" and not escaped:
            escaped = True
        else:
            escaped = False
    fields.append("".join(current))
    return fields


def encode_atomic(value):
    if isinstance(value, bool):
        return str(value).lower()
    value = str(value)
    if "\x00" in value:
        raise ValueError("NUL is not valid in a project value")
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "\\r").replace("\n", "\\n")


def decode_atomic(value):
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m[1], m[1]), value)


class Table:
    def __init__(self, path: Path):
        self.path = path
        lines = read_text(path).splitlines()
        self.comments = [line for line in lines if line.startswith("#")]
        if len(self.comments) < 2 or not self.comments[0].startswith("#Header:"):
            raise ValueError(f"Unsupported AirTOp table header: {path.name}")
        self.columns = self.comments[1][1:].split()
        self.rows = [split_fields(line) for line in lines if line.strip() and not line.startswith("#")]

    def find(self, key, value):
        index = self.columns.index(key)
        return [row for row in self.rows if len(row) > index and decode_atomic(row[index]) == value]

    def upsert(self, key, value, fields):
        unknown = set(fields) - set(self.columns)
        if unknown:
            raise ValueError(f"Fields absent in this project's {self.path.name}: {sorted(unknown)}")
        matches = self.find(key, value)
        if len(matches) > 1:
            raise ValueError(f"Ambiguous object ID: {value}")
        if matches:
            row = matches[0]
            row.extend([""] * max(0, len(self.columns) - len(row)))
        else:
            row = [""] * len(self.columns)
            self.rows.append(row)
        for name, val in {key: value, **fields}.items():
            row[self.columns.index(name)] = encode_atomic(val)

    def save(self):
        comments = [f"#LineCount={len(self.rows)}" if x.startswith("#LineCount=") else x for x in self.comments]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(comments + [";".join(row) for row in self.rows]) + "\n", encoding="utf-8")


class Bridge:
    def __init__(self, config_path):
        self.config_path = Path(config_path).resolve()
        self.config = load_config(self.config_path)
        self.jobs = Path(self.config["jobs_root"]).resolve()
        self.jobs.mkdir(parents=True, exist_ok=True)

    def installation(self, version):
        if version not in VERSIONS or version not in self.config["installations"]:
            raise ValueError("Choose a configured version: B5 or B54")
        setting = self.config["installations"][version]
        root = Path(setting["source_root"]).resolve()
        metadata = read_text(root / "resources/airtop/metadata/versioninfo.prop")
        if not re.search(r"^version=" + re.escape(VERSIONS[version]) + r"\s*$", metadata, re.M):
            raise ValueError(f"Installation does not match requested version {version}")
        return root, setting

    def inspect_installations(self):
        return diagnose(self.config, check_java=False)

    def doctor(self):
        """Probe configured Java and inspect exact releases without running AirTOp."""
        return diagnose(self.config, check_java=True)

    def project_dir(self, project_id):
        if not IDENTIFIER.fullmatch(project_id):
            raise ValueError("Invalid project ID")
        path = (self.jobs / project_id).resolve()
        if not path.is_relative_to(self.jobs) or not (path / "project.json").exists():
            raise ValueError("Unknown project ID")
        return path

    def manifest(self, project_id):
        directory = self.project_dir(project_id)
        return directory, json.loads(read_text(directory / "project.json"))

    def require_idle(self, directory):
        state = directory / "run.json"
        if state.exists() and json.loads(read_text(state))["state"] in ("queued", "running"):
            raise ValueError("Wait for this project's current run before editing or restarting it")

    def create_project(self, version, label="proof", template="simple"):
        root, _ = self.installation(version)
        if not IDENTIFIER.fullmatch(label) or not IDENTIFIER.fullmatch(template):
            raise ValueError("Use letters, digits, hyphens or underscores for labels/templates")
        sample = root / "resources/airtop/samples" / template
        source_prj = sample.with_suffix(".prj")
        if not sample.is_dir() or not source_prj.is_file():
            raise ValueError("No matching project template and data directory")
        project_id = f"{label[:35]}-{uuid.uuid4().hex[:10]}"
        directory = self.jobs / project_id
        directory.mkdir()
        shutil.copytree(sample, directory / "data")
        prj = read_text(source_prj)
        prj, count = re.subn(r"^projectrootdirectory=.*$", "projectrootdirectory=./data", prj, flags=re.M)
        if count != 1:
            raise ValueError("Expected one projectrootdirectory property")
        (directory / "model.prj").write_text(prj, encoding="utf-8")
        manifest = {"project_id": project_id, "version": version, "release": VERSIONS[version], "template": template, "created_at": utc_now(), "model_revision": uuid.uuid4().hex, "application_validated": False}
        write_json(directory / "project.json", manifest)
        return {**manifest, "project": str(directory / "model.prj")}

    def table(self, directory, manifest, object_type):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", object_type):
            raise ValueError("Invalid object type")
        root, _ = self.installation(manifest["version"])
        matches = list((directory / "data").rglob(object_type + ".csv"))
        if len(matches) == 1:
            return Table(matches[0])
        if len(matches) > 1:
            raise ValueError(f"Ambiguous table: {object_type}")
        default = root / "resources/airtop/profile/default-project"
        matches = list(default.rglob(object_type + ".csv"))
        if len(matches) != 1:
            raise ValueError(f"No unique default schema for {object_type}")
        destination = directory / "data" / matches[0].relative_to(default)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(matches[0], destination)
        return Table(destination)

    def inspect_project(self, project_id):
        directory, manifest = self.manifest(project_id)
        tables = {}
        for kind in ["Airport", "Waypoint", "Polygon", "SectorBlock", "ATCSector", "FlightPlan", "ObjectProperty", "ObjectPropertyWatch"]:
            paths = list((directory / "data").rglob(kind + ".csv"))
            if len(paths) == 1:
                table = Table(paths[0])
                tables[kind] = {"header": table.comments[0], "columns": table.columns, "rows": len(table.rows)}
        return {**manifest, "tables": tables}

    def set_airport_name(self, project_id, airport_id, name):
        directory, manifest = self.manifest(project_id)
        if not name or len(name) > 200:
            raise ValueError("Supply a nonempty name of at most 200 characters")
        with project_lock(directory):
            self.require_idle(directory)
            table = self.table(directory, manifest, "Airport")
            key = "ID" if manifest["version"] == "B54" else "ICAOID"
            if key not in table.columns:
                raise ValueError("Airport schema does not match this adapter")
            if len(table.find(key, airport_id)) != 1:
                raise ValueError("Airport ID must identify one existing airport")
            table.upsert(key, airport_id, {"Name": name})
            table.save()
            from transactions import mark_modified
            revision = mark_modified(directory)
        return {"project_id": project_id, "version": manifest["version"], "identity_field": key, "airport_id": airport_id, "name": name, "model_revision": revision, "application_validated": False}

    def set_adapter_active(self, directory, manifest, adapter_name, active):
        if manifest["version"] == "B5":
            path = directory / "model.prj"
            text = read_text(path)
            key = "simulator.adapter." + adapter_name
            regex = re.compile(r"^(" + re.escape(key) + r"=)([^;\r\n]*)([^\r\n]*)$", re.M)
            text, count = regex.subn(lambda m: m[1] + str(active).lower() + m[3], text)
            if not count:
                text += f"\n{key}={str(active).lower()}\n"
            path.write_text(text, encoding="utf-8")
        else:
            table = self.table(directory, manifest, "AdapterSetting")
            rows = table.find("AdapterName", adapter_name.upper())
            if len(rows) != 1:
                raise ValueError("Missing B54 adapter definition")
            row = rows[0]
            names = row[table.columns.index("FeatureNames")].split()
            values = row[table.columns.index("Setting")].split(r"\;")
            if len(names) != len(values) or "Active" not in names:
                raise ValueError("Inconsistent B54 named adapter settings")
            values[names.index("Active")] = str(active).lower()
            row[table.columns.index("Setting")] = r"\;".join(values)
            table.save()

    def configure_airport_name_watch(self, project_id, step="01:00:00"):
        if not re.fullmatch(r"\d{2}:[0-5]\d:[0-5]\d", step) or step == "00:00:00":
            raise ValueError("Use a nonzero HH:MM:SS step")
        directory, manifest = self.manifest(project_id)
        with project_lock(directory):
            self.require_idle(directory)
            return self._configure_airport_name_watch(directory, manifest, project_id, step)

    def _configure_airport_name_watch(self, directory, manifest, project_id, step):
        prop = self.table(directory, manifest, "ObjectProperty")
        property_fields = {"Property": "Airport.Name", "UserEditable": True}
        # Older B5 samples omit Mode; the legacy property table is Simple.
        if "Mode" in prop.columns:
            property_fields["Mode"] = "Simple"
        prop.upsert("ID", "MCP_AIRPORT_NAME", property_fields)
        prop.save()
        watch = self.table(directory, manifest, "ObjectPropertyWatch")
        fields = {"Active": True, "TimeStepDuration": step, "ObjectProperty": "MCP_AIRPORT_NAME", "GenerateEvent": True, "UserEditable": True}
        if manifest["version"] == "B54":
            fields["OutputMode"] = "File"
        watch.upsert("WatchID", "MCP_AIRPORT_NAME", fields)
        watch.save()
        self.set_adapter_active(directory, manifest, "ObjectPropertyWatchAdapter", True)
        from transactions import mark_modified
        revision = mark_modified(directory)
        return {"project_id": project_id, "version": manifest["version"], "watch_id": "MCP_AIRPORT_NAME", "output_mode": fields.get("OutputMode", "B5 event output"), "adapter_storage": "PRJ" if manifest["version"] == "B5" else "AdapterSetting.csv", "model_revision": revision, "application_validated": False}

    def validate_project_static(self, project_id):
        directory, manifest = self.manifest(project_id)
        errors = []
        airport = self.table(directory, manifest, "Airport")
        key = "ID" if manifest["version"] == "B54" else "ICAOID"
        ids = [decode_atomic(r[airport.columns.index(key)]) for r in airport.rows]
        if len(set(ids)) != len(ids):
            errors.append("Duplicate airport IDs")
        watch_paths = list((directory / "data").rglob("ObjectPropertyWatch.csv"))
        prop_paths = list((directory / "data").rglob("ObjectProperty.csv"))
        if watch_paths and prop_paths:
            watch, props = Table(watch_paths[0]), Table(prop_paths[0])
            available = {decode_atomic(r[props.columns.index("ID")]) for r in props.rows}
            index = watch.columns.index("ObjectProperty")
            for row in watch.rows:
                value = decode_atomic(row[index])
                if value and value not in available:
                    errors.append(f"Watch references missing property: {value}")
        return {"project_id": project_id, "version": manifest["version"], "scope": "airport_ID_and_watch_references_only", "errors": errors, "passed": not errors, "airtop_application_check": "not_run"}

    def start_run(self, project_id, estimate_times=False, calculate_profiles=False):
        directory = self.project_dir(project_id)
        if not isinstance(estimate_times, bool) or not isinstance(calculate_profiles, bool):
            raise ValueError("Preprocessing options must be booleans")
        with project_lock(directory):
            self.require_idle(directory)
            _, manifest = self.manifest(project_id)
            self.installation(manifest["version"])
            readiness = diagnose_installation(self.config, manifest["version"], check_java=True)
            if not readiness["runtime_ready"]:
                raise ValueError(readiness.get("runtime_block_reason", "Target runtime is unverified or disabled"))
            validation = self.validate_project_static(project_id)
            if validation["errors"]:
                raise ValueError(f"Static check failed: {validation['errors']}")
            inputs = input_manifest(directory)
            run_id = uuid.uuid4().hex
            options = {"estimate_times": estimate_times, "calculate_profiles": calculate_profiles,
                       "run_id": run_id, "model_revision": manifest.get("model_revision"),
                       "input_manifest": inputs, "run_inputs_sha256": inputs["sha256"]}
            write_json(directory / "run_options.json", options)
            state = {"state": "queued", "project_id": project_id, "run_id": run_id,
                     "model_revision": manifest.get("model_revision"), "queued_at": utc_now()}
            write_json(directory / "run.json", state)
            worker = Path(__file__).with_name("worker.py")
            env = os.environ.copy()
            temp = Path(self.config["temp_root"])
            temp.mkdir(parents=True, exist_ok=True)
            env.update({key: str(temp) for key in ("TEMP", "TMP", "TMPDIR")})
            env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
            try:
                with (directory / "worker.log").open("ab") as log:
                    proc = subprocess.Popen([sys.executable, str(worker), "--config", str(self.config_path), "--project-id", project_id], stdout=log, stderr=subprocess.STDOUT, env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except BaseException as error:
                write_json(directory / "run.json", {**state, "state": "failed", "error": str(error), "completed_at": utc_now()})
                raise
        return {"project_id": project_id, "state": "queued", "run_id": run_id, "worker_pid": proc.pid}

    def get_run_status(self, project_id):
        directory = self.project_dir(project_id)
        path = directory / "run.json"
        return json.loads(read_text(path)) if path.exists() else {"project_id": project_id, "state": "not_started"}

    def read_results(self, project_id):
        directory = self.project_dir(project_id)
        result = directory / "results.json"
        if not result.exists():
            return {"project_id": project_id, "state": self.get_run_status(project_id)["state"], "results_available": False}
        value = json.loads(read_text(result))
        _, manifest = self.manifest(project_id)
        run = self.get_run_status(project_id)
        reasons = []
        if manifest.get("model_revision") != value.get("model_revision"):
            reasons.append("The project model revision changed after these results")
        if run.get("run_id") is not None and run["run_id"] != value.get("run_id"):
            reasons.append("These results belong to a previous run")
        value["results_available"] = True
        value["current_results"] = not reasons
        value["evidence_binding"] = "run_and_revision" if value.get("run_id") else "legacy_unbound"
        if reasons:
            value["historical_state"] = value.get("state")
            value["state"] = "stale"
            value["stale_reasons"] = reasons
        return value
