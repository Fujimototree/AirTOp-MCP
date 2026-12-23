"""Schema-discovered native edits and typed airport/airspace study builders.

Native plans deliberately expose persisted fields instead of pretending every
AirTOP object has a version-independent API. Actual application checks remain
necessary, especially for condition expressions and ground operations.
"""
from pathlib import Path
import copy
import json
import math
import re
from jsonschema import Draft202012Validator
from core import Table, decode_atomic, encode_atomic, read_text, split_fields
from procedures import dms, geometry, parse_airtop_coordinate
from transactions import stage_plan, apply_plan, sha256
from approach_encoding import encode_connections
from project_lock import project_operation


def obj(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required, "additionalProperties": False}


S = {"type": "string", "minLength": 1}
ID = {"type": "string", "pattern": r"^[A-Za-z0-9_#.-]{1,100}$"}
N = {"type": "number"}
COORD = obj({"lat": {"type": "number", "minimum": -90, "maximum": 90},
             "lon": {"type": "number", "minimum": -180, "maximum": 180}})
SCALAR = {"type": ["string", "number", "boolean"]}
CHANGE = obj({"object_type": S, "key_field": S, "object_id": S,
              "fields": {"type": "object", "additionalProperties": SCALAR},
              "raw_fields": {"type": "object", "additionalProperties": {"type": "string"}},
              "copy_from": S}, ["object_type", "key_field", "object_id", "fields"])
AIRPORT_SCHEMA = obj({"schema_version": {"const": "1.0"}, "airport_id": ID, "name": S,
    "location": COORD, "elevation_m": N, "magnetic_variation_deg_east": {"type": "number", "minimum": -180, "maximum": 180},
    "ground_mode": {"enum": ["airborne_only", "surface"]},
    "runways": {"type": "array", "minItems": 1, "items": obj({"base_id": ID,
        "base_location": COORD, "end_location": COORD, "width_m": {"type": "number", "exclusiveMinimum": 0},
        "base_displacement_m": {"type": "number", "minimum": 0}, "end_displacement_m": {"type": "number", "minimum": 0},
        "base_runway_id": ID, "end_runway_id": ID})}})
AIRSPACE_SCHEMA = obj({"schema_version": {"const": "1.0"},
    "polygons": {"type": "array", "items": obj({"id": ID, "points": {"type": "array", "minItems": 3, "items": COORD}})},
    "blocks": {"type": "array", "items": obj({"id": ID, "polygon_id": ID, "min_altitude_m": N, "max_altitude_m": N})},
    "sectors": {"type": "array", "items": obj({"id": ID, "capacity": {"type": "integer", "minimum": 1},
        "blocks": {"type": "array", "minItems": 1, "items": obj({"id": ID, "operation": {"enum": ["In", "Out"]}})},
        "controller_id": ID})}})
NULL_N = {"type": ["number", "null"]}
FIX = obj({"id": ID, "location": COORD, "min_altitude_m": NULL_N, "max_altitude_m": NULL_N,
           "nominal_altitude_m": NULL_N, "min_ias_kt": NULL_N, "max_ias_kt": NULL_N,
           "role": {"enum": ["published", "user_supplied", "synthetic", "auxiliary"]},
           "note": {"type": "string"}})
NETWORK_SCHEMA = obj({"schema_version": {"const": "1.0"}, "airport_id": ID,
    "source_description": S, "purpose": {"enum": ["synthetic_study", "normal_arrival_study"]},
    "fixes": {"type": "array", "minItems": 2, "items": FIX},
    "legs": {"type": "array", "minItems": 1, "items": obj({"id": ID,
        "fix_ids": {"type": "array", "minItems": 1, "items": ID},
        "runway_id": {"type": ["string", "null"]},
        "successors": {"type": "array", "items": obj({"leg_id": ID,
            "aircraft_condition": {"type": "string"}, "flight_plan_condition": {"type": "string"}})}})},
    "entry_leg_ids": {"type": "array", "minItems": 1, "items": ID}})
NETWORK_SCHEMA["properties"]["legs"]["items"]["properties"]["runway_contact_fix_id"] = ID


# B5 GUI exports newer layouts than the shipped reference. Accept only known complete layouts.
B5_EXPORT_HEADERS = {
    "ApproachLeg": "ID Active AircraftCondition FlightPlanCondition ProfileGenerationFlightPlanCondition AircraftCountWaypoint ToRunway GlideSlopeRoundingValue ToLegList WaypointList KeepOrder DescendRateThresholdForTOD InitialMinLocalSeparationDistance LocalSeparationDistanceTolerance DecisionPointDistance DecisionPointPrecision DecisionPointToLegChoice ShortCutToFinal SeparationMode ConditionBasedMinLocalSeparationDistanceList",
    "Holding": "ID ExternalUID Active Waypoint LegLength LegCourse MagneticDeviation TurnDirection MinAltitude MaxAltitude AircraftCondition CheckHoldingDistance AllocateAltitudeAtHoldingBeforeArrivalAtIAFTimeDuration LevelFreeingMode MaxSpeed HoldingGroup MaxAltitudeToLeaveHolding AdditionalMinAltitudeCondition AdditionalMinAltitude AbsorbDelayInSingleHolding DoNotLeaveEarlier MaxAircraftInHoldBeforeUsingOuter ToHoldingList UserEditable PerformanceList",
}
ENVELOPE_KEYS = ("min_altitude_m", "max_altitude_m", "nominal_altitude_m", "min_ias_kt", "max_ias_kt")
NETWORK_SCHEMA["properties"]["legs"]["items"]["properties"]["point_overrides"] = {
    "type":"object", "propertyNames":ID,
    "additionalProperties": obj({**{k:NULL_N for k in ENVELOPE_KEYS}, "note": S})}
