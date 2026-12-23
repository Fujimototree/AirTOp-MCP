"""Serial batch runner. Uses the existing guarded per-project runtime worker."""
from pathlib import Path
import argparse
import json
import time
import traceback

from core import Bridge, read_text, utc_now, write_json
from experiments import ExperimentService
from evaluation import EvaluationService
from project_lock import project_lock


def execute(bridge, experiment_id):
    service = ExperimentService(bridge)
    directory = service.batch_dir(experiment_id)
    with project_lock(directory):
        batch = service.status(experiment_id)
        if batch["state"] != "queued":
            raise ValueError("Experiment is not queued or already has a worker")
        batch.update(state="running", started_at=utc_now())
        write_json(directory/"batch.json", batch)
    evaluator = EvaluationService(bridge)
    issues = False
    for index, entry in enumerate(batch["scenarios"]):
        entry.update(state="running", started_at=utc_now())
        batch["active_scenario_index"] = index
        write_json(directory/"batch.json", batch)
        try:
            queued = bridge.start_run(entry["project_id"], batch["estimate_times"], batch["calculate_profiles"])
            entry["run_id"] = queued.get("run_id")
            write_json(directory/"batch.json", batch)
            deadline = time.monotonic()+int(bridge.config.get("run_timeout_seconds", 240))+120
            while True:
                status = bridge.get_run_status(entry["project_id"])
                if status.get("state") not in ["queued", "running"]:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Scenario exceeded its worker supervision deadline; inspect the owned job before retrying")
                time.sleep(.5)
            entry["technical_run_state"] = status.get("state")
            if status.get("state") not in ["succeeded", "completed_with_issues"]:
                raise RuntimeError("Scenario run ended in "+str(status.get("state"))+": "+str(status.get("error", "")))
            evaluation = evaluator.evaluate(entry["project_id"], {"include_flights": False})
            entry["evaluation_state"] = evaluation.get("state")
            entry["evaluation_artifact"] = evaluation.get("artifact_path")
            entry["procedure_conformance"] = evaluation.get("procedure_conformance")
            entry["state"] = "completed" if status.get("state") == "succeeded" and evaluation.get("state") == "evaluated" else "completed_with_issues"
            if evaluation.get("state") != "evaluated":
                entry["evaluation_reason"] = evaluation.get("reason")
            issues |= entry["state"] != "completed" or evaluation.get("procedure_conformance") == "issues_observed"
        except Exception as error:
            entry.update(state="failed", error=str(error))
            issues = True
        entry["completed_at"] = utc_now()
        write_json(directory/"batch.json", batch)
        # A timed-out supervisor may leave its project worker running.  Do not
        # start a second target process while that ownership is unresolved.
        status = bridge.get_run_status(entry["project_id"])
        if status.get("state") in ["queued", "running"]:
            for pending in batch["scenarios"][index+1:]:
                pending.update(state="not_started", reason="Earlier scenario worker is still active; serial execution preserved")
            batch["serial_execution_blocker"] = entry["project_id"]
            break
    batch.update(state="completed_with_issues" if issues else "completed", completed_at=utc_now())
    batch.pop("active_scenario_index", None)
    write_json(directory/"batch.json", batch)
    return service.compare(experiment_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--experiment-id", required=True)
    args = parser.parse_args()
    bridge = Bridge(args.config)
    try:
        execute(bridge, args.experiment_id)
    except BaseException as error:
        service = ExperimentService(bridge)
        directory = service.batch_dir(args.experiment_id)
        batch = service.status(args.experiment_id)
        batch.update(state="failed", error=str(error), completed_at=utc_now())
        write_json(directory/"batch.json", batch)
        traceback.print_exc()
        raise
