"""Owned-project demand scenarios and serial run/evaluation orchestration."""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid

from core import IDENTIFIER, Table, read_text, utc_now, write_json
from project_lock import project_lock
from traffic import TrafficService, SCHEDULE_SCHEMA
from evaluation import EvaluationService


def excluded_input(relative):
    """Exclude known generated output; preserve report control/schema tables."""
    relative = Path(relative)
    parts = relative.parts
    if relative.name.endswith((".lck", ".lock", ".tmp")):
        return True
    if len(parts) >= 2 and parts[:2] in [("data", "meta"), ("data", "events")]:
        return True
    if len(parts) >= 3 and parts[:3] == ("data", "report", "events"):
        return True
    if len(parts) >= 2 and parts[:2] == ("data", "report"):
        return bool(re.fullmatch(r"Trajectory_.*\.csv|.*_(?:model|report)\.csv", relative.name, re.I))
    return False


def model_inputs(directory):
    paths = [directory/"model.prj"]
    paths.extend(path for path in (directory/"data").rglob("*") if path.is_file() and not excluded_input(path.relative_to(directory)))
    if any(not path.resolve().is_relative_to(directory.resolve()) for path in paths):
        raise ValueError("A clone input link leaves its owned project")
    return sorted(paths, key=lambda path: path.relative_to(directory).as_posix())


def snapshot_identity(directory):
    files = [{"path": path.relative_to(directory).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in model_inputs(directory)]
    payload = json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"sha256": hashlib.sha256(payload).hexdigest(), "files": files}


