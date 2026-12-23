"""Installation-independent builder, graph and commit boundary tests.

Headers come from shipped tables; these fixtures do not emulate AirTOp flight
behavior. The connection golden is an actual shipped two-connection cell.
"""
from pathlib import Path
import copy
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE))
from core import Bridge, Table, decode_atomic
from modeling import ModelingService
from approach_encoding import encode_connections, parse_connections
from procedures import geometry
from transactions import source_snapshot
from project_lock import project_lock

HEADERS = json.loads((PACKAGE / "tests/fixtures/modeling_headers.json").read_text(encoding="utf-8"))


class ModelingTransactionTests(unittest.TestCase):
    def setUp(self):
        base = PACKAGE / ".local/tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="model-事务-", dir=base)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        installations = {}
        for version in ("B5", "B54"):
            root = self.root / version
            metadata = root / "resources/airtop/metadata/versioninfo.prop"
            metadata.parent.mkdir(parents=True)
            metadata.write_text("version=2.3.29" + version + "\n", encoding="utf-8")
            (root / "airtop.jar").write_bytes(b"header-fixture only; never executed")
            for schema in HEADERS["releases"][version].values():
                path = root / "resources/airtop/profile/default-project" / schema["relative"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(schema["header"] + "\n#" + " ".join(schema["columns"]) + "\n#LineCount=0\n", encoding="utf-8")
            for schema in HEADERS["reference_headers"][version].values():
                path = root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference" / schema["relative"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(schema["header"] + "\n#" + " ".join(schema["columns"]) + "\n#LineCount=0\n", encoding="utf-8")
            installations[version] = {"source_root": str(root), "runtime_enabled": False}
        config = {"project_root": str(self.root), "jobs_root": str(self.root / "jobs"), "installations": installations}
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(config), encoding="utf-8")
        self.bridge = Bridge(self.config)
        self.service = ModelingService(self.bridge)
        self.pid = "fixture"
        self.job = self.bridge.jobs / self.pid
        (self.job / "data").mkdir(parents=True)
        (self.job / "project.json").write_text(json.dumps({"project_id": self.pid, "version": "B5", "model_revision": "original"}), encoding="utf-8")
        (self.job / "model.prj").write_text("projectrootdirectory=./data\n", encoding="utf-8")
        self.put("Airport", "ICAOID", "TEST", {"Name": "Fixture airport", "2DLocation": "N 31 00 00 E 120 00 00"})
        self.put("BaseRunway", "ID", "BASE", {"Airport": "TEST", "BaseThresholdLocation": "N 31 00 00 E 120 00 00",
                 "EndThresholdLocation": "N 31 01 12 E 120 00 36", "Width": "45m",
                 "BaseThresholdDistance": "0m", "EndThresholdDistance": "0m",
                 "BaseThresholdMode": "Normal", "EndThresholdMode": "Normal"}, reference=True)
        self.put("Runway", "ID", "TEST_07", {"Airport": "TEST", "BaseRunway": "BASE", "Threshold": "BaseThreshold"})

    def put(self, kind, key, identity, fields, version="B5", reference=False):
        schema = HEADERS["reference_headers" if reference else "releases"][version][kind]
        target = self.job / "data" / schema["relative"]
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(schema["header"] + "\n#" + " ".join(schema["columns"]) + "\n#LineCount=0\n", encoding="utf-8")
        table = Table(target)
        table.upsert(key, identity, fields)
        table.save()
        return target

    def manifest(self):
        return json.loads((self.job / "project.json").read_text(encoding="utf-8"))

    def change(self, identity="NEW", **fields):
        return {"object_type": "Waypoint", "key_field": "ID", "object_id": identity,
                "fields": {"2DLocation": "N 31 10 00 E 120 10 00", "Airport": "TEST", **fields}}

    def network(self):
        fixes = []
        for i, fid in enumerate("ABCDEFGH"):
            fixes.append({"id": fid, "location": {"lat": 30.9 + i * .02, "lon": 119.95 + i * .01},
                          "min_altitude_m": 300, "max_altitude_m": None, "nominal_altitude_m": 900,
                          "min_ias_kt": 155, "max_ias_kt": 210, "role": "synthetic", "note": "Independent fixture"})
        successor = lambda identity: {"leg_id": identity, "aircraft_condition": "", "flight_plan_condition": ""}
        return {"schema_version": "1.0", "airport_id": "TEST", "source_description": "Synthetic branch and merge network",
                "purpose": "synthetic_study", "fixes": fixes,
                "legs": [{"id": "ENTRY", "fix_ids": ["A", "B"], "runway_id": None, "successors": [successor("LEFT"), successor("RIGHT")]},
                         {"id": "LEFT", "fix_ids": ["C", "G"], "runway_id": None, "successors": [successor("FINAL")]},
                         {"id": "RIGHT", "fix_ids": ["D", "H"], "runway_id": None, "successors": [successor("FINAL")]},
                         {"id": "FINAL", "fix_ids": ["E", "F"], "runway_id": "TEST_07", "runway_contact_fix_id": "F", "successors": []}],
                "entry_leg_ids": ["ENTRY"]}

    def airport(self):
        return {"schema_version": "1.0", "airport_id": "SECOND", "name": "Independent airport",
                "location": {"lat": 30, "lon": 121}, "elevation_m": 12.5,
                "magnetic_variation_deg_east": -6.3, "ground_mode": "airborne_only",
                "runways": [{"base_id": "SECOND_BASE", "base_location": {"lat": 30, "lon": 121},
                             "end_location": {"lat": 30.02, "lon": 121.01}, "width_m": 45,
                             "base_displacement_m": 0, "end_displacement_m": 0,
                             "base_runway_id": "SECOND_07", "end_runway_id": "SECOND_25"}]}

    def airspace(self):
        return {"schema_version": "1.0", "polygons": [{"id": "P", "points": [{"lat": 30, "lon": 120}, {"lat": 31, "lon": 120}, {"lat": 31, "lon": 121}]}],
                "blocks": [{"id": "BLOCK", "polygon_id": "P", "min_altitude_m": 0, "max_altitude_m": 3000}],
                "sectors": [{"id": "SECTOR1", "capacity": 15, "blocks": [{"id": "BLOCK", "operation": "In"}], "controller_id": "COMMON"}]}

    def test_unknown_fields_and_nonfinite_values_do_not_change_inputs(self):
        before = source_snapshot(self.job)
        for changes in ([self.change(UnknownProperty=True)], [self.change(Comment=float("nan"))]):
            with self.assertRaises(ValueError):
                self.service.plan_native(self.pid, changes)
        self.assertEqual(source_snapshot(self.job), before)

    def test_missing_simple_reference_blocks_preview_without_writes(self):
        change = self.change(Airport="MISSING")
        result = self.service.plan_native(self.pid, [change])
        self.assertEqual(result["state"], "blocked")
        self.assertTrue(any("missing Airport MISSING" in error for error in result["errors"]))
        self.assertEqual(self.manifest()["model_revision"], "original")

    def test_atomic_value_escaping_is_preserved_and_raw_row_injection_is_blocked(self):
        result = self.service.plan_native(self.pid, [self.change(Comment="note;comma,value\\literal")])
        self.service.apply(self.pid, result["plan"]["plan_id"])
        table = Table(next((self.job / "data").rglob("Waypoint.csv")))
        row = table.find("ID", "NEW")[0]
        self.assertEqual(decode_atomic(row[table.columns.index("Comment")]), "note;comma,value\\literal")
        change = self.change("ANOTHER")
        change["raw_fields"] = {"Comment": "a;other_column"}
        with self.assertRaisesRegex(ValueError, "one serialized field"):
            self.service.plan_native(self.pid, [change])

    def test_duplicate_existing_identity_is_rejected(self):
        path = self.put("Waypoint", "ID", "DUP", {"Airport": "TEST"})
        table = Table(path)
        table.rows.append(list(table.rows[0]))
        table.save()
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.service.plan_native(self.pid, [self.change("DUP")])

    def test_airport_edit_does_not_discard_legacy_columns(self):
        self.put("Airport", "ICAOID", "TEST", {"GMTOffSetInHours": "3", "LinkDepartureArrival": False})
        result = self.service.plan_native(self.pid, [{"object_type": "Airport", "key_field": "ICAOID", "object_id": "TEST", "fields": {"Name": "Renamed"}}])
        self.assertEqual(result["state"], "planned")
        self.service.apply(self.pid, result["plan"]["plan_id"])
        table = Table(next((self.job / "data").rglob("Airport.csv")))
        row = table.find("ICAOID", "TEST")[0]
        self.assertEqual(row[table.columns.index("GMTOffSetInHours")], "3")
        self.assertEqual(row[table.columns.index("LinkDepartureArrival")], "false")

    def test_unchanged_reference_table_change_invalidates_plan(self):
        result = self.service.plan_native(self.pid, [self.change()])
        self.put("Runway", "ID", "TEST_07", {"Airport": "OTHER"})
        with self.assertRaisesRegex(ValueError, "referenced project input changed"):
            self.service.apply(self.pid, result["plan"]["plan_id"])
        self.assertFalse(list((self.job / "data").rglob("Waypoint.csv")))

    def test_source_evidence_and_staged_payload_tampering_are_rejected(self):
        for target_name in ("inputs.json", "adapter.json", "stage"):
            result = self.service.plan_native(self.pid, [self.change(target_name.replace(".", "_"))])
            folder = self.job / "model_plans" / result["plan"]["plan_id"]
            path = folder / target_name if target_name != "stage" else folder / "staged" / result["plan"]["files"][0]["relative"]
            path.write_bytes(path.read_bytes() + b"\n# tampered")
            with self.assertRaises(ValueError):
                self.service.apply(self.pid, result["plan"]["plan_id"])
        self.assertEqual(self.manifest()["model_revision"], "original")

    def test_installed_default_schema_and_release_are_bound_to_plan(self):
        for changed in ("schema", "release"):
            result = self.service.plan_native(self.pid, [self.change(changed.upper())])
            installation = self.root / "B5"
            target = (installation / "resources/airtop/profile/default-project" / HEADERS["releases"]["B5"]["Waypoint"]["relative"]) if changed == "schema" else installation / "resources/airtop/metadata/versioninfo.prop"
            before = target.read_bytes()
            try:
                target.write_bytes(before + b"\n# changed schema" if changed == "schema" else b"version=2026.5.2.2\n")
                with self.assertRaises(ValueError):
                    self.service.apply(self.pid, result["plan"]["plan_id"])
            finally:
                target.write_bytes(before)

    def test_second_file_write_failure_restores_files_and_manifest_revision(self):
        a = self.change("NEW")
        b = {"object_type": "Airport", "key_field": "ICAOID", "object_id": "TEST", "fields": {"Name": "Changed"}}
        result = self.service.plan_native(self.pid, [a, b])
        before = source_snapshot(self.job)
        manifest = (self.job / "project.json").read_bytes()
        real_replace = os.replace
        calls = []
        def fail_second(source, target):
            calls.append(str(target))
            if len(calls) == 2:
                raise OSError("Injected second-file commit failure")
            return real_replace(source, target)
        with patch("transactions.os.replace", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "second-file"):
                self.service.apply(self.pid, result["plan"]["plan_id"])
        self.assertEqual(source_snapshot(self.job), before)
        self.assertEqual((self.job / "project.json").read_bytes(), manifest)
        self.assertFalse(list((self.job / "data").rglob("*.tmp")))

    def test_receipt_failure_after_revision_write_also_rolls_back_revision(self):
        result = self.service.plan_native(self.pid, [self.change()])
        before = source_snapshot(self.job)
        manifest = (self.job / "project.json").read_bytes()
        import transactions
        original = transactions.write_json
        def fail_receipt(path, payload):
            if path.name == "applied.json":
                raise OSError("Injected receipt failure")
            return original(path, payload)
        with patch("transactions.write_json", side_effect=fail_receipt):
            with self.assertRaisesRegex(OSError, "receipt"):
                self.service.apply(self.pid, result["plan"]["plan_id"])
        self.assertEqual(source_snapshot(self.job), before)
        self.assertEqual((self.job / "project.json").read_bytes(), manifest)

    def test_compile_holds_project_lock_against_another_thread(self):
        original = self.service.native
        attempted = []
        def inspect_lock(*args, **kwargs):
            if not attempted:
                def contender():
                    try:
                        with project_lock(self.job):
                            attempted.append("incorrectly_acquired")
                    except ValueError:
                        attempted.append("blocked")
                thread = threading.Thread(target=contender)
                thread.start()
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
            return original(*args, **kwargs)
        with patch.object(self.service, "native", side_effect=inspect_lock):
            self.service.plan_native(self.pid, [self.change()])
        self.assertEqual(attempted, ["blocked"])

    def test_b54_typed_builders_block_but_native_offline_changes_apply(self):
        manifest = self.manifest()
        manifest["version"] = "B54"
        (self.job / "project.json").write_text(json.dumps(manifest), encoding="utf-8")
        # Airport identity differs by release. Keep this fixture native to B54.
        old = next((self.job / "data").rglob("Airport.csv"))
        old.unlink()
        self.put("Airport", "ID", "TEST", {"Name": "B54 offline"}, version="B54")
        for method, model in ((self.service.plan_airport, self.airport()), (self.service.plan_airspace, self.airspace()), (self.service.plan_network, self.network())):
            with self.assertRaisesRegex(ValueError, "validated B5"):
                method(self.pid, model)
        result = self.service.plan_native(self.pid, [{"object_type": "Airport", "key_field": "ID", "object_id": "TEST", "fields": {"Name": "Offline edit"}}])
        self.assertEqual(self.service.apply(self.pid, result["plan"]["plan_id"])["state"], "applied")

    def test_airport_geometry_and_other_airport_identity_collision_are_rejected(self):
        invalid = self.airport()
        invalid["runways"][0]["end_location"] = invalid["runways"][0]["base_location"]
        with self.assertRaisesRegex(ValueError, "physical runway length"):
            self.service.plan_airport(self.pid, invalid)
        collision = self.airport()
        collision["runways"][0]["base_id"] = "BASE"
        with self.assertRaisesRegex(ValueError, "another airport"):
            self.service.plan_airport(self.pid, collision)

    def test_valid_airport_can_be_staged_against_shipped_schema(self):
        result = self.service.plan_airport(self.pid, self.airport())
        self.assertEqual(result["state"], "planned")
        self.service.apply(self.pid, result["plan"]["plan_id"])
        table = Table(next((self.job / "data").rglob("Airport.csv")))
        self.assertEqual(decode_atomic(table.find("ICAOID", "SECOND")[0][table.columns.index("Altitude")]), "12.5m")

    def test_airspace_degenerate_polygon_missing_reference_and_empty_vertical_range(self):
        invalid = self.airspace()
        invalid["polygons"][0]["points"] = [{"lat": 30, "lon": 120}, {"lat": 31, "lon": 121}, {"lat": 32, "lon": 122}]
        with self.assertRaisesRegex(ValueError, "Degenerate"):
            self.service.plan_airspace(self.pid, invalid)
        missing = self.airspace()
        missing["blocks"][0]["polygon_id"] = "MISSING"
        self.assertEqual(self.service.plan_airspace(self.pid, missing)["state"], "blocked")
        invalid = self.airspace()
        invalid["blocks"][0]["max_altitude_m"] = 0
        with self.assertRaisesRegex(ValueError, "empty"):
            self.service.plan_airspace(self.pid, invalid)

    def test_multiple_sectors_share_controller_without_losing_assignments(self):
        model = self.airspace()
        second = copy.deepcopy(model["sectors"][0])
        second["id"] = "SECTOR2"
        model["sectors"].append(second)
        result = self.service.plan_airspace(self.pid, model)
        self.assertEqual(result["state"], "planned")
        self.service.apply(self.pid, result["plan"]["plan_id"])
        table = Table(next((self.job / "data").rglob("RadarController.csv")))
        value = table.find("ID", "COMMON")[0][table.columns.index("ATCSectorList")]
        self.assertEqual(set(value.split(",")), {"SECTOR1", "SECTOR2"})

    def test_branch_merge_preserves_limits_final_anchor_and_connection_targets(self):
        result = self.service.plan_network(self.pid, self.network())
        self.assertEqual(result["state"], "planned")
        topology = result["plan"]["metadata"]["topology"]
        self.assertEqual(topology["final_contact_checks"]["FINAL"]["contact_fix_id"], "F")
        self.assertIn({"from": "E", "to": "F", "leg_id": "FINAL"}, topology["solid_segments"])
        self.assertLess(topology["creation_order"].index("FINAL"), topology["creation_order"].index("ENTRY"))
        self.service.apply(self.pid, result["plan"]["plan_id"])
        table = Table(next((self.job / "data").rglob("ApproachLeg.csv")))
        entry = table.find("ID", "ENTRY")[0]
        self.assertEqual({edge["leg_id"] for edge in parse_connections(entry[table.columns.index("ToLegList")])}, {"LEFT", "RIGHT"})
        self.assertIn("300m|", entry[table.columns.index("WaypointList")])
        self.assertNotIn("300m|300m", entry[table.columns.index("WaypointList")])

    def test_network_dangling_cycle_and_missing_final_runway_are_rejected(self):
        network = self.network()
        network["legs"][0]["successors"][0]["leg_id"] = "MISSING"
        with self.assertRaisesRegex(ValueError, "Unknown or duplicate successor"):
            self.service.plan_network(self.pid, network)
        network = self.network()
        network["legs"][1]["successors"][0]["leg_id"] = "ENTRY"
        with self.assertRaisesRegex(ValueError, "cycle"):
            self.service.plan_network(self.pid, network)
        network = self.network()
        network["legs"][-1]["runway_id"] = "NOT_PUBLISHED"
        with self.assertRaisesRegex(ValueError, "Final runway"):
            self.service.plan_network(self.pid, network)

    def test_network_solid_overlap_and_solid_dashed_conflict_require_repartition(self):
        network = self.network()
        network["legs"][1]["fix_ids"] = ["A", "B", "C"]
        with self.assertRaisesRegex(ValueError, "Solid segment overlaps"):
            self.service.plan_network(self.pid, network)
        network = self.network()
        # Entry ends at B and LEFT begins at C. The B->C connector cannot
        # also be an internal solid segment of FINAL.
        network["legs"][-1]["fix_ids"] = ["B", "C", "E", "F"]
        result = self.service.plan_network(self.pid, network)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["errors"][0]["code"], "SOLID_DASHED_CONFLICT")

    def test_network_rejects_unknown_condition_objects_and_coordinate_redefinition(self):
        network = self.network()
        network["legs"][0]["successors"][0]["aircraft_condition"] = "NOT_DEFINED"
        with self.assertRaises(ValueError):
            self.service.plan_network(self.pid, network)
        network = self.network()
        self.put("Waypoint", "ID", "A", {"Airport": "TEST", "2DLocation": "N 10 00 00 E 100 00 00"})
        with self.assertRaisesRegex(ValueError, "coordinates differ"):
            self.service.plan_network(self.pid, network)

    def test_auxiliary_point_uses_original_great_circle_across_dateline(self):
        a, b = {"lat": 10, "lon": 179.7}, {"lat": 10.4, "lon": -179.5}
        point = self.service.auxiliary_fix(a, b, "AUX_SPLIT", .4)
        total, _ = geometry(a, b)
        first, _ = geometry(a, point["location"])
        second, _ = geometry(point["location"], b)
        self.assertAlmostEqual(first / total, .4, places=8)
        self.assertAlmostEqual(first + second, total, places=8)
        self.assertEqual(point["role"], "auxiliary")
        for fraction in (0, 1, float("nan"), True):
            with self.assertRaises(ValueError):
                self.service.auxiliary_fix(a, b, "AUX_SPLIT", fraction)


class ConnectionGoldenTests(unittest.TestCase):
    def test_shipped_two_connection_cell_matches_encoder_and_parser(self):
        golden = json.loads((PACKAGE / "tests/fixtures/B5_multiple_connections.json").read_text(encoding="utf-8"))[0]
        parsed = parse_connections(golden["raw"])
        targets = [value for _, value in golden["target_indices"]]
        self.assertEqual([entry["leg_id"] for entry in parsed], targets)
        source = [{"leg_id": identity, "aircraft_condition": "", "flight_plan_condition": ""} for identity in targets]
        self.assertEqual(encode_connections("B5", source), golden["raw"])
        with self.assertRaises(ValueError):
            encode_connections("B54", source)
        with self.assertRaisesRegex(ValueError, "layout"):
            parse_connections(golden["raw"][:-1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
