"""Explicit traffic schedules projected into already modelled AirTOp networks.

No performance library, route or operational procedure is invented here.  Plans
use the same transaction boundary as model plans and require later real runs.
"""
from __future__ import annotations

from pathlib import Path
import copy
import hashlib
import json
import re

from jsonschema import Draft202012Validator
from core import Table, decode_atomic, encode_atomic, read_text
from transactions import stage_plan, apply_plan
from project_lock import project_operation


IDENTITY = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_#.-]{0,99}$"}
TIME = {"type": "string", "pattern": r"^[1-9][0-9]{0,2} [0-2][0-9]:[0-5][0-9]:[0-5][0-9]$"}
OPTIONAL_ID = {"anyOf": [IDENTITY, {"type": "null"}]}


def object_schema(properties, required=None):
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


FLIGHT = object_schema({
    "callsign": IDENTITY, "registration": IDENTITY, "aircraft_type": IDENTITY,
    "phase": {"enum": ["departure", "arrival", "enroute"]},
    "start_time": TIME, "routing_id": IDENTITY,
    "requested_flight_level": {"type": "string", "pattern": r"^FL[0-9]{1,3}$"},
    "haul": {"enum": ["SHORT", "LONG"]},
    "origin_airport": OPTIONAL_ID, "destination_airport": OPTIONAL_ID,
    "departure_runway": OPTIONAL_ID, "sid_id": OPTIONAL_ID,
    "approach_leg_id": OPTIONAL_ID, "arrival_runway": OPTIONAL_ID,
    "evaluation_targets": object_schema({"takeoff_time": TIME, "touchdown_time": TIME}, []),
}, ["callsign", "registration", "aircraft_type", "phase", "start_time", "routing_id", "requested_flight_level"])
SCHEDULE_SCHEMA = object_schema({
    "schema_version": {"const": "1.0"}, "mode": {"enum": ["merge", "replace"]},
    "simulation_window": object_schema({"start_time": TIME, "end_time": TIME}),
    "flights": {"type": "array", "minItems": 1, "maxItems": 20000, "items": FLIGHT},
}, ["schema_version", "mode", "flights"])


def time_seconds(value):
    """AirTOp day 1 starts at zero; calendar dates and local timezones do not apply."""
    if not isinstance(value, str) or not re.fullmatch(TIME["pattern"], value):
        raise ValueError("Use AirTOp time 'day HH:MM:SS', for example '1 03:10:00'")
    day, clock = value.split(" ")
    hour, minute, second = map(int, clock.split(":"))
    if hour > 23:
        raise ValueError("AirTOp hour must be 00 through 23")
    return (int(day)-1)*86400+hour*3600+minute*60+second


def format_time(seconds):
    if type(seconds) is not int or seconds < 0:
        raise ValueError("Time must be a nonnegative integral number of seconds")
    day, remainder = divmod(seconds, 86400)
    if day >= 999:
        raise ValueError("AirTOp schedule day exceeds 999")
    hour, remainder = divmod(remainder, 3600)
    minute, second = divmod(remainder, 60)
    return f"{day+1} {hour:02d}:{minute:02d}:{second:02d}"


def table_at(directory, kind, optional=False):
    paths = list((directory/"data").rglob(kind+".csv"))
    if not paths and optional:
        return None
    if len(paths) != 1:
        raise ValueError(f"Expected one existing {kind}.csv; model this object first")
    table = Table(paths[0])
    if any(len(row) > len(table.columns) for row in table.rows):
        raise ValueError(f"Malformed row in {kind}.csv")
    return table


def rows_by(table, column):
    if table is None:
        return {}
    if column not in table.columns:
        raise ValueError(f"Required identity column {column} absent in {table.path.name}")
    records = {}
    for row in table.rows:
        record = {c: decode_atomic(row[i]) if i < len(row) else "" for i, c in enumerate(table.columns)}
        identity = record[column]
        if not identity or identity in records:
            raise ValueError(f"Missing or duplicate {column} in {table.path.name}: {identity}")
        records[identity] = record
    return records


def aircraft_profile_index(types):
    """Index shipped Name/LinkedNames entries by airframe code and haul."""
    profiles = {}
    for name, record in types.items():
        for token in [name, *record.get("LinkedNames", "").split(",")]:
            key = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_#.-]*)(?:\((SHORT|LONG)\))?", token.strip(), re.I)
            if key:
                profiles.setdefault((key[1].upper(), (key[2] or "").upper()), set()).add(name)
    return profiles


