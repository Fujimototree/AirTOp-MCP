"""Drive a fresh synthetic modeling and demand experiment through MCP stdio."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parent.parent if PACKAGE.parent.name == "src" else PACKAGE


def coordinate(lat, lon):
    return {"lat": lat, "lon": lon}


def change(kind, identity, fields, raw=None):
    return {"object_type": kind, "key_field": "ID", "object_id": identity,
            "fields": fields, "raw_fields": raw or {}}


async def run(config, evidence):
    summary = {"scope": "Synthetic airway and airport model built through MCP; real B5 execution", "steps": {}}
    evidence.parent.mkdir(parents=True, exist_ok=True)

    def save(name, result):
        summary["steps"][name] = result
        evidence.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return result

    params = StdioServerParameters(command=sys.executable, args=[str(PACKAGE / "server.py"), "--config", str(config)],
                                   env={**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            save("tools", [tool.name for tool in (await session.list_tools()).tools])

            async def call(name, args=None):
                reply = await session.call_tool(name, args or {})
                if reply.isError:
                    save("error", {"tool": name, "message": str(reply.content)})
                    raise RuntimeError(f"{name}: {reply.content}")
                return reply.structuredContent or json.loads(reply.content[0].text)

            async def model(name, args):
                plan = save(name, await call(name, {"project_id": pid, **args}))
                assert plan["state"] == "planned", plan
                result = await call("apply_model_plan", {"project_id": pid, "plan_id": plan["plan"]["plan_id"]})
                assert result["state"] == "applied", result

            project = save("project", await call("create_project", {"version": "B5", "label": "workflow-proof",
                           "template": "simple"}))
            pid = project["project_id"]
            base = coordinate(47.2394167, 123.8996667)
            end = coordinate(47.2129278, 123.9072231)
            await model("plan_airport_model", {"model": {"schema_version": "1.0", "airport_id": "QXST", "name": "Synthetic workflow airport",
                "location": base, "elevation_m": 147.2184, "magnetic_variation_deg_east": 0, "ground_mode": "airborne_only",
                "runways": [{"base_id": "QXST_BASE", "base_location": base, "end_location": end, "width_m": 50,
                             "base_displacement_m": 75, "end_displacement_m": 75, "base_runway_id": "QXST_17", "end_runway_id": "QXST_35"}]}})
            await model("plan_airspace_model", {"model": {"schema_version": "1.0", "polygons": [{"id": "QXP",
                "points": [coordinate(46.5, 122), coordinate(48.9, 122), coordinate(48.9, 125), coordinate(46.5, 125)]}],
                "blocks": [{"id": "QXB", "polygon_id": "QXP", "min_altitude_m": 0, "max_altitude_m": 14000}],
                "sectors": [{"id": "QXS", "capacity": 20, "blocks": [{"id": "QXB", "operation": "In"}], "controller_id": "QXC"}]}})
            def fix(fid, point, altitude, speed, role="synthetic"):
                return {"id": fid, "location": point, "min_altitude_m": altitude, "max_altitude_m": altitude,
                        "nominal_altitude_m": altitude, "min_ias_kt": speed - 24, "max_ias_kt": speed,
                        "role": role, "note": "Synthetic integration fixture"}
            def link(lid):
                return {"leg_id": lid, "aircraft_condition": "", "flight_plan_condition": ""}
            def leg(lid, fixes, targets=(), runway=None):
                return {"id": lid, "fix_ids": fixes, "runway_id": runway, "successors": [link(s) for s in targets]}
            network = {"schema_version": "1.0", "airport_id": "QXST", "source_description": "Synthetic split/merge approach",
                       "purpose": "synthetic_study", "entry_leg_ids": ["QX_ENTRY"],
                       "fixes": [fix("QX_IAF", coordinate(47.80, 123.70), 2400, 230),
                                 fix("QX_SPLIT", coordinate(47.70, 123.75), 2100, 220),
                                 fix("QX_WEST", coordinate(47.63, 123.72), 1800, 210),
                                 fix("QX_EAST", coordinate(47.63, 123.94), 1800, 210),
                                 fix("QX_WFIN", coordinate(47.53, 123.80), 1500, 195),
                                 fix("QX_EFIN", coordinate(47.53, 123.90), 1500, 195),
                                 fix("QX_IF", coordinate(47.47, 123.834), 1420, 185),
                                 fix("QX_FAF", coordinate(47.40, 123.854), 1080, 170)],
                       "legs": [leg("QX_ENTRY", ["QX_IAF", "QX_SPLIT"], ["QX_W", "QX_E"]),
                                leg("QX_W", ["QX_WEST", "QX_WFIN"], ["QX_FINAL"]),
                                leg("QX_E", ["QX_EAST", "QX_EFIN"], ["QX_FINAL"]),
                                leg("QX_FINAL", ["QX_IF", "QX_FAF"], runway="QXST_17")]}
            await model("plan_approach_network", {"network": network})
            await model("plan_model_changes", {"changes": [
                change("RunwaySafetyZone", "QX_SAFE", {"BaseRunway": "QXST_BASE"}, {"LocationList": "N 47 14 25 E 123 53 50,N 47 14 25 E 123 54 35,N 47 12 40 E 123 54 35,N 47 12 40 E 123 53 50"}),
                change("Waypoint", "QX_ENR", {"2DLocation": "N 48 03 00 E 123 35 00", "Airport": "QXST", "UserEditable": True}, {"WPTType": "true,false,false,false,false,false,false"}),
                change("Waypoint", "QX_EXIT", {"2DLocation": "N 47 38 00 E 123 47 00", "Airport": "QXST", "UserEditable": True}, {"WPTType": "true,false,false,false,false,false,false"}),
                change("SIDLeg", "QX_SIDL", {"SIDLegType": "TF", "Waypoint": "QX_EXIT", "MinAltitude": "1000m", "MaxSpeed": "230kt", "TurnDirection": "None", "PointFlyType": "FlyBy"}),
                change("SID", "QX_SID", {"Active": True, "Airport": "QXST", "DepartureFix": "QX_EXIT"}, {"RunwayList": "QXST_35", "SIDLegList": "QX_SIDL"}),
                change("Routing", "QX_ARR", {"Structure": "QX_ENR QX_IAF QXST"}),
                change("Routing", "QX_DEP", {"Structure": "QXST QX_EXIT QX_IAF"}),
            ]})
            window = {"start_time": "1 03:00:00", "end_time": "1 04:30:00"}
            dep = {"phase": "departure", "aircraft_type": "A320", "routing_id": "QX_DEP", "requested_flight_level": "FL100",
                   "origin_airport": "QXST", "departure_runway": "QXST_35", "sid_id": "QX_SID"}
            arr = {"phase": "arrival", "aircraft_type": "A320", "routing_id": "QX_ARR", "requested_flight_level": "FL100",
                   "destination_airport": "QXST", "arrival_runway": "QXST_17", "approach_leg_id": "QX_ENTRY"}
            scenarios = []
            for label, count, interval in [("baseline", 1, 300), ("higher-demand", 2, 180)]:
                flights = []
                for prefix, flight, start in [("DEP", dep, "1 03:10:00"), ("ARR", arr, "1 03:30:00")]:
                    pattern = {"flight": flight, "count": count, "interval_seconds": interval, "start_time": start,
                               "callsign_prefix": "QX" + prefix, "registration_prefix": "QXR" + prefix, "mode": "replace"}
                    generated = await call("generate_traffic_schedule", {"pattern": pattern})
                    flights.extend(generated["schedule"]["flights"])
                scenarios.append({"name": label, "schedule": {"schema_version": "1.0", "mode": "replace", "simulation_window": window, "flights": flights}})
            preview = save("traffic_preview", await call("plan_traffic_import", {"project_id": pid, "schedule": scenarios[0]["schedule"]}))
            assert preview["state"] == "planned", preview
            batch = save("experiment", await call("create_experiment", {"project_id": pid, "label": "workflow-batch", "scenarios": scenarios}))
            eid = batch["experiment_id"]
            live = save("start", await call("start_experiment", {"experiment_id": eid}))
            assert live["state"] == "queued", live
            print(f"Running real AirTOP scenarios: {eid}", flush=True)
            for _ in range(300):
                status = await call("get_experiment_status", {"experiment_id": eid})
                if status["state"] not in ("queued", "running"):
                    save("status", status)
                    break
                await asyncio.sleep(2)
            else:
                raise TimeoutError(eid)
            comparison = save("comparison", await call("compare_experiment", {"experiment_id": eid}))
            print(json.dumps({"experiment": eid, "state": status["state"], "evidence": str(evidence)}, ensure_ascii=False), flush=True)
            assert status["state"] in {"completed", "completed_with_issues"}, status
            assert len(comparison["scenarios"]) == 2, comparison
            for child in status["scenarios"]:
                assessed = save(child["name"], await call("evaluate_run", {"project_id": child["project_id"], "options": {"bin_minutes": 30}}))
                assert assessed["state"] == "evaluated", assessed
                assert child["technical_run_state"] == "succeeded", child
                expected = 1 if child["name"] == "baseline" else 2
                assert assessed["throughput"]["departures"] == expected and assessed["throughput"]["arrivals"] == expected, assessed
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--config", type=Path, default=PACKAGE / "config.local.json")
    cli.add_argument("--evidence", type=Path, required=True)
    arguments = cli.parse_args()
    asyncio.run(run(arguments.config, arguments.evidence))
