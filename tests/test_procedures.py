from pathlib import Path
import copy,json,math,random,sys,tempfile,unittest
from unittest.mock import patch
PACKAGE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(PACKAGE))
from core import Bridge,Table
from procedures import ProcedureService,geometry
from procedure_fixtures import draft


class ProcedureTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="airtop-procedure-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.job=self.root/"jobs"/"unit-test"
        (self.job/"data").mkdir(parents=True)
        # Supply only the B5 metadata and header needed for a missing ApproachLeg table.
        root = self.root / "mock-install"
        resource = root / "resources/airtop"
        (resource / "metadata").mkdir(parents=True)
        (resource / "metadata/versioninfo.prop").write_text("version=2.3.29B5\n", encoding="utf-8")
        headers = json.loads((PACKAGE / "tests/fixtures/modeling_headers.json").read_text("utf-8"))
        spec = headers["releases"]["B5"]["ApproachLeg"]
        target = resource / "profile/default-project" / spec["relative"]
        target.parent.mkdir(parents=True)
        target.write_text(spec["header"] + "\n#" + " ".join(spec["columns"]) + "\n#LineCount=0\n", encoding="utf-8")
        config = {"installations": {"B5": {"source_root": str(root), "runtime_enabled": False}}}
        config.update(jobs_root=str(self.root/"jobs"),procedure_source_roots=[str(self.root)])
        self.config=self.root/"config.json";self.config.write_text(json.dumps(config),encoding="utf-8")
        (self.job/"project.json").write_text(json.dumps({"project_id":"unit-test","version":"B5"}),encoding="utf-8")
        (self.job/"data/Runway.csv").write_text("#Header:runway-version1.0\n#ID Airport\n#LineCount=1\nSYN_07;SYN_AIRPORT\n",encoding="utf-8")
        (self.job/"data/Waypoint.csv").write_text("#Header:waypoint-version1.0\n#ID 2DLocation Airport WPTType UserEditable\n#LineCount=0\n",encoding="utf-8")
        self.bridge=Bridge(self.config);self.service=ProcedureService(self.bridge)
        source=self.root/"fixture.json";source.write_text(json.dumps({"kind":"synthetic_fixture","description":"Independent generic tests"}),encoding="utf-8")
        self.source=self.service.prepare("unit-test",str(source));self.d=draft(self.source["source_id"])

    def check(self,d=None):return self.service.validate("unit-test",d or self.d)
    def codes(self,d=None):
        r=self.check(d);return {i["code"] for i in r["errors"]+r["blockers"]}
    def plan(self,d=None):return self.service.plan("unit-test",d or self.d,"NORMAL","SYN_07","SYN_APP")

    def test_valid_draft_and_nonmutating_preview(self):
        before=(self.job/"data/Waypoint.csv").read_bytes()
        self.assertTrue(self.check()["importable"])
        p=self.plan();self.assertEqual(p["state"],"planned")
        self.assertEqual((self.job/"data/Waypoint.csv").read_bytes(),before)
        self.assertFalse((self.job/"data/ApproachLeg.csv").exists())

    def test_lower_bound_does_not_become_exact_altitude(self):
        p=self.plan();folder=self.job/"procedure_plans"/p["plan"]["plan_id"]
        t=Table(next(folder.rglob("ApproachLeg.csv")))
        value=t.rows[0][t.columns.index("WaypointList")]
        self.assertIn("1000m|,",value)
        self.assertNotIn("1000m|1000m",value)

    def test_nominal_altitude_is_not_a_hard_constraint(self):
        self.d["constraints"][0]["relation"]="NOMINAL"
        p=self.plan();folder=self.job/"procedure_plans"/p["plan"]["plan_id"]
        t=Table(next(folder.rglob("ApproachLeg.csv")))
        self.assertIn("SYN_ENTRY,|,|,1000m",t.rows[0][t.columns.index("WaypointList")])

    def test_rounded_dual_unit_display_does_not_change_primary_constraint(self):
        self.d["constraints"][0].update(lower={"value":900,"unit":"m"},display_equivalent={"value":3000,"unit":"ft"})
        p=self.plan();self.assertEqual(p["state"],"planned")
        t=Table(next((self.job/"procedure_plans"/p["plan"]["plan_id"]).rglob("ApproachLeg.csv")))
        self.assertIn("900m|,",t.rows[0][t.columns.index("WaypointList")])
        self.d["constraints"][0]["display_equivalent"]["value"]=9000
        self.assertIn("DISPLAY_EQUIVALENT_MISMATCH",self.codes())

    def test_unexpected_route_cycle_is_rejected(self):
        leg=copy.deepcopy(self.d["legs"][0]);leg.update(id="L2",from_fix="SYN_FINAL",to_fix="SYN_ENTRY")
        self.d["legs"].append(leg);self.d["routes"][0]["leg_ids"].append("L2")
        self.assertIn("UNEXPECTED_ROUTE_CYCLE",self.codes())

    def test_successful_apply_and_repeat_guard(self):
        p=self.plan()["plan"]["plan_id"]
        self.assertEqual(self.service.apply("unit-test",p)["state"],"applied")
        self.assertEqual(len(Table(self.job/"data/Waypoint.csv").rows),2)
        with self.assertRaisesRegex(ValueError,"already applied"):self.service.apply("unit-test",p)

    def test_100_renamed_and_geographically_varied_cases(self):
        rng=random.Random(619033)
        for i in range(100):
            a={"lat":rng.uniform(-65,65),"lon":rng.uniform(-180,180),"datum":"WGS84","origin":"synthetic"}
            if i==0:a.update(lat=20,lon=179.6)
            if i==1:a.update(lat=-20,lon=-179.6)
            b={**a,"lat":a["lat"]+.2,"lon":(a["lon"]+1+180)%360-180}
            d=draft(self.source["source_id"],f"UNSEEN_{i}",a,b)
            distance,bearing=geometry(a,b)
            d["legs"][0].update(course={"value":bearing,"reference":"TRUE"},distance={"value":distance*1.852,"unit":"km"})
            self.assertTrue(self.check(d)["importable"],self.check(d))

    def test_magnetic_variation_sign_and_wrap(self):
        _,bearing=geometry(self.d["fixes"][0]["coordinate"],self.d["fixes"][1]["coordinate"])
        for variation in [-23.5,17.2]:
            d=copy.deepcopy(self.d);d["magnetic_variation_deg_east"]=variation
            d["legs"][0]["course"]={"value":(bearing-variation)%360,"reference":"MAGNETIC"}
            self.assertTrue(self.check(d)["importable"])
            d["magnetic_variation_deg_east"]=-variation
            self.assertIn("TRACK_MISMATCH",self.codes(d))

    def test_magnetic_course_requires_variation(self):
        self.d["legs"][0]["course"]={"value":100,"reference":"MAGNETIC"}
        self.assertIn("MAGVAR_REQUIRED",self.codes())

    def test_km_is_not_nm(self):
        distance,_=geometry(self.d["fixes"][0]["coordinate"],self.d["fixes"][1]["coordinate"])
        self.d["legs"][0]["distance"]={"value":distance*1.852,"unit":"NM"}
        self.assertIn("DISTANCE_MISMATCH",self.codes())

    def test_conflicting_constraints_and_wrong_bound_direction(self):
        c=copy.deepcopy(self.d["constraints"][0]);c.update(id="A2",relation="AT_OR_BELOW",lower=None,upper={"value":2500,"unit":"ft"})
        self.d["constraints"].append(c)
        self.assertIn("CONFLICTING_CONSTRAINTS",self.codes())
        self.d["constraints"][0]["relation"]="AT_OR_BELOW"
        self.assertIn("CONSTRAINT_RELATION",self.codes())

    def test_flight_level_and_agl_are_not_msl(self):
        for reference,unit in [("STD","FL"),("AGL","ft")]:
            d=copy.deepcopy(self.d);d["constraints"][0].update(reference=reference,lower={"value":100,"unit":unit})
            self.assertIn("REFERENCE_UNSUPPORTED",self.codes(d))

    def test_atc_and_ias_ground_speed_are_not_constants(self):
        self.d["constraints"][0]["relation"]="ATC"
        self.assertIn("ATC_NOT_CONSTANT",self.codes())
        self.d["constraints"][0].update(kind="speed",relation="AT_OR_ABOVE",reference="GS",lower={"value":120,"unit":"kt"})
        self.assertIn("REFERENCE_UNSUPPORTED",self.codes())

    def test_missing_and_image_estimated_coordinates_block(self):
        for coordinate in [None,{"lat":47,"lon":123,"datum":"WGS84","origin":"image_estimate"}]:
            d=copy.deepcopy(self.d);d["fixes"][0]["coordinate"]=coordinate
            self.assertIn("COORDINATES_REQUIRED",self.codes(d))
            self.assertEqual(self.plan(d)["state"],"blocked")

    def test_rf_cf_and_altitude_turn_not_flattened(self):
        for pt in ["RF","CF","DF","CA","VA","VM","HM","UNKNOWN"]:
            d=copy.deepcopy(self.d);d["legs"][0]["path_terminator"]=pt
            self.assertEqual(self.plan(d)["state"],"blocked")
        self.assertFalse((self.job/"data/ApproachLeg.csv").exists())

    def test_flyover_and_missed_routes_block(self):
        self.d["fixes"][1]["fly_type"]="fly_over"
        self.assertEqual(self.plan()["state"],"blocked")
        self.d["fixes"][1]["fly_type"]="fly_by";self.d["routes"][0]["phase"]="missed"
        self.assertEqual(self.plan()["state"],"blocked")

    def test_dangling_and_duplicate_ids_are_detected(self):
        d=copy.deepcopy(self.d);d["legs"][0]["to_fix"]="MISSING"
        self.assertIn("MISSING_FIX",self.codes(d))
        d=copy.deepcopy(self.d);d["fixes"].append(copy.deepcopy(d["fixes"][0]))
        self.assertIn("DUPLICATE_ID",self.codes(d))
        d=copy.deepcopy(self.d);d["routes"][0]["leg_ids"]=["MISSING"]
        self.assertIn("MISSING_LEG",self.codes(d));self.assertIn("ORPHAN_LEG",self.codes(d))

    def test_disconnected_route_and_branch_merge(self):
        f=copy.deepcopy(self.d["fixes"][1]);f["id"]="NEW";f["coordinate"]["lat"]+=.1;self.d["fixes"].append(f)
        leg=copy.deepcopy(self.d["legs"][0]);leg.update(id="L2",from_fix="NEW")
        self.d["legs"].append(leg);self.d["routes"][0]["leg_ids"].append("L2")
        self.assertIn("DISCONNECTED_ROUTE",self.codes())
        self.d["routes"][0]["leg_ids"]=["L1"]
        self.d["routes"].append({"id":"OTHER_ENTRY","phase":"approach","leg_ids":["L2"],"evidence":["E1"]})
        self.assertTrue(self.check()["valid_draft"])

    def test_evidence_boxes_page_reference_and_extra_fields(self):
        for modification in [lambda d:d["evidence"][0].update(page=2),lambda d:d["evidence"][0].update(bbox=[.8,0,.1,1]),lambda d:d["fixes"][0].update(evidence=["NOT_FOUND"])]:
            d=copy.deepcopy(self.d);modification(d);self.assertFalse(self.check(d)["valid_draft"])
        self.d["silent_extra_field"]="drop me"
        self.assertIn("SCHEMA",self.codes())

    def test_source_provenance_and_mutation_guard(self):
        d=copy.deepcopy(self.d);d["evidence"][0]["basis"]="chart_visual"
        self.assertIn("SOURCE_BASIS",self.codes(d))
        source=self.job/"procedure_sources"/self.source["source_id"]/self.source["filename"]
        source.write_text("changed",encoding="utf-8")
        self.assertIn("SOURCE",self.codes())

    def test_stale_project_and_tampered_stage_are_rejected(self):
        p=self.plan()["plan"]["plan_id"]
        path=self.job/"data/Waypoint.csv";path.write_text(path.read_text()+"#changed\n")
        with self.assertRaisesRegex(ValueError,"changed"):self.service.apply("unit-test",p)
        p=self.plan()["plan"]["plan_id"]
        path=next((self.job/"procedure_plans"/p).rglob("ApproachLeg.csv"));path.write_text(path.read_text()+"#changed\n")
        with self.assertRaisesRegex(ValueError,"changed"):self.service.apply("unit-test",p)

    def test_rollback_after_second_file_failure(self):
        p=self.plan()["plan"]["plan_id"];original=(self.job/"data/Waypoint.csv").read_bytes()
        import procedures
        real=procedures.os.replace;calls=[]
        def fail_second(a,b):
            calls.append(b)
            if len(calls)==2:raise OSError("injected write failure")
            return real(a,b)
        with patch("procedures.os.replace",side_effect=fail_second):
            with self.assertRaisesRegex(OSError,"injected"):self.service.apply("unit-test",p)
        self.assertEqual((self.job/"data/Waypoint.csv").read_bytes(),original)
        self.assertFalse(list((self.job/"data").rglob("ApproachLeg.csv")))

    def test_b54_does_not_inherit_b5_write_permission(self):
        (self.job/"project.json").write_text(json.dumps({"project_id":"unit-test","version":"B54"}))
        self.assertIn("TARGET_WRITE_UNVERIFIED",self.codes())
        self.assertEqual(self.plan()["state"],"blocked")

    def test_paths_outside_source_roots_and_nan_are_rejected(self):
        with self.assertRaises(ValueError):self.service.prepare("unit-test",str(PACKAGE/"procedure.schema.json"))
        self.d["fixes"][0]["coordinate"]["lat"]=math.nan
        self.assertIn("INVALID_JSON",self.codes())

    def test_explicit_descent_angle_and_offset_not_silently_lost(self):
        self.d["legs"][0]["vertical_angle_deg"]=-4
        self.d["final_alignment_offset_deg"]=15
        self.assertIn("VERTICAL_ANGLE_UNSUPPORTED",self.codes())
        self.assertIn("OFFSET_FINAL_UNSUPPORTED",self.codes())

    def test_runtime_speed_and_descent_warnings_are_conformance_issues(self):
        from worker import procedure_rule_findings
        findings=procedure_rule_findings(["memory reporting enabled", "Flight current IAS [220] is above max speed restriction [210]", "Flight with descend rate [-1200ft/min] exceeded max descend rate [-1000ft/min]"])
        self.assertEqual([f["code"] for f in findings],["APPROACH_SPEED_LIMIT","DESCENT_RATE_LIMIT"])

    def test_independent_faa_published_coding_subset(self):
        source=PACKAGE/"tests/fixtures/FAA_KPAO_coding_subset.json"
        copied=self.root/"faa.json";copied.write_bytes(source.read_bytes())
        prepared=self.service.prepare("unit-test",str(copied))
        facts=json.loads(copied.read_text(encoding="utf-8"))["facts"]
        self.assertEqual([f["leg_type"] for f in facts],["TF","CA","DF"])
        d=draft(prepared["source_id"]);d.update(airport_id="KPAO",purpose="historical_chart_analysis",magnetic_variation_deg_east=15)
        d['evidence'][0].update(basis="published_coding",description="FAA Form8260-3 Amdt2, selected published rows")
        for f,name in zip(d["fixes"],["PUDBY","GIDGY"]):f.update(id=name,coordinate=None)
        d["fixes"][1]["fly_type"]="fly_over"
        f=copy.deepcopy(d["fixes"][1]);f.update(id="SJC",roles=["holding_fix"]);d["fixes"].append(f)
        d["legs"][0].update(from_fix="PUDBY",to_fix="GIDGY",encoding_basis="published_coding",distance={"value":4.6,"unit":"NM"})
        ca=copy.deepcopy(d["legs"][0]);ca.update(id="MISSED_CA",from_fix="GIDGY",to_fix=None,path_terminator="CA",distance=None,termination_altitude={"value":1400,"unit":"ft","reference":"MSL"})
        df=copy.deepcopy(d["legs"][0]);df.update(id="MISSED_DF",from_fix=None,to_fix="SJC",path_terminator="DF",distance=None,turn="right")
        d["legs"].extend([ca,df]);d["routes"].append({"id":"MISSED","phase":"missed","leg_ids":["MISSED_CA","MISSED_DF"],"evidence":["E1"]})
        d["constraints"]=[];d["final_alignment_offset_deg"]=15;d["legs"][0]["vertical_angle_deg"]=-4
        r=self.check(d);self.assertTrue(r["valid_draft"],r);self.assertFalse(r["importable"])
        self.assertTrue({"COORDINATES_REQUIRED","PATH_TERMINATOR_UNSUPPORTED","FLY_TYPE_UNSUPPORTED","OFFSET_FINAL_UNSUPPORTED","VERTICAL_ANGLE_UNSUPPORTED"}.issubset(self.codes(d)))
        # Replacing the altitude-terminated leg by TF would destroy its termination.
        ca["path_terminator"]="TF"
        self.assertIn("MISSING_TERMINATION",self.codes(d))


if __name__=="__main__":unittest.main(verbosity=2)