def serialize(table):
    comments = [f"#LineCount={len(table.rows)}" if line.startswith("#LineCount=") else line for line in table.comments]
    return ("\n".join(comments+[";".join(row) for row in table.rows])+"\n").encode("utf-8")


def simulation_window(project_path):
    text = read_text(project_path)
    match = re.search(r"^simulator\.state=(.*)$", text, re.M)
    if not match:
        raise ValueError("Project has no simulator.state; configure its time window first")
    cells = match[1].split(";")
    if len(cells) < 3:
        raise ValueError("Unsupported simulator.state layout")
    start, end = cells[0].replace(r"\:", ":"), cells[2].replace(r"\:", ":")
    if time_seconds(end) <= time_seconds(start):
        raise ValueError("Simulation end must follow its start")
    return {"start_time": start, "end_time": end}


def verify_approach_binding(initial_id, runway_id, approaches, raw_connections):
    """Every reachable terminal must be the requested runway; cycles fail closed."""
    active, finished = set(), set()

    def visit(leg_id):
        if leg_id in active:
            raise ValueError("Approach binding contains a cycle")
        if leg_id in finished:
            return
        leg = approaches.get(leg_id)
        if not leg or leg.get("Active", "true").lower() == "false":
            raise ValueError("Approach binding references a missing or inactive leg: "+leg_id)
        active.add(leg_id)
        raw = raw_connections.get(leg_id, "")
        target_runway = leg.get("ToRunway")
        if raw:
            if target_runway:
                raise ValueError("Approach binding mixes runway and connection termination")
            from approach_encoding import parse_connections
            connections = parse_connections(raw)
            if not connections:
                raise ValueError("Approach binding has an empty or unsupported connection list")
            for connection in connections:
                if not isinstance(connection, dict) or not isinstance(connection.get("leg_id"), str):
                    raise ValueError("Unsupported approach connection representation")
                if connection.get("manoeuvre") not in ["", "None"]:
                    raise ValueError("Approach manoeuvre binding is not yet verified: "+connection.get("manoeuvre", ""))
                visit(connection["leg_id"])
        elif not target_runway:
            raise ValueError("Approach branch does not reach a runway: "+leg_id)
        elif target_runway != runway_id:
            raise ValueError("Approach branch reaches a different arrival runway: "+target_runway)
        active.remove(leg_id)
        finished.add(leg_id)

    visit(initial_id)
    return sorted(finished)