NETWORK_SCHEMA["properties"]["expected_routes"] = {
    "type":"array", "minItems":1, "items":obj({"name":S,"fix_ids":{"type":"array","items":ID,"minItems":2},"runway_id":ID})}


def validate(schema, value):
    json.dumps(value, allow_nan=False)
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: str(list(e.path)))
    if errors:
        raise ValueError("; ".join("/".join(map(str, e.path)) + ": " + e.message for e in errors[:12]))


def location(value):
    return dms(value["lat"], True) + " " + dms(value["lon"], False)


def number(value, unit):
    return "" if value is None else (f"{value:.6f}".rstrip("0").rstrip(".") or "0") + unit


def table_bytes(table):
    comments = [f"#LineCount={len(table.rows)}" if c.startswith("#LineCount=") else c for c in table.comments]
    return ("\n".join(comments + [";".join(row) for row in table.rows]) + "\n").encode("utf-8")


KEYS = {"Airport": "ICAOID", "Aircraft": "Registration", "AircraftType": "Name",
        "FlightPlan": "Callsign", "ObjectPropertyWatch": "WatchID", "AdapterSetting": "AdapterName"}
REFERENCES = {
    "BaseRunway": {"Airport": "Airport"}, "Runway": {"Airport": "Airport", "BaseRunway": "BaseRunway"},
    "AirportController": {"Airport": "Airport"}, "RunwaySafetyZone": {"BaseRunway": "BaseRunway"},
    "Waypoint": {"Airport": "Airport"}, "SectorBlock": {"Polygon": "Polygon"},
    "SID": {"Airport": "Airport", "DepartureFix": "Waypoint"},
    "SIDLeg": {"Waypoint": "Waypoint", "ArcCenter": "Waypoint"},
    "ApproachLeg": {"ToRunway": "Runway", "AircraftCountWaypoint": "Waypoint"},
    "Holding": {"Waypoint": "Waypoint"}}


