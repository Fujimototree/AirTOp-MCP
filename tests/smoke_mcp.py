from pathlib import Path
import asyncio
import json
import os
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
PACKAGE = Path(__file__).resolve().parents[1]
ROOT = Path(json.loads((PACKAGE / "config.local.json").read_text(encoding="utf-8"))["jobs_root"]).parent.parent
sys.path.insert(0, str(PACKAGE))
from core import Bridge, Table, decode_atomic, read_text


async def main():
    evidence = {"protocol": "official SDK stdio client -> MCP server -> worker -> real AirTOp B5", "started_at": time.time()}
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    parameters = StdioServerParameters(command=sys.executable, args=[str(PACKAGE / "server.py"), "--config", str(PACKAGE / "config.local.json")], env=env)
    async with stdio_client(parameters) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            evidence["tools"] = [t.name for t in (await session.list_tools()).tools]
            print(f"Discovered {len(evidence['tools'])} MCP tools", flush=True)
            async def call(name, arguments=None, expect_error=False):
                result = await session.call_tool(name, arguments or {})
                if expect_error:
                    assert result.isError, f"Expected {name} to be rejected"
                    return {"rejected": True}
                if result.isError:
                    raise RuntimeError(str(result.content))
                value = result.structuredContent
                if value is None:
                    value = json.loads(next(c.text for c in result.content if hasattr(c, "text")))
                return value
            evidence["installations"] = await call("inspect_installations")
            project = await call("create_project", {"version": "B5", "label": "b5-proof"})
            pid = project["project_id"]
            evidence["b5_project"] = project
            marker = "MCP_B5_20261025_MIGRATED"
            await call("set_airport_name", {"project_id": pid, "airport_id": "AP#1", "name": marker})
            evidence["b5_watch"] = await call("configure_airport_name_watch", {"project_id": pid})
            evidence["b5_static_check"] = await call("validate_project_static", {"project_id": pid})
            assert evidence["b5_static_check"]["passed"]
            await call("start_run", {"project_id": pid})
            print("B5 run queued through MCP: " + pid, flush=True)
            # Independent B54 checks while B5's worker runs.
            project54 = await call("create_project", {"version": "B54", "label": "b54-offline"})
            id54 = project54["project_id"]
            evidence["b54_project"] = project54
            evidence["b54_name_edit"] = await call("set_airport_name", {"project_id": id54, "airport_id": "AP#1", "name": "MCP_B54_OFFLINE"})
            evidence["b54_watch"] = await call("configure_airport_name_watch", {"project_id": id54})
            evidence["b54_static_check"] = await call("validate_project_static", {"project_id": id54})
            assert evidence["b54_static_check"]["passed"]
            evidence["b54_runtime_guard"] = await call("start_run", {"project_id": id54}, expect_error=True)
            evidence["path_traversal_guard"] = await call("inspect_project", {"project_id": "../../escape"}, expect_error=True)
            evidence["unknown_airport_guard"] = await call("set_airport_name", {"project_id": id54, "airport_id": "MISSING", "name": "invalid"}, expect_error=True)
            bridge = Bridge(PACKAGE / "config.local.json")
            d54, m54 = bridge.manifest(id54)
            adapter = bridge.table(d54, m54, "AdapterSetting")
            row = adapter.find("AdapterName", "OBJECTPROPERTYWATCHADAPTER")[0]
            features = row[adapter.columns.index("FeatureNames")].split()
            settings = row[adapter.columns.index("Setting")].split(r"\;")
            assert settings[features.index("Active")] == "true"
            watch = bridge.table(d54, m54, "ObjectPropertyWatch")
            watchrow = watch.find("WatchID", "MCP_AIRPORT_NAME")[0]
            assert watchrow[watch.columns.index("OutputMode")] == "File"
            print("B54 offline adapter, output mode and runtime guard passed", flush=True)
            last = None
            deadline = time.monotonic() + 200
            while time.monotonic() < deadline:
                status = await call("get_run_status", {"project_id": pid})
                if status["state"] != last:
                    last = status["state"]
                    print("B5 state: " + last, flush=True)
                if last not in ("queued", "running"):
                    break
                await asyncio.sleep(2)
            else:
                raise TimeoutError("MCP smoke run did not reach a terminal state")
            evidence["b5_results"] = await call("read_results", {"project_id": pid})
            assert evidence["b5_results"]["state"] == "succeeded", evidence["b5_results"]
            name_events = evidence["b5_results"]["airport_name_events"]
            evidence["modified_airport_name_observed_in_runtime_output"] = any(marker in read_text(Path(e["path"])) for e in name_events)
            assert evidence["modified_airport_name_observed_in_runtime_output"], "No runtime output contains the edited airport name"
            evidence["finished_at"] = time.time()
            output = ROOT / "evidence/mcp-smoke-20261025.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"state": evidence["b5_results"]["state"], "exit_code": evidence["b5_results"]["exit_code"], "trajectories": evidence["b5_results"]["trajectories"], "runtime_name_roundtrip": True, "b54": "offline_only", "evidence": str(output)}, ensure_ascii=False), flush=True)


asyncio.run(main())