class ExperimentService:
    def __init__(self, bridge):
        self.bridge = bridge

    def contract(self):
        return {"scenarios": {"type": "array", "minItems": 1, "maxItems": 20, "items": {
                    "type": "object", "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 80}, "schedule": SCHEDULE_SCHEMA},
                    "required": ["name", "schedule"], "additionalProperties": False}},
                "workflow": ["create: clone one owned model for each scenario; validate every traffic plan before applying any", "start: asynchronous serial simulation and evaluation", "status: inspect every scenario, including failures", "compare: evidence-bound descriptive comparison"],
                "source_policy": "No changes to the source project or AirTOp installation; generated outputs excluded from scenario clones",
                "runtime_policy": "At most one scenario from this batch executes at a time; unresolved prior worker stops later starts",
                "capacity": "Not established by these descriptive comparisons; no implicit acceptance threshold"}

    def batch_dir(self, experiment_id):
        if not isinstance(experiment_id, str) or not IDENTIFIER.fullmatch(experiment_id):
            raise ValueError("Invalid experiment ID")
        root = (self.bridge.jobs/"_batches").resolve()
        directory = (root/experiment_id).resolve()
        if not directory.is_relative_to(root) or not (directory/"batch.json").exists():
            raise ValueError("Unknown experiment ID")
        return directory

    def clone_project(self, project_id, label="scenario", batch_id=None):
        if not isinstance(label, str) or not IDENTIFIER.fullmatch(label):
            raise ValueError("Clone label must be an ASCII project identifier")
        source, manifest = self.bridge.manifest(project_id)
        with project_lock(source):
            _, manifest = self.bridge.manifest(project_id)
            self.bridge.require_idle(source)
            if manifest["version"] not in ["B5", "B54"]:
                raise ValueError("No verified clone model adapter for this version")
            identity = snapshot_identity(source)
            child_id = label[:35]+"-"+uuid.uuid4().hex[:10]
            target = (self.bridge.jobs/child_id).resolve()
            if not target.is_relative_to(self.bridge.jobs.resolve()) or target.exists():
                raise ValueError("Clone target is not a new owned job")
            target.mkdir()
            try:
                for path in model_inputs(source):
                    relative = path.relative_to(source)
                    destination = target/relative
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, destination)
                text = read_text(target/"model.prj")
                text, count = re.subn(r"^projectrootdirectory=.*$", "projectrootdirectory=./data", text, flags=re.M)
                if count != 1:
                    raise ValueError("Clone requires one projectrootdirectory property")
                # Retain the requested start/end, but reset the current clock.
                def reset_clock(match):
                    cells = match[1].split(";")
                    if len(cells) < 3:
                        raise ValueError("Unsupported simulator.state in clone")
                    cells[1] = cells[0]
                    return "simulator.state="+";".join(cells)
                text = re.sub(r"^simulator\.state=(.*)$", reset_clock, text, flags=re.M)
                (target/"model.prj").write_text(text, encoding="utf-8")
                for path in (target/"data").rglob("FlightPlan.csv"):
                    table = Table(path)
                    cleared = [key for key in ["RouteProfile", "AirspaceProfile", "MergedProfile", "FlightStatus", "ActualOffBlockTime", "ActualTimeAtRunwayEntry", "ActualStartTakeOffRollTime", "ActualTakeOffTime"] if key in table.columns]
                    for row in table.rows:
                        row.extend([""]*max(0, len(table.columns)-len(row)))
                        for key in cleared:
                            row[table.columns.index(key)] = ""
                    table.save()
                child = {"project_id": child_id, "version": manifest["version"], "release": manifest.get("release"),
                         "created_at": utc_now(), "model_revision": uuid.uuid4().hex,
                         "cloned_from": project_id, "source_model_sha256": identity["sha256"],
                         "source_model_revision": manifest.get("model_revision"), "application_validated": False,
                         "scope": "Owned scenario clone; generated run outputs are excluded"}
                if batch_id is not None:
                    child["batch_id"] = batch_id
                write_json(target/"project.json", child)
                write_json(target/"clone_source.json", identity)
            except BaseException:
                # This directory was created exclusively by this call and has
                # never been exposed to a runtime or returned to the caller.
                if target.parent == self.bridge.jobs.resolve():
                    shutil.rmtree(target)
                raise
        return {**child, "project": str(target/"model.prj")}

    def create(self, project_id, label, scenarios):
        if not isinstance(label, str) or not IDENTIFIER.fullmatch(label):
            raise ValueError("Experiment label must be an ASCII identifier")
        if not isinstance(scenarios, list) or not 1 <= len(scenarios) <= 20:
            raise ValueError("Supply between 1 and 20 scenarios")
        payload = json.dumps(scenarios, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(payload) > 25_000_000:
            raise ValueError("Experiment schedules exceed 25 MB total")
        names = set()
        for scenario in scenarios:
            if not isinstance(scenario, dict) or set(scenario) != {"name", "schedule"}:
                raise ValueError("Each scenario needs exactly name and schedule")
            name = scenario["name"]
            if not isinstance(name, str) or not name.strip() or len(name) > 80 or name in names:
                raise ValueError("Scenario names must be unique nonblank strings of at most 80 characters")
            names.add(name)
        source, manifest = self.bridge.manifest(project_id)
        self.bridge.require_idle(source)
        experiment_id = label[:35]+"-"+uuid.uuid4().hex[:10]
        directory = self.bridge.jobs/"_batches"/experiment_id
        directory.mkdir(parents=True)
        write_json(directory/"scenarios.json", scenarios)
        batch = {"experiment_id": experiment_id, "label": label, "source_project_id": project_id,
                 "version": manifest["version"], "state": "preparing", "created_at": utc_now(),
                 "scenarios": [], "execution": "serial", "capacity_claim": "not_established"}
        write_json(directory/"batch.json", batch)
        children, plans = [], []
        traffic = TrafficService(self.bridge)
        try:
            source_hash = None
            for index, scenario in enumerate(scenarios):
                clone = self.clone_project(project_id, f"{label[:25]}-{index+1:02d}", batch_id=experiment_id)
                children.append(clone["project_id"])
                if source_hash is None:
                    source_hash = clone["source_model_sha256"]
                elif source_hash != clone["source_model_sha256"]:
                    raise ValueError("Source model changed between scenario clones")
                planned = traffic.plan(clone["project_id"], scenario["schedule"])
                if planned.get("state") != "planned":
                    raise ValueError("Scenario did not produce a valid traffic plan: "+scenario["name"])
                plans.append((clone["project_id"], planned["plan"]["plan_id"]))
                batch["scenarios"].append({"name": scenario["name"], "project_id": clone["project_id"], "traffic_plan_id": planned["plan"]["plan_id"], "state": "validated"})
            # No scenario is applied or started before every schedule validates.
            for child_id, plan_id in plans:
                traffic.apply(child_id, plan_id)
            batch.update(state="prepared", source_model_sha256=source_hash, prepared_at=utc_now())
            for entry in batch["scenarios"]:
                entry["state"] = "prepared"
            write_json(directory/"batch.json", batch)
        except BaseException as error:
            cleanup_failures = []
            for child_id in children:
                child = (self.bridge.jobs/child_id).resolve()
                try:
                    child_manifest = json.loads(read_text(child/"project.json"))
                    if child.parent != self.bridge.jobs.resolve() or child_manifest.get("batch_id") != experiment_id or child_manifest.get("cloned_from") != project_id:
                        raise ValueError("Cannot establish ownership for validation cleanup")
                    shutil.rmtree(child)
                except BaseException as cleanup_error:
                    cleanup_failures.append({"project_id": child_id, "error": str(cleanup_error)})
            batch.update(state="validation_failed", error=str(error), cleanup_failures=cleanup_failures,
                         created_projects=children, completed_at=utc_now())
            write_json(directory/"batch.json", batch)
            raise ValueError(f"Experiment {experiment_id} validation failed: {error}; no simulations started") from error
        return batch

    def start(self, experiment_id, estimate_times=True, calculate_profiles=True):
        if type(estimate_times) is not bool or type(calculate_profiles) is not bool:
            raise ValueError("Preprocessing options must be booleans")
        directory = self.batch_dir(experiment_id)
        with project_lock(directory):
            batch = json.loads(read_text(directory/"batch.json"))
            if batch["state"] != "prepared":
                raise ValueError("Only a prepared, never-started experiment can start")
            batch.update(state="queued", queued_at=utc_now(), estimate_times=estimate_times, calculate_profiles=calculate_profiles)
            write_json(directory/"batch.json", batch)
            temporary = directory/"tmp"
            temporary.mkdir(exist_ok=True)
            env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                   "TEMP": str(temporary), "TMP": str(temporary), "TMPDIR": str(temporary)}
        # Publish queued before spawning and release the lock: a very fast
        # child must be able to acquire it without racing its parent.
        try:
            with (directory/"worker.log").open("ab") as log:
                process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("experiment_worker.py")), "--config", str(self.bridge.config_path), "--experiment-id", experiment_id],
                                           stdout=log, stderr=subprocess.STDOUT, env=env,
                                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except BaseException as error:
            with project_lock(directory):
                batch = self.status(experiment_id)
                batch.update(state="failed", error=str(error), completed_at=utc_now())
                write_json(directory/"batch.json", batch)
            raise
        # A running child owns subsequent batch state.  PID is diagnostic only;
        # it grants no termination authority and need not be written back.
        return {"experiment_id": experiment_id, "state": "queued", "worker_pid": process.pid, "scenario_count": len(batch["scenarios"])}

    def status(self, experiment_id):
        return json.loads(read_text(self.batch_dir(experiment_id)/"batch.json"))

    def compare(self, experiment_id):
        directory = self.batch_dir(experiment_id)
        batch = self.status(experiment_id)
        if batch["state"] not in ["completed", "completed_with_issues"]:
            return {"experiment_id": experiment_id, "state": "not_ready", "experiment_state": batch["state"], "comparisons": None}
        entries, windows = [], set()
        service = EvaluationService(self.bridge)
        for scenario in batch["scenarios"]:
            try:
                evaluation = service.evaluate(scenario["project_id"], {"include_flights": False})
                if evaluation.get("state") != "evaluated":
                    entries.append({"name": scenario["name"], "project_id": scenario["project_id"], "state": evaluation.get("state"), "reason": evaluation.get("reason"), "metrics": None})
                    continue
                window = evaluation["window"]
                windows.add((window["start_time"], window["end_time"], window["airport_id"]))
                entries.append({"name": scenario["name"], "project_id": scenario["project_id"], "state": "evaluated",
                                "technical_run_state": evaluation["technical_run_state"], "procedure_conformance": evaluation["procedure_conformance"],
                                "completion": evaluation["completion"], "throughput": {key: evaluation["throughput"][key] for key in ["departures", "arrivals", "total_movements", "observed_movements_per_hour"]},
                                "delays": evaluation["delays"], "warning_count": evaluation["findings"]["warning_count"],
                                "evaluation_artifact": evaluation["artifact_path"]})
            except Exception as error:
                entries.append({"name": scenario["name"], "project_id": scenario["project_id"], "state": "evaluation_failed", "error": str(error), "metrics": None})
        result = {"experiment_id": experiment_id, "state": "compared", "generated_at": utc_now(),
                  "source_model_sha256": batch.get("source_model_sha256"), "scenarios": entries,
                  "same_time_window": len(windows) <= 1, "comparable_evaluated_scenarios": sum(entry["state"] == "evaluated" for entry in entries),
                  "capacity": {"status": "not_established", "value": None, "reason": "A demand sweep describes these runs; define acceptance criteria, repeated runs and model calibration before inferring capacity"},
                  "comparison_note": "Different time windows are reported explicitly; rates do not make differently bounded traffic cohorts equivalent"}
        write_json(directory/"comparison.json", result)
        result["artifact_path"] = str(directory/"comparison.json")
        return result
