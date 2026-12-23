"""Evidence-bound descriptive evaluation of one completed AirTOp run.

Throughput is an observed count, not declared airport capacity.  Operational
success and unknown measures remain separate from technical process success.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import hashlib
import json
import math
import re
import uuid

from core import read_text, write_json, utc_now, split_fields, decode_atomic
from traffic import rows_by, table_at, time_seconds, format_time, simulation_window
from project_lock import project_operation


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024*1024), b""):
            value.update(block)
    return value.hexdigest()


def trajectory_records(path):
    """Stream original evidence; do not retain every flight's large Profile.

    The digest is computed over the exact bytes parsed in this pass.  Only
    presence of Profile is needed by the declared completion metric.
    """
    required = {"CallSign", "Profile", "BeginTime", "EndTime", "LiftOffTime", "TouchDownTime"}
    selected = required | {"OriginInfo", "DestinationInfo", "DepartureRunway", "ArrivalRunway"}
    digest_value, records, columns, header_seen = hashlib.sha256(), {}, None, False
    with path.open("rb") as source:
        for line_number, raw in enumerate(source):
            digest_value.update(raw)
            line = raw.decode("utf-8-sig" if line_number == 0 else "utf-8").rstrip("\r\n")
            if not line.strip():
                continue
            if line.startswith("#Header:"):
                if header_seen or not line.startswith("#Header:trajectory-version"):
                    raise ValueError("Unsupported trajectory header")
                header_seen = True
                continue
            if line.startswith("#"):
                if columns is None and header_seen:
                    columns = line[1:].split()
                    if len(columns) != len(set(columns)) or not required <= set(columns):
                        raise ValueError("Trajectory schema lacks required event/profile fields")
                continue
            if columns is None:
                raise ValueError("Trajectory records precede their column schema")
            cells = split_fields(line)
            if len(cells) > len(columns):
                raise ValueError("Trajectory row has more fields than its schema")
            record = {}
            for index, column in enumerate(columns):
                if column not in selected:
                    continue
                value = cells[index] if index < len(cells) else ""
                record[column] = "[profile present]" if value and column == "Profile" else decode_atomic(value) if column != "Profile" else ""
            callsign = record["CallSign"]
            if not callsign or callsign in records:
                raise ValueError("Trajectory callsign is missing or duplicated")
            records[callsign] = record
    if columns is None:
        raise ValueError("Trajectory has no recognised schema")
    return records, digest_value.hexdigest()


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except ValueError:
        return None


def optional_time(value):
    if not value:
        return None
    try:
        return time_seconds(value)
    except ValueError:
        return None


def distribution(values):
    if not values:
        return {"status": "unknown", "sample_count": 0, "mean_seconds": None, "p95_seconds": None, "max_seconds": None}
    values = sorted(values)
    return {"status": "observed", "sample_count": len(values), "mean_seconds": round(sum(values)/len(values), 3),
            "p95_seconds": values[max(0, math.ceil(len(values)*.95)-1)], "max_seconds": values[-1],
            "negative_values": "Negative means earlier than the explicit target; not clamped to zero"}


class EvaluationService:
    def __init__(self, bridge):
        self.bridge = bridge

    def contract(self):
        return {"options": {"window_start": "optional AirTOp day HH:MM:SS", "window_end": "optional AirTOp day HH:MM:SS", "bin_minutes": "integer 1..1440, default 60", "airport_id": "optional existing airport ID", "include_flights": "boolean, default true", "max_flights": "integer 0..2000, default 100"},
                "completion_definition": {"departure": "observed LiftOffTime; airport-to-airport additionally requires TouchDownTime", "arrival": "observed TouchDownTime", "enroute": "nonempty Profile with valid BeginTime/EndTime; trajectory ended, destination arrival not asserted"},
                "delay_definition": "Observed event minus an explicit evaluation_targets time from an applied traffic plan; start_time never substitutes for landing/takeoff target",
                "throughput_definition": "Observed LiftOffTime/TouchDownTime within half-open [start,end) windows; movement counts per actual runway",
                "unknown_measures": ["Capacity limit from one run", "Separation compliance or collision absence without dedicated evidence", "Controller workload without its dedicated report and task model", "Unpublished or missing operational targets"],
                "freshness": "Current project revision/current run identity + recorded trajectory hash, with legacy mtime fallback explicitly labelled"}

    def _expectations(self, directory, callsigns):
        """Read user-declared targets from applied plans, never from runtime estimates."""
        plans = []
        for applied in (directory/"traffic_plans").glob("*/applied.json"):
            try:
                receipt = json.loads(read_text(applied))
                plan_path = applied.parent/"plan.json"
                plan = json.loads(read_text(plan_path))
                if digest(plan_path) != (applied.parent/"plan.sha256").read_text(encoding="ascii") or receipt.get("metadata") != plan.get("metadata"):
                    raise ValueError("Applied traffic evidence changed; comparison targets are not trustworthy")
                plans.append((timestamp(receipt.get("applied_at")) or applied.stat().st_mtime, plan, plan_path))
            except (OSError, ValueError, KeyError):
                raise ValueError("Applied traffic evidence is missing, malformed or changed")
        expectations, evidence = {}, []
        for _, plan, plan_path in sorted(plans, key=lambda pair: pair[0]):
            schedule = plan.get("metadata", {}).get("schedule", {})
            if schedule.get("mode") == "replace":
                expectations.clear()
            for entry in schedule.get("flights", []):
                if entry.get("callsign") in callsigns:
                    expectations[entry["callsign"]] = entry
            evidence.append({"relative_path": plan_path.relative_to(directory).as_posix(), "sha256": digest(plan_path)})
        return expectations, evidence

    @project_operation
    def evaluate(self, project_id, options=None):
        options = {} if options is None else options
        allowed = {"window_start", "window_end", "bin_minutes", "airport_id", "include_flights", "max_flights"}
        if not isinstance(options, dict) or set(options)-allowed:
            raise ValueError("Unsupported evaluation options")
        bin_minutes, max_flights = options.get("bin_minutes", 60), options.get("max_flights", 100)
        if type(bin_minutes) is not int or not 1 <= bin_minutes <= 1440 or type(max_flights) is not int or not 0 <= max_flights <= 2000:
            raise ValueError("bin_minutes must be 1..1440 and max_flights 0..2000")
        if "include_flights" in options and type(options["include_flights"]) is not bool:
            raise ValueError("include_flights must be a boolean")
        directory, manifest = self.bridge.manifest(project_id)
        state = self.bridge.get_run_status(project_id)
        unavailable = {"project_id": project_id, "state": "unavailable", "metrics": None,
                       "capacity": {"status": "not_established", "value": None}}
        if state.get("state") in ["running", "queued"]:
            return {**unavailable, "reason": "Wait for the current run to finish"}
        result_path = directory/"results.json"
        if not result_path.exists():
            return {**unavailable, "reason": "No recorded run results"}
        result = json.loads(read_text(result_path))
        if result.get("state") not in ["succeeded", "completed_with_issues"]:
            return {**unavailable, "reason": "Run did not complete with inspectable result evidence", "technical_state": result.get("state")}
        if ("model_revision" in manifest or "model_revision" in result) and manifest.get("model_revision") != result.get("model_revision"):
            return {**unavailable, "state": "stale", "reason": "Model revision changed after this run"}
        if state.get("run_id") and state["run_id"] != result.get("run_id"):
            return {**unavailable, "state": "stale", "reason": "Results belong to another run"}
        completed = timestamp(result.get("completed_at"))
        started = result.get("started_epoch")
        if not isinstance(started, (int, float)) or isinstance(started, bool) or not math.isfinite(started):
            started = timestamp(result.get("started_at"))
        if started is None and completed is not None and isinstance(result.get("elapsed_seconds"), (int, float)):
            started = completed-result["elapsed_seconds"]
        if started is None or completed is None or completed < started:
            return {**unavailable, "reason": "Result lacks a trustworthy run time interval"}
        flight_table = table_at(directory, "FlightPlan")
        if flight_table.path.stat().st_mtime > completed+2:
            return {**unavailable, "state": "stale", "reason": "FlightPlan changed after recorded run"}
        flight_records = rows_by(flight_table, "Callsign")
        flight_records = {key: value for key, value in flight_records.items() if value.get("Active", "true").lower() != "false"}
        expectations, expectation_evidence = self._expectations(directory, set(flight_records))
        project_window = simulation_window(directory/"model.prj")
        window_start = options.get("window_start", project_window["start_time"])
        window_end = options.get("window_end", project_window["end_time"])
        start, end = time_seconds(window_start), time_seconds(window_end)
        if end <= start:
            raise ValueError("Evaluation end must follow start")
        if start < time_seconds(project_window["start_time"]) or end > time_seconds(project_window["end_time"]):
            raise ValueError("Evaluation window must stay inside the simulated window")
        airport = options.get("airport_id")
        if airport is not None:
            airport_table = table_at(directory, "Airport")
            airport_ids = rows_by(airport_table, "ICAOID" if "ICAOID" in airport_table.columns else "ID")
            if not isinstance(airport, str) or airport not in airport_ids:
                raise ValueError("Unknown evaluation airport_id")
        report_root = (directory/"data/report").resolve()
        trajectories, sources, seen_sources = {}, [], set()
        freshness_modes = set()
        for evidence in result.get("trajectories", []):
            relative = evidence.get("relative_path")
            if relative:
                path = (directory/relative).resolve()
            else:
                filename = re.split(r"[\\/]", evidence.get("path", ""))[-1]
                if not re.fullmatch(r"Trajectory_[A-Za-z0-9_.-]+\.csv", filename):
                    return {**unavailable, "reason": "Unusable recorded trajectory path"}
                candidates = list(report_root.rglob(filename))
                if len(candidates) != 1:
                    return {**unavailable, "reason": "Legacy trajectory is absent or ambiguous"}
                path = candidates[0].resolve()
            if not path.is_relative_to(report_root) or path.suffix.lower() != ".csv" or not path.exists():
                return {**unavailable, "reason": "Trajectory is outside this project's report directory or missing"}
            if path in seen_sources:
                continue
            seen_sources.add(path)
            try:
                records, sha = trajectory_records(path)
            except (ValueError, UnicodeError) as error:
                return {**unavailable, "reason": str(error)}
            if evidence.get("sha256"):
                if sha != evidence["sha256"]:
                    return {**unavailable, "state": "stale", "reason": "Recorded trajectory hash changed"}
                freshness_modes.add("recorded_sha256")
            else:
                if not started-2 <= path.stat().st_mtime <= completed+2:
                    return {**unavailable, "state": "stale", "reason": "Legacy trajectory mtime is outside its run interval"}
                freshness_modes.add("legacy_mtime_interval")
            for record in records.values():
                for key in ["BeginTime", "EndTime", "LiftOffTime", "TouchDownTime"]:
                    if record.get(key) and optional_time(record[key]) is None:
                        return {**unavailable, "reason": "Unrecognised trajectory event time: "+key+" for "+record["CallSign"]}
                begin, finish = optional_time(record.get("BeginTime")), optional_time(record.get("EndTime"))
                if begin is not None and finish is not None and finish < begin:
                    return {**unavailable, "reason": "Trajectory EndTime precedes BeginTime for "+record["CallSign"]}
            if set(records) & set(trajectories):
                return {**unavailable, "reason": "Duplicate callsigns across trajectory outputs; choose one run/variant"}
            trajectories.update(records)
            sources.append({"relative_path": path.relative_to(directory).as_posix(), "sha256": sha, "rows": len(records)})
        if not sources:
            return {**unavailable, "reason": "No recorded fresh trajectory evidence"}
        step = bin_minutes*60
        bins = [{"start_time": format_time(value), "end_time": format_time(min(value+step, end)),
                 "departures": 0, "arrivals": 0, "runways": {}} for value in range(start, end, step)]
        movements, flights, phase_counts = [], [], {}
        takeoff_delays, touchdown_delays = [], []
        outside_window, missing_event_count, unknown_start_count = 0, 0, 0
        planned_in_scope = {}
        for callsign, plan in flight_records.items():
            if airport is not None and airport not in [plan.get("OriginInfo"), plan.get("DestinationInfo")]:
                continue
            declared = expectations.get(callsign, {})
            scheduled_start = optional_time(declared.get("start_time") or (plan.get("ReferenceTimeValue") if plan.get("ReferenceTime") == "Departure" else None))
            if scheduled_start is None:
                unknown_start_count += 1
            elif not start <= scheduled_start < end:
                continue
            planned_in_scope[callsign] = plan
            observed = trajectories.get(callsign)
            phase = declared.get("phase") or ("arrival" if plan.get("ArrivalRunway") and not plan.get("DepartureRunway") else "departure" if plan.get("DepartureRunway") else "enroute")
            phase_count = phase_counts.setdefault(phase, {"planned": 0, "completed_requested_events": 0})
            phase_count["planned"] += 1
            lift = optional_time(observed.get("LiftOffTime")) if observed else None
            touch = optional_time(observed.get("TouchDownTime")) if observed else None
            begin = optional_time(observed.get("BeginTime")) if observed else None
            finish = optional_time(observed.get("EndTime")) if observed else None
            ended = bool(observed and observed.get("Profile") and begin is not None and finish is not None and finish >= begin)
            if phase == "arrival":
                complete = touch is not None
            elif phase == "departure":
                complete = lift is not None and (touch is not None if plan.get("ArrivalRunway") else True)
            else:
                complete = ended
            phase_count["completed_requested_events"] += int(complete)
            missing_event_count += int(not complete)
            record = {"callsign": callsign, "phase": phase, "trajectory_observed": observed is not None,
                      "trajectory_ended": ended, "requested_events_completed": complete,
                      "lift_off_time": observed.get("LiftOffTime") or None if observed else None,
                      "touch_down_time": observed.get("TouchDownTime") or None if observed else None,
                      "takeoff_delay_seconds": None, "touchdown_delay_seconds": None}
            for kind, actual, target_key, values in [("takeoff", lift, "takeoff_time", takeoff_delays), ("touchdown", touch, "touchdown_time", touchdown_delays)]:
                target = optional_time(declared.get("evaluation_targets", {}).get(target_key))
                if actual is not None and target is not None:
                    record[kind+"_delay_seconds"] = actual-target
                    values.append(actual-target)
            flights.append(record)
        # Movement throughput includes all observed events in the selected time
        # interval, including flights which entered before that interval.
        for callsign, observed in trajectories.items():
            for kind, key, runway_key, airport_key in [("departure", "LiftOffTime", "DepartureRunway", "OriginInfo"), ("arrival", "TouchDownTime", "ArrivalRunway", "DestinationInfo")]:
                actual = optional_time(observed.get(key))
                if actual is None:
                    continue
                if airport is not None and observed.get(airport_key) != airport:
                    continue
                if not start <= actual < end:
                    outside_window += 1
                    continue
                runway = observed.get(runway_key) or "unknown"
                movements.append({"callsign": callsign, "kind": kind, "time": observed[key], "runway": observed.get(runway_key) or None})
                bucket = bins[(actual-start)//step]
                bucket["departures" if kind == "departure" else "arrivals"] += 1
                per_runway = bucket["runways"].setdefault(runway, {"departures": 0, "arrivals": 0})
                per_runway["departures" if kind == "departure" else "arrivals"] += 1
        arrivals = sum(value["kind"] == "arrival" for value in movements)
        departures = len(movements)-arrivals
        complete_count = sum(value["completed_requested_events"] for value in phase_counts.values())
        planned_count = len(planned_in_scope)
        evaluation = {"project_id": project_id, "run_id": result.get("run_id"), "model_revision": result.get("model_revision"),
                      "state": "evaluated", "generated_at": utc_now(),
                      "technical_run_state": result.get("state"), "procedure_conformance": result.get("procedure_conformance", "not_verified"),
                      "freshness": {"modes": sorted(freshness_modes), "started_epoch": started, "completed_at": result["completed_at"],
                                    "legacy_limit": "mtime fallback does not provide cryptographic binding to original run inputs" if "legacy_mtime_interval" in freshness_modes else None},
                      "window": {"start_time": window_start, "end_time": window_end, "airport_id": airport, "duration_seconds": end-start, "bin_minutes": bin_minutes, "boundary": "[start,end)"},
                      "completion": {"planned_in_scope": planned_count, "completed_requested_events": complete_count,
                                     "requested_event_completion_rate": complete_count/planned_count if planned_count and not unknown_start_count else None,
                                     "missing_requested_events": missing_event_count, "unknown_start_time_count": unknown_start_count,
                                     "by_phase": phase_counts, "definitions": self.contract()["completion_definition"],
                                     "cohort": "Flights whose declared start/entry time is in this window; completion uses all recorded events in the full simulation"},
                      "throughput": {"departures": departures, "arrivals": arrivals, "total_movements": len(movements),
                                     "observed_movements_per_hour": round(len(movements)*3600/(end-start), 4), "bins": bins,
                                     "events_outside_window": outside_window, "interpretation": "Observed throughput under this input; not an airport capacity estimate"},
                      "delays": {"takeoff": distribution(takeoff_delays), "touchdown": distribution(touchdown_delays), "basis": self.contract()["delay_definition"]},
                      "findings": {"warning_count": result.get("warning_count"), "observed_rule_issues": result.get("conformance_findings", []),
                                   "conflict_compliance": {"status": "not_verified", "value": None}, "controller_workload": {"status": "not_verified", "value": None}},
                      "capacity": {"status": "not_established", "value": None, "reason": "Requires defined demand, delay/reliability criteria, repetitions and calibrated constraints"},
                      "evidence": {"result_sha256": digest(result_path), "trajectory_sources": sources, "traffic_plan_sources": expectation_evidence,
                                   "unexpected_trajectory_callsigns": sorted(set(trajectories)-set(flight_records))},
                      "flight_details_total": len(flights), "flights": flights[:max_flights] if options.get("include_flights", True) else [],
                      "flight_details_truncated": len(flights) > max_flights if options.get("include_flights", True) else bool(flights)}
        output = directory/"evaluations"/(uuid.uuid4().hex+".json")
        output.parent.mkdir(parents=True, exist_ok=True)
        write_json(output, evaluation)
        evaluation["artifact_path"] = str(output)
        return evaluation
