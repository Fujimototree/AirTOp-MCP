from pathlib import Path
from datetime import datetime, timezone
import copy
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
from core import Bridge, Table, encode_atomic, write_json
from traffic import TrafficService, time_seconds, format_time, serialize
from evaluation import EvaluationService, trajectory_records
from experiments import ExperimentService
from experiment_worker import execute as execute_experiment
from approach_encoding import encode_connections


class TrafficEvaluationTests(unittest.TestCase):
    def setUp(self):
        # A self-contained schema snapshot keeps tests portable; no AirTOp
        # installation or prior experiment directory is required by this suite.
        self.temp = tempfile.TemporaryDirectory(prefix="airtop-traffic-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root/"jobs"/"unit-test"
        (self.job/"data").mkdir(parents=True)
        self.schemas = json.loads((PACKAGE/"tests/fixtures/traffic_b5_schema.json").read_text(encoding="utf-8"))["tables"]
        write_json(self.job/"project.json", {"project_id": "unit-test", "version": "B5"})
        (self.job/"model.prj").write_text("projectrootdirectory=./data\nsimulator.state=1 03\\:00\\:00;1 03\\:00\\:00;1 04\\:30\\:00;;None;00\\:00\\:01;true\n", encoding="utf-8")
        self.write_table("Airport", [{"ICAOID": "APT", "DisableGround": "true"}, {"ICAOID": "OTHER"}])
        self.write_table("AircraftType", [{"Name": "A320"}, {"Name": "B738"}])
        self.write_table("Aircraft", [{"Registration": "OLDREG", "AircraftTypeAsString": "A320"}])
        self.write_table("FlightPlan", [{"Active": "true", "Callsign": "OLD", "Aircraft": "OLDREG", "ReferenceTime": "Departure", "ReferenceTimeValue": "1 03:10:00", "Routing": "ENR", "WaypointList": "P1,,,P2,,", "RequestedFlightLevel": "FL100", "FlightStatus": "Terminated", "RouteProfile": "OLD_PROFILE"}])
        self.write_table("Waypoint", [{"ID": "P1"}, {"ID": "P2"}])
        self.write_table("Runway", [{"ID": "RW07", "Airport": "APT"}, {"ID": "RW25", "Airport": "APT"}, {"ID": "OTHER07", "Airport": "OTHER"}])
        self.write_table("SID", [{"ID": "SID07", "Airport": "APT", "RunwayList": "RW07", "Active": "true"}])
        self.write_table("ApproachLeg", [{"ID": "APP25", "ToRunway": "RW25", "Active": "true"}])
        self.write_table("Routing", [{"ID": "DEP", "Structure": "APT P1 P2"}, {"ID": "ARR", "Structure": "P1 P2 APT"}, {"ID": "ENR", "Structure": "P1 P2"}])
        installation = self.root/"installation"
        metadata = installation/"resources/airtop/metadata"
        metadata.mkdir(parents=True)
        (metadata/"versioninfo.prop").write_text("version=2.3.29B5\n", encoding="utf-8")
        (installation/"airtop.jar").write_bytes(b"synthetic identity-only test fixture; not executable")
        config = self.root/"config.json"
        write_json(config, {"jobs_root": str(self.root/"jobs"), "installations": {"B5": {"source_root": str(installation), "runtime_enabled": False}}})
        self.bridge = Bridge(config)
        self.traffic = TrafficService(self.bridge)
        self.evaluation = EvaluationService(self.bridge)

    def write_table(self, kind, records, path=None):
        path = path or self.job/"data"/(kind+".csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        comments = self.schemas[kind]["comments"]
        columns = comments[1][1:].split()
        comments = [f"#LineCount={len(records)}" if line.startswith("#LineCount=") else line for line in comments]
        path.write_text("\n".join(comments+[";".join(encode_atomic(record.get(column, "")) for column in columns) for record in records])+"\n", encoding="utf-8")
        return path

    def flight(self, phase="departure", callsign="NEW", registration="NEWREG"):
        result = {"callsign": callsign, "registration": registration, "aircraft_type": "A320", "phase": phase, "start_time": "1 03:15:00", "routing_id": {"departure": "DEP", "arrival": "ARR", "enroute": "ENR"}[phase], "requested_flight_level": "FL100"}
        if phase == "departure":
            result.update(origin_airport="APT", departure_runway="RW07", sid_id="SID07")
        elif phase == "arrival":
            result.update(destination_airport="APT", arrival_runway="RW25", approach_leg_id="APP25")
        return result

    def schedule(self, flights=None, mode="replace"):
        return {"schema_version": "1.0", "mode": mode, "flights": flights or [self.flight()]}

    def test_shipped_aircraft_type_suffix_and_linked_code_resolve_by_haul(self):
        self.write_table("AircraftType", [{"Name": "A320(SHORT)", "LinkedNames": "EA32(SHORT)"}, {"Name": "A320(LONG)", "LinkedNames": "EA32(LONG)"}])
        short = self.traffic.plan("unit-test", self.schedule())
        self.assertEqual(short["plan"]["metadata"]["resolved_flights"][0]["resolved_aircraft_type_profile"], "A320(SHORT)")
        flight = {**self.flight(), "aircraft_type": "EA32", "haul": "LONG"}
        long = self.traffic.plan("unit-test", self.schedule([flight]))
        self.assertEqual(long["plan"]["metadata"]["resolved_flights"][0]["resolved_aircraft_type_profile"], "A320(LONG)")

    def apply(self, schedule=None):
        result = self.traffic.plan("unit-test", schedule or self.schedule())
        self.assertEqual(result["state"], "planned")
        return self.traffic.apply("unit-test", result["plan"]["plan_id"])

    def record_run(self, records, hash_evidence=True):
        start = time.time()-1
        path = self.write_table("Trajectory", records, self.job/"data/report/Trajectory_model.csv")
        completed = time.time()+.01
        manifest = json.loads((self.job/"project.json").read_text(encoding="utf-8"))
        evidence = {"relative_path": path.relative_to(self.job).as_posix(), "path": str(path), "rows": len(records)}
        if hash_evidence:
            evidence["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        result = {"state": "succeeded", "run_id": "run-1", "model_revision": manifest.get("model_revision"), "started_epoch": start,
                  "completed_at": datetime.fromtimestamp(completed, timezone.utc).isoformat(), "elapsed_seconds": completed-start,
                  "trajectories": [evidence], "warning_count": 1, "conformance_findings": [{"code": "APPROACH_SPEED_LIMIT"}], "procedure_conformance": "issues_observed"}
        write_json(self.job/"results.json", result)
        write_json(self.job/"run.json", {"state": "succeeded", "run_id": "run-1"})
        return result, path

    def trajectory(self, callsign="NEW", **fields):
        return {"CallSign": callsign, "Profile": "nonempty-profile-evidence", "BeginTime": "1 03:15:00", "EndTime": "1 03:35:00", **fields}

    def test_preview_is_nonmutating_and_clears_runtime_profiles(self):
        original = (self.job/"data/FlightPlan.csv").read_bytes()
        plan = self.traffic.plan("unit-test", self.schedule())["plan"]
        self.assertEqual((self.job/"data/FlightPlan.csv").read_bytes(), original)
        staged = Table(self.job/"traffic_plans"/plan["plan_id"]/"staged/data/FlightPlan.csv")
        self.assertEqual(len(staged.rows), 1)
        values = dict(zip(staged.columns, staged.rows[0]))
        self.assertEqual(values["WaypointList"], "P1,,,P2,,")
        for field in ["RouteProfile", "MergedProfile", "FlightStatus", "ArrivalTime"]:
            self.assertEqual(values[field], "")

    def test_departure_arrival_enroute_same_plan(self):
        flights = [self.flight("departure", "DEP1", "REG1"), self.flight("arrival", "ARR1", "REG2"), self.flight("enroute", "ENR1", "REG3")]
        self.apply(self.schedule(flights))
        table = Table(self.job/"data/FlightPlan.csv")
        self.assertEqual(len(table.rows), 3)
        self.assertEqual(len(Table(self.job/"data/Aircraft.csv").rows), 4)

    def test_merge_rejects_existing_callsign_or_used_aircraft(self):
        for flight in [self.flight(callsign="OLD"), self.flight(registration="OLDREG")]:
            with self.assertRaisesRegex(ValueError, "Merge collision"):
                self.traffic.plan("unit-test", self.schedule([flight], "merge"))

    def test_merge_adds_without_overwriting_and_replace_is_explicit(self):
        self.apply(self.schedule(mode="merge"))
        self.assertEqual(len(Table(self.job/"data/FlightPlan.csv").rows), 2)
        self.assertEqual(len(Table(self.job/"data/FlightPlan.csv").find("Callsign", "OLD")), 1)
        self.apply(self.schedule([self.flight(callsign="ONLY", registration="ONLYREG")], "replace"))
        self.assertEqual(len(Table(self.job/"data/FlightPlan.csv").rows), 1)

    def test_duplicates_unknown_types_and_wrong_airport_are_rejected(self):
        duplicated = self.schedule([self.flight(), self.flight()])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.traffic.plan("unit-test", duplicated)
        for changes, message in [({"aircraft_type": "UNKNOWN"}, "AircraftType"), ({"departure_runway": "OTHER07"}, "wrong-airport"), ({"sid_id": "MISSING"}, "SID"), ({"routing_id": "MISSING"}, "Routing")]:
            flight = self.flight(); flight.update(changes)
            with self.assertRaisesRegex(ValueError, message):
                self.traffic.plan("unit-test", self.schedule([flight]))

    def test_strict_fields_units_and_clock_validation(self):
        for changes in [{"requested_flight_level": "3000m"}, {"start_time": "1 29:00:00"}, {"start_time": "1 02:00:00"}, {"unrecognised": True}]:
            flight = self.flight(); flight.update(changes)
            with self.assertRaises(Exception):
                self.traffic.plan("unit-test", self.schedule([flight]))

    def test_complex_routing_and_implicit_airport_bindings_are_rejected(self):
        self.write_table("Routing", [{"ID": "DEP", "Structure": "APT (P1|P2)"}])
        with self.assertRaisesRegex(ValueError, "flat Routing"):
            self.traffic.plan("unit-test", self.schedule())
        with self.assertRaisesRegex(ValueError, "no airport"):
            value = self.flight("enroute"); value["origin_airport"] = "APT"
            self.traffic.plan("unit-test", self.schedule([value]))

    def test_b54_is_not_silently_promoted(self):
        write_json(self.job/"project.json", {"project_id": "unit-test", "version": "B54"})
        self.assertEqual(self.traffic.plan("unit-test", self.schedule())["state"], "blocked")

    def test_tampered_plan_input_and_repeat_apply_are_rejected(self):
        plan = self.traffic.plan("unit-test", self.schedule())["plan"]
        path = self.job/"data/Aircraft.csv"
        path.write_text(path.read_text(encoding="utf-8")+"#changed\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.traffic.apply("unit-test", plan["plan_id"])
        applied = self.apply()
        with self.assertRaisesRegex(ValueError, "already applied"):
            self.traffic.apply("unit-test", applied["plan_id"])

    def test_pattern_crosses_midnight_without_reusing_identities(self):
        template = self.flight("arrival")
        for key in ["callsign", "registration", "start_time"]:
            template.pop(key)
        result = self.traffic.generate({"flight": template, "count": 3, "interval_seconds": 90, "start_time": "1 23:59:00", "callsign_prefix": "ARR", "registration_prefix": "REG", "mode": "replace"})
        entries = result["schedule"]["flights"]
        self.assertEqual([entry["start_time"] for entry in entries], ["1 23:59:00", "2 00:00:30", "2 00:02:00"])
        self.assertEqual(len({entry["callsign"] for entry in entries}), 3)
        self.assertEqual(time_seconds(format_time(86500)), 86500)

    def test_window_update_preserves_other_simulator_fields(self):
        schedule = self.schedule()
        schedule["simulation_window"] = {"start_time": "1 03:05:00", "end_time": "2 00:30:00"}
        self.apply(schedule)
        text = (self.job/"model.prj").read_text(encoding="utf-8")
        self.assertIn("1 03\\:05\\:00;1 03\\:05\\:00;2 00\\:30\\:00;;None;00\\:00\\:01;true", text)

    def test_evaluation_observes_events_and_explicit_delay_targets(self):
        flight = self.flight()
        flight["evaluation_targets"] = {"takeoff_time": "1 03:16:00"}
        self.apply(self.schedule([flight]))
        self.record_run([self.trajectory(LiftOffTime="1 03:17:00", DepartureRunway="RW07", OriginInfo="APT")])
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["state"], "evaluated")
        self.assertEqual(result["completion"]["requested_event_completion_rate"], 1)
        self.assertEqual(result["throughput"]["departures"], 1)
        self.assertEqual(result["throughput"]["arrivals"], 0)
        self.assertEqual(result["delays"]["takeoff"]["mean_seconds"], 60)
        self.assertIsNone(result["delays"]["touchdown"]["mean_seconds"])
        self.assertEqual(result["capacity"]["status"], "not_established")
        self.assertEqual(result["procedure_conformance"], "issues_observed")
        self.assertTrue(Path(result["artifact_path"]).exists())

    def test_no_landing_target_does_not_turn_entry_time_into_delay(self):
        self.apply(self.schedule([self.flight("arrival")]))
        self.record_run([self.trajectory(TouchDownTime="1 03:35:00", ArrivalRunway="RW25", DestinationInfo="APT")])
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["throughput"]["arrivals"], 1)
        self.assertEqual(result["delays"]["touchdown"]["status"], "unknown")
        self.assertEqual(result["delays"]["touchdown"]["sample_count"], 0)

    def test_missing_trajectory_event_is_not_completed(self):
        self.apply(self.schedule([self.flight("arrival")]))
        self.record_run([self.trajectory()])
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["completion"]["requested_event_completion_rate"], 0)
        self.assertEqual(result["completion"]["missing_requested_events"], 1)

    def test_model_revision_run_identity_and_output_hash_guard(self):
        self.apply()
        result, path = self.record_run([self.trajectory(LiftOffTime="1 03:17:00")])
        path.write_text(path.read_text(encoding="utf-8")+"#tampered\n", encoding="utf-8")
        self.assertEqual(self.evaluation.evaluate("unit-test")["state"], "stale")
        self.record_run([self.trajectory(LiftOffTime="1 03:17:00")])
        manifest = json.loads((self.job/"project.json").read_text(encoding="utf-8")); manifest["model_revision"] = "changed"
        write_json(self.job/"project.json", manifest)
        self.assertEqual(self.evaluation.evaluate("unit-test")["state"], "stale")

    def test_window_uses_event_time_and_half_open_end(self):
        self.apply(self.schedule([self.flight("arrival")]))
        self.record_run([self.trajectory(TouchDownTime="1 04:00:00", ArrivalRunway="RW25", DestinationInfo="APT")])
        result = self.evaluation.evaluate("unit-test", {"window_start": "1 03:00:00", "window_end": "1 04:00:00", "bin_minutes": 30})
        self.assertEqual(result["throughput"]["arrivals"], 0)
        self.assertEqual(result["throughput"]["events_outside_window"], 1)
        result = self.evaluation.evaluate("unit-test", {"window_start": "1 04:00:00", "window_end": "1 04:30:00"})
        self.assertEqual(result["throughput"]["arrivals"], 1)
        self.assertEqual(result["completion"]["planned_in_scope"], 0)

    def test_legacy_relocated_evidence_is_scoped_to_current_job(self):
        self.apply()
        result, _ = self.record_run([self.trajectory(LiftOffTime="1 03:17:00")], hash_evidence=False)
        result["trajectories"][0].pop("relative_path")
        result["trajectories"][0]["path"] = r"E:\oldcomputer\reports\Trajectory_model.csv"
        write_json(self.job/"results.json", result)
        evaluation = self.evaluation.evaluate("unit-test")
        self.assertEqual(evaluation["state"], "evaluated")
        self.assertEqual(evaluation["freshness"]["modes"], ["legacy_mtime_interval"])

    def test_unavailable_results_and_stale_flight_inputs_are_not_zero_metrics(self):
        self.assertIsNone(self.evaluation.evaluate("unit-test")["metrics"])
        self.apply()
        self.record_run([self.trajectory(LiftOffTime="1 03:17:00")])
        later = time.time()+10
        os.utime(self.job/"data/FlightPlan.csv", (later, later))
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["state"], "stale")
        self.assertIsNone(result["metrics"])

    def write_branching_approach(self, wrong_runway=False, cycle=False):
        self.write_table("ApproachLeg", [{"ID": "ENTRY", "Active": "true"}, {"ID": "LEFT", "Active": "true"}, {"ID": "RIGHT", "Active": "true", "ToRunway": "RW07" if wrong_runway else "RW25"}, {"ID": "FINAL", "Active": "true", "ToRunway": "RW25"}])
        table = Table(self.job/"data/ApproachLeg.csv")
        for leg_id, successors in [("ENTRY", ["LEFT", "RIGHT"]), ("LEFT", ["ENTRY" if cycle else "FINAL"])]:
            table.find("ID", leg_id)[0][table.columns.index("ToLegList")] = encode_connections("B5", [{"leg_id": value} for value in successors])
        table.save()

    def test_every_approach_branch_must_reach_selected_runway(self):
        self.write_branching_approach()
        flight = self.flight("arrival"); flight["approach_leg_id"] = "ENTRY"
        plan = self.traffic.plan("unit-test", self.schedule([flight]))["plan"]
        self.assertEqual(plan["metadata"]["resolved_flights"][0]["resolved_approach_legs"], ["ENTRY", "FINAL", "LEFT", "RIGHT"])
        self.write_branching_approach(wrong_runway=True)
        with self.assertRaisesRegex(ValueError, "different arrival runway"):
            self.traffic.plan("unit-test", self.schedule([flight]))

    def test_approach_cycle_or_unknown_manoeuvre_is_not_silently_bound(self):
        self.write_branching_approach(cycle=True)
        flight = self.flight("arrival"); flight["approach_leg_id"] = "ENTRY"
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.traffic.plan("unit-test", self.schedule([flight]))
        self.write_branching_approach()
        table = Table(self.job/"data/ApproachLeg.csv")
        index = table.columns.index("ToLegList")
        row = table.find("ID", "ENTRY")[0]
        row[index] = row[index].replace(",None,", ",Vectoring,", 1)
        table.save()
        with self.assertRaisesRegex(ValueError, "manoeuvre"):
            self.traffic.plan("unit-test", self.schedule([flight]))

    def test_changed_evaluation_target_evidence_is_rejected(self):
        flight = self.flight(); flight["evaluation_targets"] = {"takeoff_time": "1 03:16:00"}
        receipt = self.apply(self.schedule([flight]))
        self.record_run([self.trajectory(LiftOffTime="1 03:17:00")])
        path = self.job/"traffic_plans"/receipt["plan_id"]/"plan.json"
        value = json.loads(path.read_text(encoding="utf-8")); value["metadata"]["schedule"]["flights"][0]["evaluation_targets"]["takeoff_time"] = "1 03:17:00"
        write_json(path, value)
        with self.assertRaisesRegex(ValueError, "traffic evidence"):
            self.evaluation.evaluate("unit-test")

    def test_batch_clones_preserve_report_input_and_exclude_generated_output(self):
        report = self.job/"data/report"
        report.mkdir()
        (report/"AirportControllerTask.csv").write_text("control-input", encoding="utf-8")
        (report/"Trajectory_model.csv").write_text("old-output", encoding="utf-8")
        (self.job/"data/meta").mkdir(); (self.job/"data/meta/model_simlog.csv").write_text("old-log", encoding="utf-8")
        original = (self.job/"data/FlightPlan.csv").read_bytes()
        service = ExperimentService(self.bridge)
        clone = service.clone_project("unit-test", "clone")
        child = self.bridge.project_dir(clone["project_id"])
        self.assertEqual((child/"data/report/AirportControllerTask.csv").read_text(encoding="utf-8"), "control-input")
        self.assertFalse((child/"data/report/Trajectory_model.csv").exists())
        self.assertFalse((child/"data/meta").exists())
        table = Table(child/"data/FlightPlan.csv")
        self.assertEqual(table.rows[0][table.columns.index("RouteProfile")], "")
        self.assertEqual((self.job/"data/FlightPlan.csv").read_bytes(), original)

    def test_invalid_batch_validates_all_without_running_and_cleans_owned_clones(self):
        service = ExperimentService(self.bridge)
        bad = self.flight(); bad["aircraft_type"] = "MISSING"
        with patch.object(self.bridge, "start_run") as start:
            with self.assertRaisesRegex(ValueError, "no simulations started"):
                service.create("unit-test", "invalid", [{"name": "valid", "schedule": self.schedule()}, {"name": "invalid", "schedule": self.schedule([bad])}])
            start.assert_not_called()
        jobs = [value.name for value in self.bridge.jobs.iterdir() if value.is_dir() and value.name != "_batches"]
        self.assertEqual(jobs, ["unit-test"])
        record = next((self.bridge.jobs/"_batches").rglob("batch.json"))
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["state"], "validation_failed")

    def test_batch_public_workflow_serially_invokes_runs_and_compares_evidence(self):
        service = ExperimentService(self.bridge)
        batch = service.create("unit-test", "demand", [{"name": "baseline", "schedule": self.schedule()}, {"name": "more", "schedule": self.schedule([self.flight(callsign="A", registration="AR"), self.flight(callsign="B", registration="BR")])}])
        self.assertEqual(batch["state"], "prepared")
        calls = []
        def fake_run(project_id, *args):
            calls.append(project_id)
            previous = self.job
            try:
                self.job = self.bridge.project_dir(project_id)
                table = Table(self.job/"data/FlightPlan.csv")
                names = [row[table.columns.index("Callsign")] for row in table.rows]
                self.record_run([self.trajectory(value, LiftOffTime="1 03:17:00", DepartureRunway="RW07", OriginInfo="APT") for value in names])
            finally:
                self.job = previous
            return {"run_id": "run-1", "state": "queued"}
        with patch("experiments.subprocess.Popen", return_value=SimpleNamespace(pid=12345)):
            started = service.start(batch["experiment_id"])
        self.assertEqual(started["state"], "queued")
        with patch.object(self.bridge, "start_run", side_effect=fake_run):
            result = execute_experiment(self.bridge, batch["experiment_id"])
        self.assertEqual(calls, [scenario["project_id"] for scenario in batch["scenarios"]])
        self.assertEqual([scenario["throughput"]["departures"] for scenario in result["scenarios"]], [1, 2])
        self.assertEqual(result["capacity"]["status"], "not_established")
        self.assertTrue(result["same_time_window"])
        self.assertEqual(service.status(batch["experiment_id"])["state"], "completed_with_issues")

    def test_metadata_only_targets_still_have_reviewable_applied_evidence(self):
        self.apply()
        schedule = self.schedule()
        schedule["flights"][0]["evaluation_targets"] = {"takeoff_time": "1 03:20:00"}
        plan = self.traffic.plan("unit-test", schedule)["plan"]
        self.assertEqual(plan["files"], [])
        self.traffic.apply("unit-test", plan["plan_id"])
        self.record_run([self.trajectory(LiftOffTime="1 03:17:00")])
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["delays"]["takeoff"]["mean_seconds"], -180)

    def test_batch_marks_every_failure_and_continues_later_scenarios(self):
        service = ExperimentService(self.bridge)
        batch = service.create("unit-test", "failure", [{"name": "fails", "schedule": self.schedule()}, {"name": "also-recorded", "schedule": self.schedule()}])
        with patch("experiments.subprocess.Popen", return_value=SimpleNamespace(pid=12345)):
            service.start(batch["experiment_id"])
        with patch.object(self.bridge, "start_run", side_effect=RuntimeError("explicit synthetic boundary failure")) as start:
            execute_experiment(self.bridge, batch["experiment_id"])
        self.assertEqual(start.call_count, 2)
        status = service.status(batch["experiment_id"])
        self.assertEqual([entry["state"] for entry in status["scenarios"]], ["failed", "failed"])
        self.assertTrue(all("synthetic boundary failure" in entry["error"] for entry in status["scenarios"]))

    def test_unresolved_previous_worker_prevents_parallel_later_start(self):
        service = ExperimentService(self.bridge)
        batch = service.create("unit-test", "supervisor", [{"name": "still-active", "schedule": self.schedule()}, {"name": "must-wait", "schedule": self.schedule()}])
        with patch("experiments.subprocess.Popen", return_value=SimpleNamespace(pid=12345)):
            service.start(batch["experiment_id"])
        with patch.object(self.bridge, "start_run", return_value={"run_id": "fake"}) as start, patch.object(self.bridge, "get_run_status", return_value={"state": "running"}), patch("experiment_worker.time.monotonic", side_effect=[0, 10000]):
            execute_experiment(self.bridge, batch["experiment_id"])
        self.assertEqual(start.call_count, 1)
        status = service.status(batch["experiment_id"])
        self.assertEqual(status["scenarios"][0]["state"], "failed")
        self.assertEqual(status["scenarios"][1]["state"], "not_started")
        self.assertEqual(status["serial_execution_blocker"], status["scenarios"][0]["project_id"])

    def test_unrecognised_event_time_is_unknown_instead_of_zero_movements(self):
        self.apply()
        self.record_run([self.trajectory(LiftOffTime="1 25:00:00")])
        result = self.evaluation.evaluate("unit-test")
        self.assertEqual(result["state"], "unavailable")
        self.assertIsNone(result["metrics"])

    def test_streamed_trajectory_retains_small_presence_record_and_original_hash(self):
        path = self.write_table("Trajectory", [self.trajectory(Profile="x"*1_000_000)], self.job/"data/report/Trajectory_model.csv")
        records, sha = trajectory_records(path)
        self.assertEqual(sha, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(records["NEW"]["Profile"], "[profile present]")
        self.assertLess(len(json.dumps(records)), 1000)


if __name__ == "__main__":
    unittest.main()
