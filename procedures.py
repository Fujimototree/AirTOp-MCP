"""Evidence-preserving procedure drafts and a deliberately narrow AirTOp projection.

This is a study-model compiler, not an ARINC 424 encoder or flight procedure designer.
Unsupported semantics stop an import; they are never replaced by TF legs.
"""
from __future__ import annotations
from pathlib import Path
from datetime import date
import copy
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import uuid
from jsonschema import Draft202012Validator
from core import Table, decode_atomic, encode_atomic, read_text, write_json
from project_lock import project_operation
from transactions import mark_modified, source_snapshot, adapter_snapshot


def obj(properties, required=None):
    return {"type": "object", "properties": properties, "required": list(properties) if required is None else required, "additionalProperties": False}


S = {"type": "string", "minLength": 1}
N = {"type": "number"}
REFS = {"type": "array", "minItems": 1, "items": S}
QUANTITY = obj({"value": N, "unit": {"enum": ["m", "ft", "FL", "kt", "km/h", "km", "NM"]}})
SCHEMA = obj({
    "schema_version": {"const": "1.0"}, "id": S, "airport_id": S,
    "source_id": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
    "effective_date": {"type": ["string", "null"]},
    "purpose": {"enum": ["historical_chart_analysis", "synthetic_study", "normal_arrival_study", "full_procedure"]},
    "magnetic_variation_deg_east": {"type": ["number", "null"], "minimum": -180, "maximum": 180},
    "evidence": {"type": "array", "minItems": 1, "items": obj({
        "id": S, "page": {"type": "integer", "minimum": 1},
        "bbox": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number", "minimum": 0, "maximum": 1}},
        "basis": {"enum": ["chart_visual", "published_coding", "synthetic"]}, "description": S})},
    "fixes": {"type": "array", "minItems": 2, "items": obj({
        "id": S, "roles": {"type": "array", "items": S},
        "fly_type": {"enum": ["fly_by", "fly_over", "unknown"]},
        "coordinate": {"anyOf": [{"type": "null"}, obj({
            "lat": {"type": "number", "minimum": -90, "maximum": 90},
            "lon": {"type": "number", "minimum": -180, "maximum": 180},
            "datum": {"const": "WGS84"}, "origin": {"enum": ["published", "synthetic", "image_estimate"]}})]}, "evidence": REFS})},
    "legs": {"type": "array", "minItems": 1, "items": obj({
        "id": S, "from_fix": {"type": ["string", "null"]}, "to_fix": {"type": ["string", "null"]},
        "path_terminator": {"enum": ["IF", "TF", "CF", "DF", "CA", "VA", "RF", "AF", "VM", "FM", "HA", "HF", "HM", "UNKNOWN"]},
        "encoding_basis": {"enum": ["published_coding", "chart_inference", "synthetic"]},
        "course": {"anyOf": [{"type": "null"}, obj({"value": {"type": "number", "minimum": 0, "exclusiveMaximum": 360}, "reference": {"enum": ["MAGNETIC", "TRUE", "HEADING"]}})]},
        "distance": {"anyOf": [{"type": "null"}, QUANTITY]}, "turn": {"enum": ["left", "right", "none", "unknown"]}, "evidence": REFS})},
    "routes": {"type": "array", "minItems": 1, "items": obj({"id": S,
        "phase": {"enum": ["arrival", "approach", "departure", "missed", "holding"]},
        "leg_ids": {"type": "array", "minItems": 1, "items": S}, "evidence": REFS})},
    "constraints": {"type": "array", "items": obj({"id": S, "fix_id": S,
        "kind": {"enum": ["altitude", "speed"]},
        "relation": {"enum": ["AT", "AT_OR_ABOVE", "AT_OR_BELOW", "BETWEEN", "ATC", "NOMINAL"]},
        "lower": {"anyOf": [{"type": "null"}, QUANTITY]}, "upper": {"anyOf": [{"type": "null"}, QUANTITY]},
        "reference": {"enum": ["MSL", "AGL", "STD", "IAS", "GS", "TAS"]}, "evidence": REFS})},
    "operational_notes": {"type": "array", "items": obj({"id": S, "kind": {"enum": ["minima", "temperature", "airspace", "holding", "missed", "other"]}, "text": S, "evidence": REFS})},
    "unresolved": {"type": "array", "items": S}
})
# Optional typed fields retain non-TF semantics even though the B5 writer rejects them.
_leg_schema=SCHEMA["properties"]["legs"]["items"]
_leg_schema["properties"]["termination_altitude"]=obj({"value":N,"unit":{"enum":["m","ft","FL"]},"reference":{"enum":["MSL","AGL","STD"]}})
_leg_schema["properties"]["vertical_angle_deg"]={"type":"number","minimum":-10,"maximum":10}
SCHEMA["properties"]["final_alignment_offset_deg"]={"type":"number","minimum":-180,"maximum":180}
SCHEMA["properties"]["constraints"]["items"]["properties"]["display_equivalent"]=QUANTITY


