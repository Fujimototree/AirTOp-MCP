"""B5 direct ApproachLeg connections, derived from shipped schema + YK enum.

Evidence: evidence/rea_20261119/cfr/B5/YK.java and
B5_multiple_connections.json. One list entry is target ID + 17 values.
This module neither guesses manoeuvring semantics nor drops unknown fields.
"""
import re
from core import decode_atomic, encode_atomic


PARAMETERS = ["manoeuvre", "from_transition_wpt", "to_transition_wpt", "margin_percentage",
              "aircraft_condition", "flight_plan_condition", "dependencies", "step_stretching_count",
              "initial_stretching_heading", "base_heading", "approach_heading", "interception_heading",
              "recursive_manoeuvre", "from_leg_usage", "penalty", "turn_at_waypoint_only", "intercept_final_with_circle"]


def split_cells(value):
    fields, current, escaped = [], [], False
    for char in value:
        if char == "," and not escaped:
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
        escaped = char == "\\" and not escaped
    fields.append("".join(current))
    return fields


def parse_connections(value):
    if not value:
        return []
    if not isinstance(value, str) or any(c in value for c in "\r\n\0;"):
        raise ValueError("Invalid ApproachLeg connection cell")
    cells = split_cells(value)
    # Both target + 16 and target + 17 appear in actual B5 resources.
    # Require an unambiguous entry boundary rather than splitting by comma count alone.
    modes = {"None", "Vectoring", "NonHoldingRoute", "PathStretching"}
    widths = [width for width in (17, 18) if len(cells) % width == 0 and all(
        cells[offset] and cells[offset + 1] in modes for offset in range(0, len(cells), width))]
    if len(widths) != 1:
        raise ValueError("Unknown ToLegList layout; expected target plus 17 parameters")
    width = widths[0]
    entries = []
    for offset in range(0, len(cells), width):
        values = cells[offset + 1:offset + width] + ([""] if width == 17 else [])
        entry = {"leg_id": decode_atomic(cells[offset]),
                 **{k: decode_atomic(v) for k, v in zip(PARAMETERS, values)}}
        if not entry["leg_id"]:
            raise ValueError("Connection target is empty")
        entries.append(entry)
    return entries


def encode_connections(version, successors, width=18):
    if version != "B5":
        raise ValueError("Connection writer is only verified for B5")
    if width not in (17, 18):
        raise ValueError("Unknown ToLegList write width")
    cells = []
    for successor in successors:
        for key in ["leg_id", "aircraft_condition", "flight_plan_condition"]:
            value = successor.get(key, "")
            if value and not re.fullmatch(r"[A-Za-z0-9_#.-]{1,100}", value):
                raise ValueError("Connection conditions must be existing object IDs, not inline expressions")
        values = {k: "" for k in PARAMETERS}
        values.update(manoeuvre="None", recursive_manoeuvre="false", from_leg_usage="BeginToEnd",
                      aircraft_condition=successor.get("aircraft_condition", ""),
                      flight_plan_condition=successor.get("flight_plan_condition", ""))
        cells.append(encode_atomic(successor["leg_id"]))
        cells.extend(encode_atomic(values[k]) for k in PARAMETERS[:width - 1])
    return ",".join(cells)