class ModelingService:
    def __init__(self, bridge):
        self.bridge = bridge

    def contract(self):
        return {"native_change_schema": CHANGE, "airport_schema": AIRPORT_SCHEMA,
                "airspace_schema": AIRSPACE_SCHEMA, "approach_network_schema": NETWORK_SCHEMA,
                "altitude_unit": "m MSL; limits and nominal values are distinct; null stays unknown",
                "native_encoding": "fields are atomic; raw_fields are explicitly serialized AirTOP compound cells, never newline/top-level semicolon",
                "write_support": {"B5": "typed study builders and schema-checked native plans",
                                  "B54": "native offline plans only; typed new model builders blocked until runtime validation"},
                "scope": "persisted object schemas plus limited reference/geometry checks; native condition syntax and all operational semantics require AirTOP checks",
                "approach_scope": "normal FlyBy waypoint networks, direct non-manoeuvring connections; no missed/hold/CF/CA/RF event compiler"}

    def _installed_schema(self, root, kind):
        """B5 default-project contains old headers; its shipped reference has migrated columns."""
        default = root / "resources/airtop/profile/default-project"
        paths = list(default.rglob(kind + ".csv"))
        reference = list((root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference").rglob(kind + ".csv"))
        if len(paths) != 1:
            if not paths and len(reference) == 1:
                table = Table(reference[0])
                table.rows = []
                return table, reference[0].relative_to(root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference"), reference[0]
            raise ValueError(f"No unique installed schema for {kind}")
        table = Table(paths[0])
        selected = paths[0]
        if len(reference) == 1:
            migrated = Table(reference[0])
            if set(table.columns) <= set(migrated.columns):
                old_rows, columns = table.rows, table.columns
                migrated.rows = [[dict(zip(columns, row)).get(c, "") for c in migrated.columns] for row in old_rows]
                table, selected = migrated, reference[0]
        return table, paths[0].relative_to(default), selected

    def catalog(self, version, search="", offset=0, limit=40):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100 or not isinstance(search, str):
            raise ValueError("Use a text search, nonnegative offset and limit 1..100")
        root, _ = self.bridge.installation(version)
        base = root / "resources/airtop/profile/default-project"
        types = []
        for path in sorted(base.rglob("*.csv")):
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", path.stem):
                continue
            try:
                table, relative, selected = self._installed_schema(root, path.stem)
            except (ValueError, UnicodeError):
                continue
            types.append({"object_type": path.stem, "columns": len(table.columns),
                          "relative": relative.as_posix(), "header": table.comments[0],
                          "schema_source": selected.relative_to(root).as_posix()})
        matching = [item for item in types if search.casefold() in item["object_type"].casefold()]
        return {"version": version, "types": matching[offset:offset + limit], "count": len(types), "matched": len(matching),
                "offset": offset, "next_offset": offset + limit if offset + limit < len(matching) else None,
                "scope": "installed persisted CSV schemas; not a claim all objects are validated builders"}

    def native(self, directory, manifest, kind):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", kind):
            raise ValueError("Invalid object type")
        root, _ = self.bridge.installation(manifest["version"])
        schema, schema_relative, _ = self._installed_schema(root, kind)
        current = list((directory / "data").rglob(kind + ".csv"))
        if len(current) > 1:
            raise ValueError(f"Ambiguous project table {kind}")
        relative = Path("data") / schema_relative
        if current:
            old = Table(current[0])
            extra = set(old.columns) - set(schema.columns)
            if (extra and manifest["version"] == "B5" and kind in B5_EXPORT_HEADERS
                    and old.columns == B5_EXPORT_HEADERS[kind].split()
                    and old.comments[0] == schema.comments[0]):
                migrated = copy.deepcopy(old)
                # B5 omits compound definitions on empty GUI tables. Without them the
                # loader falls back to a shorter legacy record and loses every ToLeg edge.
                for header in schema.comments:
                    if "[" in header and not any(c.startswith(header.split("[")[0]+"[") for c in migrated.comments):
                        migrated.comments.append(header)
                if kind == "ApproachLeg" and not any(c.startswith("#ConditionBasedMinLocalSeparationDistanceList[") for c in migrated.comments):
                    migrated.comments.append("#ConditionBasedMinLocalSeparationDistanceList[AircraftPairCondition;SeparationDistance;SeparationMode]")
                if kind == "Holding" and not any(c.startswith("#PerformanceList[") for c in migrated.comments):
                    migrated.comments.append("#PerformanceList[Altitude;MinTurnSpeed;MaxTurnSpeed;MinIAS;MaxIAS]")
                schema = migrated
            elif extra:
                reference = list((root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference").rglob(kind + ".csv"))
                if len(reference) != 1:
                    raise ValueError(f"Installed schema would discard fields from {kind}: {sorted(extra)}")
                matched = Table(reference[0])
                if not set(old.columns) <= set(matched.columns):
                    raise ValueError(f"Installed schemas would discard fields from {kind}: {sorted(extra)}")
                schema = matched
            schema.rows = []
            for row in old.rows:
                if len(row) > len(old.columns):
                    raise ValueError(f"Malformed row in {kind}")
                values = dict(zip(old.columns, row))
                legacy_blocks = values.get("SectorBlockList", "")
                if kind == "ATCSector" and legacy_blocks and "," not in legacy_blocks:
                    values["SectorBlockList"] = legacy_blocks + ",In,"
                schema.rows.append([values.get(c, "") for c in schema.columns])
            relative = current[0].relative_to(directory)
        return schema, relative

    def schema(self, version, object_type, project_id=None):
        root, _ = self.bridge.installation(version)
        if project_id:
            directory, manifest = self.bridge.manifest(project_id)
            if manifest["version"] != version:
                raise ValueError("Requested version differs from project")
            table, relative = self.native(directory, manifest, object_type)
        else:
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", object_type):
                raise ValueError("Invalid object type")
            table, relative, _ = self._installed_schema(root, object_type)
        customizer = root / "resources/airtop/customizers" / (object_type + ".fcl")
        properties = []
        if customizer.is_file():
            properties = list(dict.fromkeys(re.findall(r"^\s*property\s+\S+\s+(\S+)", read_text(customizer), re.M)))
        key = "ID" if object_type == "Airport" and version == "B54" else KEYS.get(object_type, "ID")
        return {"version": version, "object_type": object_type, "header": table.comments[0],
                "columns": table.columns, "identity_field": key if key in table.columns else None,
                "relative": relative.as_posix(), "schema_sha256": sha256(("\n".join(table.comments[:2])).encode()),
                "customizer_properties": properties,
                "computed_or_unpersisted_properties": [p for p in properties if p not in table.columns],
                "note": "Only columns are writable here; customizer presence alone does not make a field persisted"}

    def query(self, project_id, object_type, offset=0, limit=20, object_id=None):
        if not isinstance(offset, int) or offset < 0 or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("Use nonnegative offset and limit 1..100")
        directory, manifest = self.bridge.manifest(project_id)
        table, relative = self.native(directory, manifest, object_type)
        key = "ID" if object_type == "Airport" and manifest["version"] == "B54" else KEYS.get(object_type, "ID")
        rows = table.find(key, object_id) if object_id is not None else table.rows
        selected = rows[offset:offset + limit]
        return {"project_id": project_id, "object_type": object_type, "total": len(rows),
                "offset": offset, "next_offset": offset + limit if offset + limit < len(rows) else None,
                "rows": [dict(zip(table.columns, r)) for r in selected],
                "encoding": "raw serialized cells; decode only known atomic fields", "relative": relative.as_posix()}

    def _reference_errors(self, directory, manifest, tables):
        errors = []
        def ids(kind):
            table = tables.get(kind)
            if table is None:
                try:
                    table, _ = self.native(directory, manifest, kind)
                except ValueError:
                    return set()
            key = "ID" if kind == "Airport" and manifest["version"] == "B54" else KEYS.get(kind, "ID")
            if key not in table.columns:
                return set()
            return {decode_atomic(r[table.columns.index(key)]) for r in table.rows}
        for kind, table in tables.items():
            key = "ID" if kind == "Airport" and manifest["version"] == "B54" else KEYS.get(kind, "ID")
            if key in table.columns:
                values = [decode_atomic(r[table.columns.index(key)]) for r in table.rows]
                if any(not v for v in values) or len(values) != len(set(values)):
                    errors.append(f"{kind}: empty or duplicate identity")
            for column, target in REFERENCES.get(kind, {}).items():
                if column not in table.columns:
                    continue
                available = ids(target)
                for row in table.rows:
                    value = decode_atomic(row[table.columns.index(column)])
                    if value and value not in available:
                        errors.append(f"{kind}.{column}: missing {target} {value}")
        return errors

    @project_operation
    def plan_native(self, project_id, changes, metadata=None, placeholder_removals=()):
        directory, manifest = self.bridge.manifest(project_id)
        self.bridge.require_idle(directory)
        if not isinstance(changes, list) or not changes:
            raise ValueError("Supply nonempty object changes")
        tables, relatives, summary = {}, {}, []
        for change in changes:
            validate(CHANGE, change)
            kind, key, identity = change["object_type"], change["key_field"], change["object_id"]
            if kind not in tables:
                tables[kind], relatives[kind] = self.native(directory, manifest, kind)
            table = tables[kind]
            if key not in table.columns:
                raise ValueError(f"Identity field absent: {kind}.{key}")
            if not identity or any(c in identity for c in "\r\n\0;,\\"):
                raise ValueError("Object identity contains serialization separators")
            fields, raw = change["fields"], change.get("raw_fields", {})
            if set(fields) & set(raw) or key in fields or key in raw:
                raise ValueError("Identity is separate, and atomic/raw fields must not overlap")
            missing = (set(fields) | set(raw)) - set(table.columns)
            if missing:
                raise ValueError(f"Fields absent in installed {kind}: {sorted(missing)}")
            matches = table.find(key, identity)
            if len(matches) > 1:
                raise ValueError("Ambiguous existing object")
            if not matches and "copy_from" in change:
                source = table.find(key, change["copy_from"])
                if len(source) != 1:
                    raise ValueError("copy_from must select one object in this project")
                table.rows.append(list(source[0]))
                table.rows[-1][table.columns.index(key)] = encode_atomic(identity)
            table.upsert(key, identity, fields)
            row = table.find(key, identity)[0]
            for field, value in raw.items():
                if any(c in value for c in "\r\n\0") or len(split_fields(value)) != 1:
                    raise ValueError("A raw cell must be one serialized field without line breaks")
                row[table.columns.index(field)] = value
            summary.append({"object_type": kind, "object_id": identity,
                            "operation": "update" if matches else "create", "fields": list(fields) + list(raw)})
        errors = self._reference_errors(directory, manifest, tables)
        if errors:
            return {"state": "blocked", "errors": errors[:100], "project_modified": False}
        payload = {relatives[k].as_posix(): table_bytes(t) for k, t in tables.items()}
        payload.update({path: None for path in placeholder_removals})
        info = {"kind": "native_object_changes", "objects": summary,
                "validation_scope": "installed columns, unique IDs and selected simple references only",
                "not_checked": ["all compound references", "condition expressions", "professional procedure conformance", "application runtime"]}
        if metadata:
            info.update(metadata)
        return stage_plan(self.bridge, project_id, "model", payload, info)

    def apply(self, project_id, plan_id):
        return apply_plan(self.bridge, project_id, "model", plan_id)

    def _defaults(self, version, kind):
        root, _ = self.bridge.installation(version)
        paths = list((root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference").rglob(kind + ".csv"))
        if len(paths) != 1:
            return {}
        table = Table(paths[0])
        return dict(zip(table.columns, table.rows[0])) if table.rows else {}

    def _change(self, directory, manifest, kind, identity, fields=None, raw=None, defaults=False):
        table, _ = self.native(directory, manifest, kind)
        key = "ID" if kind == "Airport" and manifest["version"] == "B54" else KEYS.get(kind, "ID")
        base = self._defaults(manifest["version"], kind) if defaults and not table.find(key, identity) else {}
        values = {k: v for k, v in base.items() if k in table.columns and k != key}
        values.update({k: encode_atomic(v) for k, v in (fields or {}).items()})
        values.update(raw or {})
        return {"object_type": kind, "key_field": key, "object_id": identity,
                "fields": {}, "raw_fields": values}

    def _typed(self, project_id):
        directory, manifest = self.bridge.manifest(project_id)
        if manifest["version"] != "B5":
            raise ValueError("Typed model builders require validated B5; B54 supports native offline plans only")
        return directory, manifest

    def _check_final_contact(self, directory, manifest, leg, fixes, runway_row, runway_columns):
        """Check the solid Final chain and record its runway association separately."""
        contact_id = leg.get("runway_contact_fix_id")
        if len(leg["fix_ids"]) < 2 or contact_id and contact_id != leg["fix_ids"][-1]:
            raise ValueError("Final requires a solid internal segment; an explicit runway_contact_fix_id must be its last waypoint")
        runway = dict(zip(runway_columns, runway_row))
        base_table, _ = self.native(directory, manifest, "BaseRunway")
        bases = base_table.find("ID", decode_atomic(runway.get("BaseRunway", "")))
        if len(bases) != 1:
            raise ValueError("Final runway needs one physical BaseRunway")
        base = dict(zip(base_table.columns, bases[0]))
        start = parse_airtop_coordinate(decode_atomic(base["BaseThresholdLocation"]))
        end = parse_airtop_coordinate(decode_atomic(base["EndThresholdLocation"]))
        def metres(text):
            match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(m|ft)\s*", text)
            if not match:
                raise ValueError("Runway width/displacements must have explicit m/ft units for Final contact checks")
            return float(match[1]) * (1 if match[2] == "m" else .3048)
        width = metres(base["Width"])
        start_offset = metres(base.get("BaseThresholdDistance", "0m") or "0m")
        end_offset = metres(base.get("EndThresholdDistance", "0m") or "0m")
        if any(base.get(field) not in (None, "", "Normal") for field in ("BaseThresholdMode", "EndThresholdMode")):
            raise ValueError("Non-normal threshold modes require explicit native handling")
        mid_lat = math.radians((start["lat"] + end["lat"]) / 2)
        def vector(point):
            longitude = (point["lon"] - start["lon"] + 180) % 360 - 180
            return longitude * math.cos(mid_lat) * 111195.08, (point["lat"] - start["lat"]) * 111195.08
        dx, dy = vector(end)
        length = math.hypot(dx, dy)
        if length <= start_offset + end_offset:
            raise ValueError("Physical runway usable extent is invalid")
        final_id = leg["fix_ids"][-1]
        cx, cy = vector(fixes[final_id]["location"])
        along = (cx * dx + cy * dy) / length
        lateral = (cx * dy - cy * dx) / length
        if contact_id and (not start_offset - .5 <= along <= length - end_offset + .5 or abs(lateral) > width / 2 + .5):
            raise ValueError("Final contact point must be inside the known usable physical runway; do not infer it from chart pixels")
        px, py = vector(fixes[leg["fix_ids"][-2]]["location"])
        direction = (cx - px) * dx + (cy - py) * dy
        threshold = decode_atomic(runway.get("Threshold", ""))
        if threshold not in ["BaseThreshold", "EndThreshold"] or direction * (1 if threshold == "BaseThreshold" else -1) <= 0:
            raise ValueError("Final solid segment points against the selected runway direction")
        marker = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(NM|km|m|ft)", runway.get("OuterMarkerDistance", ""), re.I)
        if marker:
            distance = float(marker[1]) * {"NM": 1852, "KM": 1000, "M": 1, "FT": .3048}[marker[2].upper()]
            threshold_projection = start_offset if threshold == "BaseThreshold" else length - end_offset
            remaining = (threshold_projection - along) * (1 if threshold == "BaseThreshold" else -1)
            if distance > 0 and math.hypot(remaining, lateral) < distance:
                raise ValueError("B5 checks the last Final waypoint as FAF, which must be outside OuterMarkerDistance; use an actual FAF and retain ToRunway as the continuation")
        return {"final_waypoint_id": final_id, "contact_fix_id": contact_id,
                "along_physical_runway_m": round(along, 3), "lateral_offset_m": round(lateral, 3),
                "basis": "explicit runway coordinates and orientation; ToRunway continuation checked again by AirTOP"}

    @project_operation
    def plan_airport(self, project_id, model):
        validate(AIRPORT_SCHEMA, model)
        directory, manifest = self._typed(project_id)
        aid, changes = model["airport_id"], []
        for kind, identities in [("BaseRunway", [r["base_id"] for r in model["runways"]]),
                                 ("Runway", [x for r in model["runways"] for x in [r["base_runway_id"], r["end_runway_id"]]]),
                                 ("AirportController", [aid])]:
            existing, _ = self.native(directory, manifest, kind)
            for identity in identities:
                for row in existing.find("ID", identity):
                    owner = decode_atomic(row[existing.columns.index("Airport")])
                    if owner and owner != aid:
                        raise ValueError(f"{kind} {identity} already belongs to another airport")
        runway_ids = []
        for runway in model["runways"]:
            distance = geometry(runway["base_location"], runway["end_location"])[0] * 1852
            if distance <= runway["base_displacement_m"] + runway["end_displacement_m"]:
                raise ValueError("Runway displacement exceeds physical runway length")
            runway_ids.extend([runway["base_runway_id"], runway["end_runway_id"]])
            changes.append(self._change(directory, manifest, "BaseRunway", runway["base_id"], {
                "Airport": aid, "BaseThresholdLocation": location(runway["base_location"]),
                "EndThresholdLocation": location(runway["end_location"]), "BaseThresholdMode": "Normal",
                "EndThresholdMode": "Normal", "BaseThresholdDistance": number(runway["base_displacement_m"], "m"),
                "EndThresholdDistance": number(runway["end_displacement_m"], "m"), "Width": number(runway["width_m"], "m")}))
            for rid, threshold in [(runway["base_runway_id"], "BaseThreshold"), (runway["end_runway_id"], "EndThreshold")]:
                changes.append(self._change(directory, manifest, "Runway", rid,
                    {"Airport": aid, "BaseRunway": runway["base_id"], "Threshold": threshold},
                    {"RunwayUsage": "true,true"}, defaults=True))
        if len(runway_ids) != len(set(runway_ids)) or len({r["base_id"] for r in model["runways"]}) != len(model["runways"]):
            raise ValueError("Duplicate runway identities")
        changes.insert(0, self._change(directory, manifest, "Airport", aid, {
            "Name": model["name"], "2DLocation": location(model["location"]), "Altitude": number(model["elevation_m"], "m"),
            "MagneticDeviation": model["magnetic_variation_deg_east"], "DisableGround": model["ground_mode"] == "airborne_only"}, defaults=True))
        changes.append(self._change(directory, manifest, "AirportController", aid,
            {"Airport": aid, "ExecuteAllTaskInstantaneously": True}, {"RunwayList": ",".join(runway_ids)}, defaults=True))
        removals = []
        root, _ = self.bridge.installation("B5")
        task_refs = list((root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference").rglob("AirportControllerTask.csv"))
        controller_tasks = changes[-1]["raw_fields"].get("WorkloadValuedAirportControllerTaskList", "")
        if controller_tasks and len(task_refs) == 1:
            current_tasks, _ = self.native(directory, manifest, "AirportControllerTask")
            featured = list((directory / "data").rglob("AirportControllerTaskTypeFeatured.*"))
            populated_featured = any(Table(p).rows for p in featured if p.suffix in {".csv", ".wsch"})
            if not populated_featured:
                required_tasks = set(controller_tasks.split(",")[::3])
                table = Table(task_refs[0])
                for row in table.rows:
                    record = dict(zip(table.columns, row))
                    task_id = decode_atomic(record.pop("ID"))
                    if task_id in required_tasks and not current_tasks.find("ID", task_id):
                        changes.append({"object_type": "AirportControllerTask", "key_field": "ID", "object_id": task_id,
                                        "fields": {}, "raw_fields": record})
                removals = [p.relative_to(directory).as_posix() for p in featured if p.suffix in {".csv", ".wsch"}]
        return self.plan_native(project_id, changes, {"kind": "airport", "input": model,
            "assumptions": ["controller task defaults retained from the installed reference; instantaneous tasks for study"],
            "warnings": ["Surface mode requires a separately complete taxi/parking/ground network"] if model["ground_mode"] == "surface" else [],
            "required_preprocessing": ["estimate_times", "calculate_profiles"]}, removals)

    @project_operation
    def plan_airspace(self, project_id, model):
        validate(AIRSPACE_SCHEMA, model)
        directory, manifest = self._typed(project_id)
        changes = []
        for kind, entries in [("Polygon", model["polygons"]), ("SectorBlock", model["blocks"]), ("ATCSector", model["sectors"])]:
            if len({v["id"] for v in entries}) != len(entries):
                raise ValueError(f"Duplicate {kind} IDs")
        for polygon in model["polygons"]:
            points = polygon["points"]
            if len({(p["lat"], p["lon"]) for p in points}) < 3:
                raise ValueError("Polygon requires at least three distinct vertices")
            # Local planar signed area detects degenerate study polygons; no 3D overlap claim.
            area = sum(points[i]["lon"] * points[(i + 1) % len(points)]["lat"] - points[(i + 1) % len(points)]["lon"] * points[i]["lat"] for i in range(len(points)))
            if abs(area) < 1e-12:
                raise ValueError("Degenerate polygon")
            changes.append(self._change(directory, manifest, "Polygon", polygon["id"], {"Generated": False},
                                        {"LocationList": ",".join(location(p) for p in points)}))
        for block in model["blocks"]:
            if block["min_altitude_m"] >= block["max_altitude_m"]:
                raise ValueError("Sector block altitude interval is empty")
            changes.append(self._change(directory, manifest, "SectorBlock", block["id"],
                {"Polygon": block["polygon_id"], "MinAltitude": number(block["min_altitude_m"], "m"),
                 "MaxAltitude": number(block["max_altitude_m"], "m")}, defaults=True))
        known_blocks = {v["id"] for v in model["blocks"]}
        existing, _ = self.native(directory, manifest, "SectorBlock")
        known_blocks.update(decode_atomic(r[existing.columns.index("ID")]) for r in existing.rows)
        controllers = {}
        for sector in model["sectors"]:
            if not any(b["operation"] == "In" for b in sector["blocks"]):
                raise ValueError("Sector requires an inclusion block")
            if any(b["id"] not in known_blocks for b in sector["blocks"]):
                raise ValueError("Sector references a missing block")
            cells = ",".join(item for b in sector["blocks"] for item in [b["id"], b["operation"], ""])
            changes.append(self._change(directory, manifest, "ATCSector", sector["id"],
                {"Capacity": sector["capacity"]}, {"SectorBlockList": cells}, defaults=True))
            controllers.setdefault(sector["controller_id"], []).append(sector["id"])
        for cid, sector_ids in controllers.items():
            current, _ = self.native(directory, manifest, "RadarController")
            existing = current.find("ID", cid)
            old_ids = existing[0][current.columns.index("ATCSectorList")].split(",") if existing else []
            combined = list(dict.fromkeys([x for x in old_ids if x] + sector_ids))
            changes.append(self._change(directory, manifest, "RadarController", cid, {},
                {"ATCSectorList": ",".join(combined)}, defaults=True))
        root, _ = self.bridge.installation("B5")
        task_paths = list((root / "resources/airtop/samples/airport_tma-tracon_arrivals_reference").rglob("RadarControllerTask.csv"))
        if controllers and len(task_paths) == 1:
            tasks = Table(task_paths[0])
            current_tasks, _ = self.native(directory, manifest, "RadarControllerTask")
            for row in tasks.rows:
                record = dict(zip(tasks.columns, row))
                task_id = decode_atomic(record.pop("ID"))
                if not current_tasks.find("ID", task_id):
                    changes.append({"object_type": "RadarControllerTask", "key_field": "ID", "object_id": task_id,
                                    "fields": {}, "raw_fields": record})
        return self.plan_native(project_id, changes, {"kind": "airspace", "input": model,
            "not_checked": ["polygon self-intersection/dateline geometry", "3D overlaps/holes", "traffic coverage", "capacity adequacy", "application runtime"]})

    @project_operation
    def plan_network(self, project_id, network):
        """Compile explicit solid point chains and dashed inter-leg connections."""
        validate(NETWORK_SCHEMA, network)
        directory, manifest = self._typed(project_id)
        fixes = {f["id"]: f for f in network["fixes"]}
        legs = {l["id"]: l for l in network["legs"]}
        if len(fixes) != len(network["fixes"]) or len(legs) != len(network["legs"]):
            raise ValueError("Duplicate fix or approach-leg identity")
        if any(x not in legs for x in network["entry_leg_ids"]):
            raise ValueError("Unknown entry leg")
        runway, _ = self.native(directory, manifest, "Runway")
        solid, dashed, incoming, used = {}, {}, {k: [] for k in legs}, set()
        finals, contact_checks = [], {}
        for leg in legs.values():
            if len(leg["fix_ids"]) < 2:
                raise ValueError("Each B5 ApproachLeg requires at least two internal waypoints; repartition and use an auxiliary point if needed")
            if any(fid not in fixes for fid in leg["fix_ids"]) or len(set(leg["fix_ids"])) != len(leg["fix_ids"]):
                raise ValueError("Approach chain references missing/repeated fixes")
            used.update(leg["fix_ids"])
            if bool(leg["runway_id"]) == bool(leg["successors"]):
                raise ValueError("Each leg must have either a runway or successors")
            for edge in zip(leg["fix_ids"], leg["fix_ids"][1:]):
                if geometry(fixes[edge[0]]["location"], fixes[edge[1]]["location"])[0] < .000001:
                    raise ValueError("Coincident fixes do not form a nonzero solid segment")
                if edge in solid:
                    raise ValueError(f"Solid segment overlaps: {edge}; share one downstream leg")
                solid[edge] = leg["id"]
            if leg["runway_id"]:
                selected = runway.find("ID", leg["runway_id"])
                if len(selected) != 1 or decode_atomic(selected[0][runway.columns.index("Airport")]) != network["airport_id"]:
                    raise ValueError("Final runway is absent or belongs to a different airport")
                if fixes[leg["fix_ids"][-1]]["nominal_altitude_m"] is None:
                    raise ValueError("B5 requires the last Final waypoint's nominal altitude")
                contact_checks[leg["id"]] = self._check_final_contact(directory, manifest, leg, fixes, selected[0], runway.columns)
                finals.append(leg["id"])
            seen_successors = set()
            for successor in leg["successors"]:
                sid = successor["leg_id"]
                if sid not in legs or sid in seen_successors:
                    raise ValueError("Unknown or duplicate successor leg")
                seen_successors.add(sid)
                for field, kind in [("aircraft_condition", "AircraftCondition"), ("flight_plan_condition", "FlightPlanCondition")]:
                    if successor[field]:
                        conditions, _ = self.native(directory, manifest, kind)
                        if len(conditions.find("ID", successor[field])) != 1:
                            raise ValueError(f"Missing named {kind}: {successor[field]}")
                incoming[sid].append(leg["id"])
                edge = (leg["fix_ids"][-1], legs[sid]["fix_ids"][0])
                dashed.setdefault(edge, []).append([leg["id"], sid])
        conflicts = set(solid) & set(dashed)
        if conflicts:
            return {"state": "blocked", "errors": [{"code": "SOLID_DASHED_CONFLICT", "edge": list(e),
                    "remedy": "Repartition the chains; add a documented auxiliary point when needed"} for e in sorted(conflicts)], "project_modified": False}
        if used != set(fixes):
            raise ValueError("Unused fixes in the network; retain them separately or connect them")
        visited, active = set(), set()
        order = []
        def visit(lid):
            if lid in active:
                raise ValueError("Unexpected approach cycle; holding requires its own explicit workflow")
            if lid in visited:
                return
            active.add(lid)
            for nxt in legs[lid]["successors"]:
                visit(nxt["leg_id"])
            active.remove(lid)
            visited.add(lid)
            order.append(lid)
        for entry in network["entry_leg_ids"]:
            visit(entry)
        if visited != set(legs) or not finals:
            raise ValueError("Disconnected approach legs or no runway-contacting Final")
        route_check = None
        if "expected_routes" in network:
            from route_audit import check_paths
            route_check = check_paths(network,network["expected_routes"])
            if not route_check["passed"]:
                return {"state":"blocked","project_modified":False,"errors":[{"code":"CHART_PATH_MISMATCH",**route_check}]}
        changes = []
        for fix in fixes.values():
            lo, hi, nom, slo, shi = (fix[k] for k in ["min_altitude_m", "max_altitude_m", "nominal_altitude_m", "min_ias_kt", "max_ias_kt"])
            if lo is not None and hi is not None and lo > hi:
                raise ValueError("Altitude lower bound exceeds upper bound")
            if slo is not None and slo <= 0 or shi is not None and shi <= 0 or slo is not None and shi is not None and slo > shi:
                raise ValueError("Invalid IAS interval")
            if nom is not None and ((lo is not None and nom < lo) or (hi is not None and nom > hi)):
                raise ValueError("Nominal altitude lies outside hard bounds")
            if lo is None or slo is None:
                raise ValueError(f"B5 requires explicit minimum altitude and IAS for {fix['id']}; retain unknowns in draft until modeling assumptions are supplied")
            existing, _ = self.native(directory, manifest, "Waypoint")
            found = existing.find("ID", fix["id"])
            if found and geometry(parse_airtop_coordinate(decode_atomic(found[0][existing.columns.index("2DLocation")])), fix["location"])[0] > .0001:
                raise ValueError("Existing waypoint coordinates differ; resolve or choose a new identity")
            changes.append(self._change(directory, manifest, "Waypoint", fix["id"],
                {"2DLocation": location(fix["location"]), "Airport": network["airport_id"],
                 "Comment": fix["role"] + ": " + re.sub(r"[;,\r\n]+", " / ", fix["note"]), "UserEditable": True}, defaults=True))
        for lid in order:
            leg = legs[lid]
            cells = []
            overrides = leg.get("point_overrides", {})
            if set(overrides)-set(leg["fix_ids"]):
                raise ValueError("Point override must belong to that chain")
            for fid in leg["fix_ids"]:
                f = {**fixes[fid], **overrides.get(fid,{})}
                if fid in overrides:
                    low, high, nom, slow, fast = [f[k] for k in ENVELOPE_KEYS]
                    if (low is None or slow is None or slow <= 0 or (fast is not None and fast < slow)
                            or (high is not None and low > high) or (nom is not None and
                            (nom < low or (high is not None and nom > high)))
                            or (leg["runway_id"] and fid == leg["fix_ids"][-1] and nom is None)):
                        raise ValueError(f"Invalid point override {lid}/{fid}")
                cells.extend([fid, number(f["min_altitude_m"], "m") + "|" + number(f["max_altitude_m"], "m"),
                              number(f["min_ias_kt"], "kt") + "|" + number(f["max_ias_kt"], "kt"), number(f["nominal_altitude_m"], "m")])
            # ToLegList encoding is filled by the verified compound-cell adapter below.
            approach_schema, _ = self.native(directory, manifest, "ApproachLeg")
            connection_header = next((c for c in approach_schema.comments if c.startswith("#ToLegList[")), None)
            width = len(connection_header.split("[", 1)[1].rstrip("]").split(";")) if connection_header else 17
            connections = encode_connections(manifest["version"], leg["successors"], width)
            extra_fields = {"SeparationMode":"TryVerticalFirst"} if "SeparationMode" in approach_schema.columns else {}
            changes.append(self._change(directory, manifest, "ApproachLeg", lid,
                {**extra_fields, "Active": True, "ToRunway": leg["runway_id"] or "", "KeepOrder": False,
                 "ShortCutToFinal": False, "AircraftCondition": "", "FlightPlanCondition": "",
                 "ProfileGenerationFlightPlanCondition": "", "DecisionPointToLegChoice": "Converted"},
                {"WaypointList": ",".join(cells), "ToLegList": connections}, defaults=True))
        topology = {"route_check": route_check, "final_legs": finals, "creation_order": order,
                    "final_contact_checks": contact_checks, "line_assignment_status": "explicit partition checked; no automatic global coloring claim",
                    "solid_segments": [{"from": a, "to": b, "leg_id": lid} for (a, b), lid in solid.items()],
                    "dashed_connections": [{"from": a, "to": b, "leg_pairs": pairs} for (a, b), pairs in dashed.items()],
                    "runway_associations": [{"from": legs[l]["fix_ids"][-1], "to_runway": legs[l]["runway_id"],
                                             "style": "association; not proof of a solid internal Final"} for l in finals],
                    "junctions": [{"leg_id": lid, "predecessors": incoming[lid],
                                   "successors": [x["leg_id"] for x in legs[lid]["successors"]]} for lid in legs],
                    "auxiliary_fixes": [f for f in fixes.values() if f["role"] == "auxiliary"]}
        return self.plan_native(project_id, changes, {"kind": "approach_network", "input": network,
            "topology": topology, "creation_order": "Final downstream first, then upstream",
            "required_preprocessing": ["estimate_times", "calculate_profiles"],
            "not_compiled": ["missed approach", "holding release", "path terminators other than normal waypoint chains", "manoeuvring/vectoring connections"]})

    def auxiliary_fix(self, from_fix, to_fix, auxiliary_id, fraction=0.5):
        validate(COORD, from_fix)
        validate(COORD, to_fix)
        validate(ID, auxiliary_id)
        if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not 0 < fraction < 1:
            raise ValueError("Auxiliary fraction must lie strictly inside the original TF segment")
        a, b = from_fix, to_fix
        distance, _ = geometry(a, b)
        angle = distance * 1852 / 6371008.8
        if angle < 1e-9 or angle > math.pi - 1e-6:
            raise ValueError("Coincident/antipodal endpoints do not define a unique auxiliary segment")
        lat1, lon1, lat2, lon2 = map(math.radians, [a["lat"], a["lon"], b["lat"], b["lon"]])
        w1, w2 = math.sin((1 - fraction) * angle) / math.sin(angle), math.sin(fraction * angle) / math.sin(angle)
        x = w1 * math.cos(lat1) * math.cos(lon1) + w2 * math.cos(lat2) * math.cos(lon2)
        y = w1 * math.cos(lat1) * math.sin(lon1) + w2 * math.cos(lat2) * math.sin(lon2)
        z = w1 * math.sin(lat1) + w2 * math.sin(lat2)
        return {"id": auxiliary_id, "location": {"lat": math.degrees(math.atan2(z, math.hypot(x, y))), "lon": math.degrees(math.atan2(y, x))},
                "role": "auxiliary", "fraction": fraction, "original_segment": [a, b],
                "basis": "great-circle interpolation on an explicitly selected TF segment; never a published fix or altitude-trigger event",
                "constraints": "No constraints fabricated; original point/segment constraints must retain their original scope"}