def digest(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8")


def to_base(quantity, kind):
    value, unit = quantity["value"], quantity["unit"]
    conversions = {"altitude": {"m": 1, "ft": .3048}, "speed": {"kt": 1, "km/h": 1 / 1.852}, "distance": {"NM": 1, "km": 1 / 1.852}}
    if unit not in conversions[kind] or not math.isfinite(value) or (kind != "altitude" and value < 0):
        raise ValueError(f"Invalid {kind} unit/value: {quantity}")
    return value * conversions[kind][unit]


def geometry(a, b):
    lat1, lat2 = map(math.radians, [a["lat"], b["lat"]])
    delta = math.radians((b["lon"] - a["lon"] + 180) % 360 - 180)
    h = math.sin((lat2 - lat1) / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2)**2
    distance = 6371008.8 * 2 * math.asin(min(1, math.sqrt(h))) / 1852
    bearing = math.degrees(math.atan2(math.sin(delta) * math.cos(lat2), math.cos(lat1)*math.sin(lat2)-math.sin(lat1)*math.cos(lat2)*math.cos(delta))) % 360
    return distance, bearing


def dms(value, latitude):
    positive, negative = ("N", "S") if latitude else ("E", "W")
    # Work in integral milliseconds, carrying 60 seconds/minutes correctly.
    milliseconds = round(abs(value) * 3600 * 1000)
    degrees, rest = divmod(milliseconds, 3600000)
    minutes, seconds = divmod(rest, 60000)
    return f"{positive if value >= 0 else negative} {degrees:02d} {minutes:02d} {seconds/1000:06.3f}"


def parse_airtop_coordinate(text):
    match = re.fullmatch(r"\s*([NS])\s+(\d+)\s+(\d+)\s+([\d.]+)\s+([EW])\s+(\d+)\s+(\d+)\s+([\d.]+)\s*", text)
    if not match: raise ValueError("Unsupported existing coordinate format")
    a,d,m,s,b,e,n,t = match.groups()
    if int(m)>=60 or int(n)>=60 or float(s)>=60 or float(t)>=60: raise ValueError("Invalid coordinate minutes/seconds")
    return {"lat":(int(d)+int(m)/60+float(s)/3600)*(1 if a=="N" else -1),
            "lon":(int(e)+int(n)/60+float(t)/3600)*(1 if b=="E" else -1)}


class ProcedureService:
    def __init__(self, bridge):
        self.bridge = bridge

    def contract(self):
        return {"schema": SCHEMA, "coordinate_system": "WGS84; no coordinates inferred from PDF pixels",
                "course_convention": "east positive; true = magnetic + variation",
                "write_support": {"B5": "one selected normal arrival/approach TF fix chain, FlyBy, MSL altitude and IAS speed bounds", "B54": "preview only; write disabled"},
                "not_compiled": ["CF/DF/CA/VA/RF/holding/manual terminators", "fly-over", "conditional ATC constraints", "minima/weather/airspace rules", "full procedure or FMS database"],
                "workflow": ["prepare_procedure_source", "visual interpretation with evidence boxes", "validate_procedure_draft", "plan_procedure_import", "apply_procedure_plan", "start_run with required preprocessing", "inspect actual events/trajectories"]}

    def source(self, directory, source_id):
        if not re.fullmatch(r"[a-f0-9]{64}", source_id):
            raise ValueError("Invalid source ID")
        folder = directory / "procedure_sources" / source_id
        meta = json.loads(read_text(folder / "manifest.json"))
        source = folder / meta["filename"]
        if source.name != meta["filename"] or source.parent.resolve() != folder.resolve() or digest(source.read_bytes()) != source_id:
            raise ValueError("Source changed or invalid source manifest")
        return meta

    def prepare(self, project_id, source_path):
        directory = self.bridge.project_dir(project_id)
        source = Path(source_path).resolve()
        roots = [Path(r).resolve() for r in self.bridge.config.get("procedure_source_roots", [])]
        if not any(source.is_relative_to(r) for r in roots) or source.suffix.lower() not in [".pdf", ".json"]:
            raise ValueError("Source must be a PDF/structured fixture under a configured procedure source root")
        payload = source.read_bytes()
        if not 0 < len(payload) <= 25_000_000:
            raise ValueError("Source must be 1 byte to 25 MB")
        source_id = digest(payload)
        folder = directory / "procedure_sources" / source_id
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / ("source" + source.suffix.lower())
        if target.exists() and target.read_bytes() != payload:
            raise ValueError("Source content collision")
        target.write_bytes(payload)
        if source.suffix.lower() == ".pdf":
            binary = self.bridge.config.get("poppler_bin", "")
            def run(name, args):
                candidate=Path(binary)/(name+".exe") if binary else None
                executable=str(candidate) if candidate and candidate.is_file() else shutil.which(name)
                if not executable:
                    raise ValueError("Install/configure Poppler for PDF preparation")
                return subprocess.run([executable, *map(str, args)], check=True, capture_output=True, timeout=90)
            info = run("pdfinfo", [target]).stdout.decode("utf-8", errors="replace")
            pages = int(re.search(r"^Pages:\s+(\d+)", info, re.M)[1])
            if pages > 12:
                raise ValueError("Split documents exceeding 12 pages before preparation")
            run("pdftotext", ["-enc", "UTF-8", "-layout", target, folder/"text.txt"])
            run("pdftoppm", ["-r", "180", "-png", target, folder/"page"])
            text = (folder/"text.txt").read_text(encoding="utf-8")
            meta = {"source_id": source_id, "filename": target.name, "original_name": source.name, "kind": "pdf", "pages": pages,
                    "text_path": str(folder/"text.txt"), "images": [str(p) for p in sorted(folder.glob("page-*.png"))],
                    "needs_visual_review": True, "needs_ocr": len(text.strip()) < 30, "text_preview": text[:6000]}
        else:
            data = json.loads(payload)
            if data.get("kind") not in ["synthetic_fixture", "published_coding"]:
                raise ValueError("Structured source must identify synthetic_fixture or published_coding")
            meta = {"source_id": source_id, "filename": target.name, "original_name": source.name, "kind": data["kind"], "pages": 1,
                    "needs_visual_review": False, "text_preview": payload.decode("utf-8")[:6000]}
        write_json(folder / "manifest.json", meta)
        return {**meta, "interpretation_status": "not_interpreted; prepare is extraction, not chart understanding"}

    def validate(self, project_id, draft):
        directory, manifest = self.bridge.manifest(project_id)
        errors, warnings, blockers = [], [], []
        def issue(code, detail, block=False):
            value = {"code": code, "detail": detail}
            (blockers if block else errors).append(value)
        try:
            json_bytes(draft)
        except (ValueError, TypeError) as exc:
            return {"valid_draft": False, "importable": False, "errors": [{"code": "INVALID_JSON", "detail": str(exc)}], "blockers": [], "warnings": []}
        for error in Draft202012Validator(SCHEMA).iter_errors(draft):
            issue("SCHEMA", f"{'/'.join(map(str, error.absolute_path))}: {error.message}")
        if errors:
            return {"valid_draft": False, "importable": False, "errors": errors, "blockers": [], "warnings": []}
        try:
            source = self.source(directory, draft["source_id"])
        except (ValueError, OSError, KeyError) as exc:
            issue("SOURCE", str(exc)); source = {"pages": 0}
        if draft["effective_date"] is not None:
            try: date.fromisoformat(draft["effective_date"])
            except ValueError: issue("DATE", "effective_date must be ISO date, not PDF modification time")
        maps = {}
        for kind in ["evidence", "fixes", "legs", "routes", "constraints", "operational_notes"]:
            entries = draft[kind]
            maps[kind] = {x["id"]: x for x in entries}
            if len(maps[kind]) != len(entries): issue("DUPLICATE_ID", kind)
        for e in draft["evidence"]:
            x1,y1,x2,y2 = e["bbox"]
            if x1 >= x2 or y1 >= y2 or e["page"] > source["pages"]: issue("EVIDENCE_LOCATION", e["id"])
            if (e["basis"] == "synthetic") != (source.get("kind") == "synthetic_fixture"):
                issue("SOURCE_BASIS", f"{e['id']}: synthetic evidence and real publications must not be mixed")
        for kind in ["fixes", "legs", "routes", "constraints", "operational_notes"]:
            for entry in draft[kind]:
                for ref in entry["evidence"]:
                    if ref not in maps["evidence"]: issue("MISSING_EVIDENCE", f"{kind}/{entry['id']}: {ref}")
        for fix in draft["fixes"]:
            if fix["fly_type"] != "fly_by": issue("FLY_TYPE_UNSUPPORTED", fix["id"], True)
            if fix["coordinate"] is None or fix["coordinate"]["origin"] == "image_estimate": issue("COORDINATES_REQUIRED", fix["id"], True)
            elif (fix["coordinate"]["origin"] == "synthetic") != (source.get("kind") == "synthetic_fixture"):
                issue("COORDINATE_PROVENANCE", fix["id"])
        geometry_checks = []
        for leg in draft["legs"]:
            if leg["path_terminator"] != "TF": issue("PATH_TERMINATOR_UNSUPPORTED", leg["id"]+": "+leg["path_terminator"], True)
            if leg["turn"] != "none": issue("TURN_CONSTRAINT_UNSUPPORTED", leg["id"], True)
            if leg["encoding_basis"] == "chart_inference": warnings.append(leg["id"]+": chart interpretation is a candidate, not published ARINC coding")
            if leg["path_terminator"] in ["CA","VA"] and "termination_altitude" not in leg:issue("ALTITUDE_TERMINATION_REQUIRED",leg["id"])
            if "vertical_angle_deg" in leg:issue("VERTICAL_ANGLE_UNSUPPORTED",leg["id"],True)
            for ref in [leg["from_fix"], leg["to_fix"]]:
                if ref is not None and ref not in maps["fixes"]: issue("MISSING_FIX", f"{leg['id']}: {ref}")
            if leg["path_terminator"] in ["TF", "CF", "RF", "AF"] and (leg["from_fix"] is None or leg["to_fix"] is None): issue("MISSING_TERMINATION", leg["id"])
            if leg["course"] and leg["course"]["reference"] == "MAGNETIC" and draft["magnetic_variation_deg_east"] is None: issue("MAGVAR_REQUIRED", leg["id"])
            a, b = maps["fixes"].get(leg["from_fix"], {}), maps["fixes"].get(leg["to_fix"], {})
            if a.get("coordinate") and b.get("coordinate") and leg["path_terminator"] == "TF":
                distance, bearing = geometry(a["coordinate"], b["coordinate"])
                geometry_checks.append({"leg_id": leg["id"], "distance_nm": round(distance, 4), "initial_true_track": round(bearing, 3)})
                if distance < .001: issue("ZERO_LENGTH_LEG", leg["id"])
                if leg["distance"]:
                    try:
                        stated = to_base(leg["distance"], "distance")
                        if abs(stated-distance) > max(.15, stated*.03): issue("DISTANCE_MISMATCH", leg["id"])
                    except ValueError as exc: issue("UNIT", str(exc))
                if leg["course"] and leg["course"]["reference"] != "HEADING":
                    stated = leg["course"]["value"]
                    if leg["course"]["reference"] == "MAGNETIC" and draft["magnetic_variation_deg_east"] is not None: stated += draft["magnetic_variation_deg_east"]
                    if abs((stated-bearing+180)%360-180) > 5: issue("TRACK_MISMATCH", leg["id"])
        used = set()
        for route in draft["routes"]:
            previous = None
            visited = []
            for ref in route["leg_ids"]:
                leg = maps["legs"].get(ref)
                if not leg:
                    issue("MISSING_LEG", f"{route['id']}: {ref}"); continue
                used.add(ref)
                if not visited: visited.append(leg["from_fix"])
                visited.append(leg["to_fix"])
                if previous and previous["to_fix"] != leg["from_fix"]: issue("DISCONNECTED_ROUTE", route["id"])
                previous = leg
            if len(set(route["leg_ids"])) != len(route["leg_ids"]): issue("REPEATED_LEG", route["id"])
            known_fixes=[x for x in visited if x is not None]
            if route["phase"] != "holding" and len(set(known_fixes)) != len(known_fixes): issue("UNEXPECTED_ROUTE_CYCLE", route["id"])
        for leg_id in set(maps["legs"]) - used: issue("ORPHAN_LEG", leg_id)
        intervals, nominal = {}, {}
        for c in draft["constraints"]:
            if c["fix_id"] not in maps["fixes"]: issue("MISSING_FIX", c["id"])
            if c["relation"] == "ATC":
                issue("ATC_NOT_CONSTANT", c["id"], True); continue
            if c["reference"] != ("MSL" if c["kind"] == "altitude" else "IAS"):
                issue("REFERENCE_UNSUPPORTED", c["id"], True); continue
            lower, upper = c["lower"], c["upper"]
            if "display_equivalent" in c and (lower or upper):
                try:
                    primary=to_base(lower or upper,c["kind"]); equivalent=to_base(c["display_equivalent"],c["kind"])
                    if abs(primary-equivalent)>max(15 if c["kind"]=="altitude" else 1,abs(primary)*.02):issue("DISPLAY_EQUIVALENT_MISMATCH",c["id"])
                except ValueError as exc:issue("UNIT",str(exc))
            if c["relation"] == "NOMINAL":
                if c["kind"] != "altitude": issue("NOMINAL_SPEED_UNSUPPORTED",c["id"],True);continue
                if lower is None or upper is not None: issue("CONSTRAINT_RELATION",c["id"]);continue
                try:
                    value=to_base(lower,"altitude");key=(c["fix_id"],"altitude")
                    if key in nominal and abs(nominal[key]-value)>.001:issue("CONFLICTING_NOMINALS",c["id"])
                    nominal[key]=value
                except ValueError as exc:issue("UNIT",str(exc))
                continue
            valid_bounds = {"AT": lower is not None and upper is not None, "BETWEEN": lower is not None and upper is not None,
                            "AT_OR_ABOVE": lower is not None and upper is None, "AT_OR_BELOW": lower is None and upper is not None}
            if not valid_bounds.get(c["relation"]): issue("CONSTRAINT_RELATION", c["id"]); continue
            try:
                lo = to_base(lower,c["kind"]) if lower else -math.inf
                hi = to_base(upper,c["kind"]) if upper else math.inf
            except ValueError as exc:
                issue("UNIT", str(exc)); continue
            if lo > hi or (c["relation"] == "AT" and abs(lo-hi) > .001): issue("ALTITUDE_OR_SPEED_BOUNDS", c["id"])
            key = (c["fix_id"],c["kind"])
            oldlo,oldhi = intervals.get(key,(-math.inf,math.inf))
            intervals[key] = (max(oldlo,lo),min(oldhi,hi))
            if intervals[key][0] > intervals[key][1]: issue("CONFLICTING_CONSTRAINTS", c["id"])
        for key,value in nominal.items():
            lo,hi=intervals.get(key,(-math.inf,math.inf))
            if not lo <= value <= hi:issue("NOMINAL_OUTSIDE_BOUNDS",str(key))
        for item in draft["unresolved"]: issue("UNRESOLVED", item, True)
        if abs(draft.get("final_alignment_offset_deg",0))>.1:issue("OFFSET_FINAL_UNSUPPORTED","Do not align an offset final automatically to the runway",True)
        if draft["purpose"] == "full_procedure": issue("FULL_PROCEDURE_UNSUPPORTED", "No compiler for missed approach, holding and operational decision logic", True)
        if manifest["version"] != "B5": issue("TARGET_WRITE_UNVERIFIED", "B54 remains preview-only", True)
        if draft["operational_notes"]: warnings.append("Operational notes are retained as evidence, not executed by this normal-arrival projection")
        warnings.append("Draft checks do not validate image interpretation, current publication status, obstacle clearance, aircraft eligibility or flyability")
        return {"valid_draft": not errors, "importable": not errors and not blockers, "errors": errors, "blockers": blockers, "warnings": warnings, "geometry_checks": geometry_checks,
                "scope": "semantic consistency; import additionally checks selected-route capabilities", "version": manifest["version"]}

    def schema_table(self, directory, manifest, kind):
        paths = list((directory/"data").rglob(kind+".csv"))
        if len(paths) == 1: return Table(paths[0]), paths[0].relative_to(directory)
        if paths: raise ValueError(f"Ambiguous {kind}")
        root,_ = self.bridge.installation(manifest["version"])
        default = root/"resources/airtop/profile/default-project"
        paths = list(default.rglob(kind+".csv"))
        if len(paths) != 1: raise ValueError(f"No unique schema for {kind}")
        return Table(paths[0]), Path("data")/paths[0].relative_to(default)

    @project_operation
    def plan(self, project_id, draft, route_id, runway_id, approach_leg_id):
        directory, manifest = self.bridge.manifest(project_id)
        self.bridge.require_idle(directory)
        result = self.validate(project_id, draft)
        routes = {r["id"]:r for r in draft.get("routes",[])}
        if not result["valid_draft"]: return {"state":"blocked", "validation":result}
        route = routes.get(route_id)
        if route is None: raise ValueError("Unknown selected route")
        blockers = result["blockers"]
        def block(code,detail): blockers.append({"code":code,"detail":detail})
        if route["phase"] not in ["arrival","approach"]: block("ROUTE_PHASE_UNSUPPORTED",route["phase"])
        if draft["purpose"] not in ["synthetic_study","normal_arrival_study"]: block("STUDY_SCOPE_REQUIRED",draft["purpose"])
        fixes = {f["id"]:f for f in draft["fixes"]}; legs = {l["id"]:l for l in draft["legs"]}
        selected = [legs[i] for i in route["leg_ids"]]
        ids = [selected[0]["from_fix"], *[l["to_fix"] for l in selected]]
        for leg in selected:
            if leg["path_terminator"] != "TF": block("PATH_TERMINATOR_UNSUPPORTED",leg["id"]+": "+leg["path_terminator"])
            if leg["turn"] != "none": block("TURN_CONSTRAINT_UNSUPPORTED",leg["id"])
        for fix_id in ids:
            if fix_id not in fixes or fixes[fix_id]["fly_type"] != "fly_by": block("FLY_TYPE_UNSUPPORTED",str(fix_id))
        for name in [draft["airport_id"],runway_id,approach_leg_id,*[f["id"] for f in draft["fixes"]]]:
            if not re.fullmatch(r"[A-Za-z0-9_#.-]{1,100}",name): block("OBJECT_ID",name)
        runway,_ = self.schema_table(directory,manifest,"Runway")
        match = runway.find("ID",runway_id)
        if len(match)!=1: block("RUNWAY_REQUIRED",runway_id)
        elif "Airport" not in runway.columns or decode_atomic(match[0][runway.columns.index("Airport")]) != draft["airport_id"]: block("RUNWAY_AIRPORT_MISMATCH",runway_id)
        if blockers: return {"state":"blocked", "validation":result, "selected_route":route_id, "draft_retained_in_request":True}
        plan_id = uuid.uuid4().hex
        folder = directory/"procedure_plans"/plan_id
        folder.mkdir(parents=True)
        write_json(folder/"draft.json",draft)
        write_json(folder/"inputs.json",source_snapshot(directory))
        write_json(folder/"adapter.json",adapter_snapshot(self.bridge,manifest["version"]))
        waypoints, wp_relative = self.schema_table(directory,manifest,"Waypoint")
        approach, app_relative = self.schema_table(directory,manifest,"ApproachLeg")
        # Use local schemas. Preserve defaults from a local row; never invent hidden fields.
        for fix_id in dict.fromkeys(ids):
            f=fixes[fix_id]; coordinate=f["coordinate"]
            location=dms(coordinate["lat"],True)+" "+dms(coordinate["lon"],False)
            existing=waypoints.find("ID",fix_id)
            if existing:
                old=parse_airtop_coordinate(decode_atomic(existing[0][waypoints.columns.index("2DLocation")])) if len(existing)==1 else None
                if old is None or geometry(old,coordinate)[0] > .0001:
                    raise ValueError(f"Existing waypoint differs: {fix_id}; rename it or resolve the conflict")
            else:
                waypoints.upsert("ID",fix_id,{"2DLocation":location,"Airport":draft["airport_id"],"WPTType":"true,false,false,false,false,false,false","UserEditable":True})
                # WPTType is a structured value, not an escaped atomic string.
                waypoints.find("ID",fix_id)[0][waypoints.columns.index("WPTType")]="true,false,false,false,false,false,false"
        def bounds(fix_id,kind):
            lo,hi,norm=-math.inf,math.inf,None
            for c in draft["constraints"]:
                if c["fix_id"]==fix_id and c["kind"]==kind:
                    if c["relation"]=="NOMINAL":norm=to_base(c["lower"],kind);continue
                    if c["lower"]:lo=max(lo,to_base(c["lower"],kind))
                    if c["upper"]:hi=min(hi,to_base(c["upper"],kind))
            unit="m" if kind=="altitude" else "kt"
            def val(v):return "" if math.isinf(v) else f"{v:.6f}".rstrip('0').rstrip('.')+unit
            return val(lo)+"|"+val(hi), val(norm) if norm is not None else (val(lo) if lo==hi else "")
        cells=[]
        for fix_id in ids:
            altitude,norm=bounds(fix_id,"altitude");speed,_=bounds(fix_id,"speed")
            cells.extend([fix_id,altitude,speed,norm])
        approach.upsert("ID",approach_leg_id,{"Active":True,"ToRunway":runway_id,"ToLegList":"","AircraftCondition":"","FlightPlanCondition":"","ProfileGenerationFlightPlanCondition":"","WaypointList":"","GlideSlopeRoundingValue":"1000ft","KeepOrder":False,"ShortCutToFinal":False,"DecisionPointToLegChoice":"Converted"})
        approach.find("ID",approach_leg_id)[0][approach.columns.index("WaypointList")]=",".join(cells)
        files=[]
        for table,relative in [(waypoints,wp_relative),(approach,app_relative)]:
            target=directory/relative; staged=folder/relative
            table.path=staged;table.save()
            files.append({"relative":relative.as_posix(),"before_sha256":digest(target.read_bytes()) if target.exists() else None,"after_sha256":digest(staged.read_bytes())})
        receipt={"plan_id":plan_id,"project_id":project_id,"source_id":draft["source_id"],"draft_sha256":digest((folder/"draft.json").read_bytes()),"version":manifest["version"],"files":files,
                 "manifest_sha256":digest((directory/"project.json").read_bytes()),"inputs_sha256":digest((folder/"inputs.json").read_bytes()),"adapter_sha256":digest((folder/"adapter.json").read_bytes()),
                 "route_id":route_id,"approach_leg_id":approach_leg_id,"runway_id":runway_id,"airport_id":draft["airport_id"],"fix_chain":ids,
                 "excluded_routes":[r["id"] for r in draft["routes"] if r["id"]!=route_id],"not_executed_notes":draft["operational_notes"],"purpose":draft["purpose"],
                 "required_preprocessing":["estimate_times","calculate_profiles"],"application_validated":False}
        write_json(folder/"plan.json",receipt)
        return {"state":"planned","plan":receipt,"validation":result,"project_modified":False}

    @project_operation
    def apply(self, project_id, plan_id):
        directory,manifest=self.bridge.manifest(project_id);self.bridge.require_idle(directory)
        if not re.fullmatch(r"[a-f0-9]{32}",plan_id):raise ValueError("Invalid plan ID")
        folder=directory/"procedure_plans"/plan_id;plan=json.loads(read_text(folder/"plan.json"))
        if plan["project_id"]!=project_id or plan["version"]!=manifest["version"] or manifest["version"]!="B5":raise ValueError("Plan target mismatch or unverified version")
        if (folder/"applied.json").exists():raise ValueError("Plan already applied; build a new plan for another edit")
        original_manifest=(directory/"project.json").read_bytes()
        if "manifest_sha256" not in plan:raise ValueError("Legacy plan lacks current source binding; rebuild it")
        if digest(original_manifest)!=plan["manifest_sha256"]:raise ValueError("Project revision changed; rebuild plan")
        for filename,snapshot in [("inputs.json",source_snapshot(directory)),("adapter.json",adapter_snapshot(self.bridge,manifest["version"]))]:
            key="inputs_sha256" if filename=="inputs.json" else "adapter_sha256"
            if digest((folder/filename).read_bytes())!=plan[key] or json.loads(read_text(folder/filename))!=snapshot:raise ValueError("Project inputs or adapter changed; rebuild plan")
        self.source(directory,plan["source_id"])
        draft=json.loads(read_text(folder/"draft.json"))
        if digest((folder/"draft.json").read_bytes())!=plan["draft_sha256"] or not self.validate(project_id,draft)["importable"]:raise ValueError("Draft changed or invalid")
        pending=[]
        for item in plan["files"]:
            relative=Path(item["relative"]); target=(directory/relative).resolve();staged=(folder/relative).resolve()
            if relative.is_absolute() or not target.is_relative_to((directory/"data").resolve()) or not staged.is_relative_to(folder.resolve()) or target.name not in ["Waypoint.csv","ApproachLeg.csv"]:raise ValueError("Invalid staged destination")
            before=target.read_bytes() if target.exists() else None
            if (digest(before) if before is not None else None)!=item["before_sha256"] or digest(staged.read_bytes())!=item["after_sha256"]:raise ValueError("Project or plan changed; rebuild plan")
            pending.append((target,staged,before))
        committed=[]
        try:
            for target,staged,before in pending:
                backup=folder/"before"/target.relative_to(directory)
                if before is not None:backup.parent.mkdir(parents=True,exist_ok=True);backup.write_bytes(before)
                target.parent.mkdir(parents=True,exist_ok=True)
                temporary=target.with_suffix(".csv."+plan_id+".tmp");temporary.write_bytes(staged.read_bytes())
                os.replace(temporary,target);committed.append((target,before))
            revision=mark_modified(directory)
            receipt={"project_id":project_id,"plan_id":plan_id,"state":"applied","files":plan["files"],"model_revision":revision,"application_validated":False,"scope":"selected normal arrival fix chain only; retained notes/excluded routes are not executed"}
            write_json(folder/"applied.json",receipt)
        except Exception:
            for target,before in reversed(committed):
                if before is None:target.unlink(missing_ok=True)
                else:target.write_bytes(before)
            (directory/"project.json").write_bytes(original_manifest)
            raise
        return receipt
