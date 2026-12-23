"""Run a synthetic two-branch approach check offline. No simulator or PDF required."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from route_audit import check_paths


def leg(name, sequence, links=(), runway=None):
    return {"id": name, "fix_ids": sequence.split(), "runway_id": runway,
            "successors": [{"leg_id": dest} for dest in links]}


def main():
    # Points inside a leg form solid edges. Links to the next leg are dashed.
    positions = {"GATE": (1, 0), "SPLIT": (2, 0), "L1": (3, -1), "L2": (4, -1),
                 "R1": (3, 1), "R2": (4, 1), "IF": (5, 0), "FAF": (6, 0)}
    network = {
        "fixes": [{"id": k, "role": "published", "location": {"lat": y / 10, "lon": x / 10}}
                  for k, (x, y) in positions.items()],
        "entry_leg_ids": ["ENTRY"],
        "legs": [leg("ENTRY", "GATE SPLIT", ("LEFT", "RIGHT")),
                 leg("LEFT", "L1 L2", ("FINAL",)), leg("RIGHT", "R1 R2", ("FINAL",)),
                 leg("FINAL", "IF FAF", runway="SYN_09")],
    }
    expected = [
        {"name": "LEFT-A", "runway_id": "SYN_09", "fix_ids": "GATE SPLIT L1 L2 IF FAF".split()},
        {"name": "RIGHT-A", "runway_id": "SYN_09", "fix_ids": "GATE SPLIT R1 R2 IF FAF".split()},
    ]
    result = check_paths(network, expected)
    for route in result["paths"]:
        print(route["name"], " -> ".join(route["fix_ids"]), "->", route["runway_id"])
    if not result["passed"]:
        raise SystemExit(result)
    print("PASS: 2 paths,", result["solid_count"], "solid edges,", result["dashed_count"], "links")


if __name__ == "__main__":
    main()
