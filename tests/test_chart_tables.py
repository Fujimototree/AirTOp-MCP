import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chart_tables import coordinate, read_fixes, summaries, effective_date
from route_audit import check_paths
from modeling import NETWORK_SCHEMA, validate, B5_EXPORT_HEADERS, ModelingService


class ChartTests(unittest.TestCase):
    def test_b5_empty_gui_export_restores_nested_headers(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            installed = root / "resources/airtop/profile/default-project"
            installed.mkdir(parents=True)
            (root / "data").mkdir()
            bridge = Mock()
            bridge.installation.return_value = root, {}
            service = ModelingService(bridge)
            for kind, subheaders, added in (
                ("ApproachLeg", ["#ToLegList[ToApproachLeg;Manoeuvre]", "#WaypointList[Waypoint;Min Altitude,Max Altitude]"], "#ConditionBasedMinLocalSeparationDistanceList["),
                ("Holding", ["#ToHoldingList[ToHolding;Condition]"], "#PerformanceList["),
            ):
                name = kind + ".csv"
                header = f"#Header:{kind.lower()}-version1.0\n#"
                columns = B5_EXPORT_HEADERS[kind]
                base = header + columns.rsplit(" ", 1)[0] + "\n#LineCount=0\n"
                (installed / name).write_text(base + "\n".join(subheaders) + "\n", encoding="utf8")
                export = root / "data" / name
                export.write_text(header + columns + "\n#LineCount=0\n", encoding="utf8")
                table, path = service.native(root, {"version":"B5"}, kind)
                self.assertEqual(table.columns, columns.split())
                self.assertEqual(root / path, export)
                self.assertTrue(set(subheaders) <= set(table.comments))
                self.assertEqual(sum(x.startswith(added) for x in table.comments), 1)
                self.assertEqual(table.rows, [])

    def test_effective_date_separate_from_publication(self):
        self.assertEqual(effective_date("EFF2024-5-16 2024-4-1"), "2024-5-16")
        self.assertEqual(effective_date("EFF 2024-6-13\n2024-5-1"), "2024-6-13")
        for invalid in ("EFF2024-5-162024-4-1", "EFF2024-2-31", "EFF2024-3-1 EFF2024-4-1"):
            with self.assertRaises(ValueError):
                effective_date(invalid)

    def test_mixed_precisions(self):
        self.assertAlmostEqual(coordinate("N28¡ã06.0'E119¡ã33.6'")["lon"],119.56)
        self.assertAlmostEqual(coordinate("N25°55'13.4\"E119°39'19.1\"")["lat"],25+55/60+13.4/3600)
        with self.assertRaises(ValueError):
            coordinate("N28°60.0'E119°33.6'")

    def test_two_columns_and_watermark(self):
        w = [(34,45,46,51,"FZ108"),(151,45,171,51,"QO"),(180,45,256,51,"N26°32.6'E117°59.1'"),
             (51,47,61,52,"使用"),(58,45,120,51,"N25°54'15\"E119°45'09\"")]
        self.assertAlmostEqual(read_fixes(w)["QO"]["location"]["lat"],26+32.6/60)

    def test_two_line_label(self):
        self.assertEqual(summaries([(341,681,366,688,"QO-81D"),(379,685,445,690,"AVKUX-FQG-FZ111-QO")])["QO-81D"][1],"FQG")

    def test_extra_branch_and_off_track_aux(self):
        legs = [dict(id="A",fix_ids=["A","X","B"],runway_id=None,successors=[{"leg_id":"F"},{"leg_id":"T"}]),
                dict(id="T",fix_ids=["C","D"],runway_id=None,successors=[{"leg_id":"F"}]),
                dict(id="F",fix_ids=["IF","FAF"],runway_id="03",successors=[])]
        network = dict(legs=legs,entry_leg_ids=["A"],fixes=[dict(id=k,location=dict(lat=0,lon=i),
                       role="auxiliary" if k=="X" else "published") for i,k in enumerate("A X B C D IF FAF".split())])
        expected = [dict(name="A1",fix_ids="A B IF FAF".split(),runway_id="03")]
        self.assertEqual(len(check_paths(network,expected)["unexpected"]),1)
        expected.append(dict(name="A2",fix_ids="A B C D IF FAF".split(),runway_id="03"))
        self.assertTrue(check_paths(network,expected)["passed"])
        network["fixes"][1]["location"]["lat"] += .002
        with self.assertRaisesRegex(ValueError,"Off-track"):
            check_paths(network,expected)

    def test_audit_rejects_hidden_loops_and_ambiguous_labels(self):
        network = dict(entry_leg_ids=["A"], legs=[
            dict(id="A", fix_ids=["X","Y"], runway_id=None, successors=[{"leg_id":"B"}]),
            dict(id="B", fix_ids=["Z","X"], runway_id="03", successors=[])],
            fixes=[dict(id=k, location=dict(lat=0,lon=i), role="published") for i,k in enumerate("XYZW")])
        expected = [dict(name="A1", fix_ids=list("XYZW"), runway_id="03")]
        with self.assertRaisesRegex(ValueError, "Repeated fix"):
            check_paths(network, expected)
        network["legs"][1]["fix_ids"] = ["Z","W"]
        with self.assertRaisesRegex(ValueError, "Indistinguishable"):
            check_paths(network, expected + [dict(expected[0], name="A2")])
        network["entry_leg_ids"].append("A")
        with self.assertRaisesRegex(ValueError, "Entry legs"):
            check_paths(network, expected)
        network["entry_leg_ids"].pop()
        network["legs"][1]["fix_ids"] = []
        with self.assertRaisesRegex(ValueError, "short chain B"):
            check_paths(network, expected)

    def test_overrides_require_reason(self):
        schema=NETWORK_SCHEMA["properties"]["legs"]["items"]["properties"]["point_overrides"]
        with self.assertRaises(ValueError):
            validate(schema,{"FZ108":{"min_altitude_m":2700}})
        validate(schema,{"FZ108":dict(min_altitude_m=2700,max_altitude_m=3300,nominal_altitude_m=2700,
                                      min_ias_kt=210,max_ias_kt=240,note="PON only")})