class TrafficService:
    def __init__(self, bridge):
        self.bridge = bridge

    def contract(self):
        return {"schema": SCHEDULE_SCHEMA,
                "write_support": {"B5": "existing flat Routing, AircraftType and airport/procedure references", "B54": "blocked until runtime/projection verification"},
                "time_basis": "AirTOp simulation day HH:MM:SS; start_time is departure/entry time, never an implied landing time",
                "replace_semantics": "Replace all FlightPlan rows; retain existing Aircraft objects to preserve other references",
                "merge_semantics": "Add flights; existing callsigns and already-used registrations are rejected, never silently overwritten",
                "evaluation_targets": "Optional explicit takeoff/touchdown comparison targets; retained for evaluation, not imposed as operational clearances",
                "limits": ["No new aircraft performance, routes, airports, SID or approach definitions", "Only flat Routing.Structure lists of existing airport/waypoint IDs", "No aircraft rotation/chained schedule compiler", "No capacity certification from a single run"]}

    def generate(self, pattern):
        """Expand a deterministic interval pattern, leaving all flight semantics explicit."""
        if not isinstance(pattern, dict) or set(pattern)-{"flight", "count", "interval_seconds", "start_time", "callsign_prefix", "registration_prefix", "mode", "simulation_window"}:
            raise ValueError("Pattern fields: flight,count,interval_seconds,start_time,callsign_prefix,registration_prefix,mode,simulation_window")
        required = {"flight", "count", "interval_seconds", "start_time", "callsign_prefix", "registration_prefix", "mode"}
        if not required <= pattern.keys():
            raise ValueError("Pattern is missing required fields")
        count, interval = pattern["count"], pattern["interval_seconds"]
        if type(count) is not int or not 1 <= count <= 20000 or type(interval) is not int or interval < 1:
            raise ValueError("Count must be 1..20000 and interval_seconds a positive integer")
        for key in ["callsign_prefix", "registration_prefix"]:
            if not isinstance(pattern[key], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_#.-]{0,89}", pattern[key]):
                raise ValueError("Invalid generated identity prefix")
        template = pattern["flight"]
        if not isinstance(template, dict) or {"callsign", "registration", "start_time", "evaluation_targets"} & template.keys():
            raise ValueError("Pattern flight must omit callsign, registration, start_time and absolute evaluation_targets")
        start = time_seconds(pattern["start_time"])
        flights = []
        for index in range(count):
            flights.append({**copy.deepcopy(template), "callsign": pattern["callsign_prefix"]+f"{index+1:04d}",
                            "registration": pattern["registration_prefix"]+f"{index+1:04d}",
                            "start_time": format_time(start+index*interval)})
        schedule = {"schema_version": "1.0", "mode": pattern["mode"], "flights": flights}
        if "simulation_window" in pattern:
            schedule["simulation_window"] = copy.deepcopy(pattern["simulation_window"])
        Draft202012Validator(SCHEDULE_SCHEMA).validate(schedule)
        return {"schedule": schedule, "deterministic": True, "flight_count": count,
                "project_modified": False, "scope": "Schedule generation only; plan validates actual project references"}

    @project_operation
    def plan(self, project_id, schedule):
        directory, manifest = self.bridge.manifest(project_id)
        self.bridge.require_idle(directory)
        encoded = json.dumps(schedule, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > 25_000_000:
            raise ValueError("Schedule exceeds 25 MB")
        Draft202012Validator(SCHEDULE_SCHEMA).validate(schedule)
        if manifest["version"] != "B5":
            return {"state": "blocked", "reason": "Traffic writes are verified only for B5", "project_modified": False}
        window = schedule.get("simulation_window") or simulation_window(directory/"model.prj")
        start, end = time_seconds(window["start_time"]), time_seconds(window["end_time"])
        if end <= start:
            raise ValueError("Simulation window end must follow its start")
        aircraft, flight = table_at(directory, "Aircraft"), table_at(directory, "FlightPlan")
        airport_table = table_at(directory, "Airport")
        airport_key = "ICAOID" if "ICAOID" in airport_table.columns else "ID"
        airports = rows_by(airport_table, airport_key)
        types = rows_by(table_at(directory, "AircraftType"), "Name")
        profiles = aircraft_profile_index(types)
        routes = rows_by(table_at(directory, "Routing"), "ID")
        waypoints = rows_by(table_at(directory, "Waypoint"), "ID")
        runways = rows_by(table_at(directory, "Runway", optional=True), "ID")
        sids = rows_by(table_at(directory, "SID", optional=True), "ID")
        approach_table = table_at(directory, "ApproachLeg", optional=True)
        approaches = rows_by(approach_table, "ID")
        raw_connections = {}
        if approach_table is not None and "ToLegList" in approach_table.columns:
            id_index, connection_index = approach_table.columns.index("ID"), approach_table.columns.index("ToLegList")
            raw_connections = {decode_atomic(row[id_index]): row[connection_index] if connection_index < len(row) else "" for row in approach_table.rows}
        existing_aircraft = rows_by(aircraft, "Registration")
        existing_flights = rows_by(flight, "Callsign")
        required = {"Active", "Callsign", "Aircraft", "ReferenceTime", "ReferenceTimeValue", "OriginInfo", "DestinationInfo", "Routing", "RequestedFlightLevel", "WaypointList", "DepartureTime", "DepartureRunway", "ArrivalRunway", "SID", "InitialApproachLeg"}
        if not required <= set(flight.columns) or not {"Registration", "AircraftTypeAsString"} <= set(aircraft.columns):
            raise ValueError("FlightPlan/Aircraft schema lacks required verified fields")
        seen_callsigns, seen_registrations = set(), set()
        used_registrations = {row.get("Aircraft") for row in existing_flights.values()}
        normalized = []
        for entry in schedule["flights"]:
            value = copy.deepcopy(entry)
            callsign, registration = value["callsign"], value["registration"]
            if callsign in seen_callsigns or registration in seen_registrations:
                raise ValueError("Schedule contains duplicate callsign or registration")
            seen_callsigns.add(callsign); seen_registrations.add(registration)
            if schedule["mode"] == "merge" and (callsign in existing_flights or registration in used_registrations):
                raise ValueError(f"Merge collision: {callsign}/{registration}; choose a new identity or explicit replace")
            haul = value.get("haul", "SHORT")
            code = value["aircraft_type"].upper()
            matches = profiles.get((code, haul)) or profiles.get((code, ""), set())
            if len(matches) != 1:
                raise ValueError(f"Unknown or ambiguous AircraftType profile: {code}({haul})")
            value["haul"] = haul
            value["resolved_aircraft_type_profile"] = next(iter(matches))
            if registration in existing_aircraft and existing_aircraft[registration].get("AircraftTypeAsString", "").upper() != code:
                raise ValueError("Existing aircraft has a different type: "+registration)
            event_start = time_seconds(value["start_time"])
            if not start <= event_start < end:
                raise ValueError("Flight start falls outside [simulation start, end): "+callsign)
            if int(value["requested_flight_level"][2:]) > 600:
                raise ValueError("Requested flight level exceeds FL600")
            for target in value.get("evaluation_targets", {}).values():
                if time_seconds(target) < event_start:
                    raise ValueError("Evaluation target precedes flight start: "+callsign)
            for key in ["origin_airport", "destination_airport", "departure_runway", "sid_id", "approach_leg_id", "arrival_runway"]:
                value.setdefault(key, None)
            origin, destination = value["origin_airport"], value["destination_airport"]
            for airport in [origin, destination]:
                if airport is not None and airport not in airports:
                    raise ValueError("Unknown airport: "+airport)
            if value["phase"] == "departure" and (not origin or not value["departure_runway"]):
                raise ValueError("Departure requires origin_airport and departure_runway")
            if value["phase"] == "arrival" and (origin or not destination or not value["arrival_runway"] or not value["approach_leg_id"]):
                raise ValueError("Arrival entry requires destination, arrival_runway, approach_leg_id and no origin_airport")
            if value["phase"] == "enroute" and any(value[key] for key in ["origin_airport", "destination_airport", "departure_runway", "arrival_runway", "sid_id", "approach_leg_id"]):
                raise ValueError("Enroute traffic must have no airport/procedure bindings")
            if not origin and (value["departure_runway"] or value["sid_id"]):
                raise ValueError("Departure runway/SID requires an origin airport")
            if destination and (not value["arrival_runway"] or not value["approach_leg_id"]):
                raise ValueError("Destination airport requires arrival_runway and approach_leg_id")
            if not destination and (value["arrival_runway"] or value["approach_leg_id"]):
                raise ValueError("Arrival procedure requires a destination airport")
            for runway_key, airport in [("departure_runway", origin), ("arrival_runway", destination)]:
                runway = value[runway_key]
                if runway and (runway not in runways or runways[runway].get("Airport") != airport):
                    raise ValueError("Unknown or wrong-airport runway: "+runway)
            if value["sid_id"]:
                sid = sids.get(value["sid_id"])
                if not sid or sid.get("Airport") != origin or sid.get("Active", "true").lower() == "false":
                    raise ValueError("Unknown, inactive or wrong-airport SID")
                if value["departure_runway"] not in sid.get("RunwayList", "").split(","):
                    raise ValueError("SID does not contain selected departure runway")
            if value["approach_leg_id"]:
                value["resolved_approach_legs"] = verify_approach_binding(value["approach_leg_id"], value["arrival_runway"], approaches, raw_connections)
            route = routes.get(value["routing_id"])
            if route is None:
                raise ValueError("Unknown Routing: "+value["routing_id"])
            tokens = route.get("Structure", "").split()
            if not tokens or any(token not in airports and token not in waypoints for token in tokens):
                raise ValueError("Only flat Routing.Structure airport/waypoint lists are supported")
            if (origin and tokens[0] != origin) or (not origin and tokens[0] in airports):
                raise ValueError("Routing start does not match departure/entry semantics")
            if (destination and tokens[-1] != destination) or (not destination and tokens[-1] in airports):
                raise ValueError("Routing end does not match destination/enroute semantics")
            if any(token in airports for token in tokens[1:-1]):
                raise ValueError("Intermediate airport in Routing is unsupported")
            route_waypoints = [token for token in tokens if token in waypoints]
            if not route_waypoints or len(route_waypoints) != len(set(route_waypoints)):
                raise ValueError("Routing needs non-repeating waypoints")
            value["resolved_waypoints"] = route_waypoints
            normalized.append(value)
        if schedule["mode"] == "replace":
            flight.rows = []
        defaults = {"Active": True, "Haul": "SHORT", "FlightType": "AirCarrier", "ReferenceTime": "Departure", "VariationType": "FixedVariation", "NoTowToDepPPIfNotOnPreviousFPArrPP": False, "NumberOfTouchAndGo": "0", "DCBExemptionStatus": "None", "ParkingPositionAvailableWithin": "00:10:00", "MaxStandOffPositionDuration": "00:20:00", "LastCheckBeforeTakeOffDuration": "00:00:00"}
        for value in normalized:
            if value["registration"] not in existing_aircraft:
                fields = {"AircraftTypeAsString": value["aircraft_type"]}
                if "IsRequestedCTAComplyingWithETAMinMax" in aircraft.columns:
                    fields["IsRequestedCTAComplyingWithETAMinMax"] = False
                aircraft.upsert("Registration", value["registration"], fields)
            fields = {key: val for key, val in defaults.items() if key in flight.columns}
            if "Haul" in flight.columns:
                fields["Haul"] = value["haul"]
            fields.update({"Aircraft": value["registration"], "ReferenceTimeValue": value["start_time"], "DepartureTime": value["start_time"],
                           "OriginInfo": value["origin_airport"] or "", "DestinationInfo": value["destination_airport"] or "",
                           "Routing": value["routing_id"], "RequestedFlightLevel": value["requested_flight_level"],
                           "DepartureRunway": value["departure_runway"] or "", "SID": value["sid_id"] or "",
                           "InitialApproachLeg": value["approach_leg_id"] or "", "ArrivalRunway": value["arrival_runway"] or "", "WaypointList": ""})
            flight.upsert("Callsign", value["callsign"], fields)
            flight.find("Callsign", value["callsign"])[0][flight.columns.index("WaypointList")] = ",".join(cell for waypoint in value["resolved_waypoints"] for cell in [waypoint, "", ""])
        changes = {table.path.relative_to(directory).as_posix(): serialize(table) for table in [aircraft, flight]}
        removed_derived_trajectories = {}
        if schedule["mode"] == "replace":
            removed_flights = set(existing_flights) - seen_callsigns
            for kind in ("SBMTrajectory", "RBMTrajectory"):
                derived = table_at(directory, kind, optional=True)
                if derived is None or "FlightPlan" not in derived.columns:
                    continue
                index = derived.columns.index("FlightPlan")
                kept = [row for row in derived.rows if len(row) <= index or decode_atomic(row[index]) not in removed_flights]
                if len(kept) != len(derived.rows):
                    removed_derived_trajectories[kind] = len(derived.rows) - len(kept)
                    derived.rows = kept
                    changes[derived.path.relative_to(directory).as_posix()] = serialize(derived)
        if "simulation_window" in schedule:
            text = read_text(directory/"model.prj")
            def replace_state(match):
                cells = match[1].split(";")
                cells[0] = cells[1] = window["start_time"].replace(":", r"\:")
                cells[2] = window["end_time"].replace(":", r"\:")
                return "simulator.state="+";".join(cells)
            text, count = re.subn(r"^simulator\.state=(.*)$", replace_state, text, flags=re.M)
            if count != 1:
                raise ValueError("Expected exactly one simulator.state")
            changes["model.prj"] = text.encode("utf-8")
        return stage_plan(self.bridge, project_id, "traffic", changes,
                          {"schedule": schedule, "schedule_sha256": hashlib.sha256(encoded).hexdigest(),
                           "resolved_flights": normalized, "simulation_window": window,
                           "flight_count_before": len(existing_flights), "flight_count_after": len(flight.rows),
                           "removed_derived_trajectories": removed_derived_trajectories,
                           "aircraft_count_after": len(aircraft.rows), "required_preprocessing": ["estimate_times", "calculate_profiles"],
                           "scope": "Existing model references only; real AirTOp checks and execution remain required"}, allow_noop=True)

    def apply(self, project_id, plan_id):
        return apply_plan(self.bridge, project_id, "traffic", plan_id)
