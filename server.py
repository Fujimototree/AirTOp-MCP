"""Local stdio MCP; only explicit project IDs can be edited or executed."""
import argparse
from mcp.server.fastmcp import FastMCP
from core import Bridge
from procedures import ProcedureService
from modeling import ModelingService
from traffic import TrafficService
from evaluation import EvaluationService
from experiments import ExperimentService

parser = argparse.ArgumentParser()
parser.add_argument("--config", required=True)
args = parser.parse_args()
bridge = Bridge(args.config)
procedures = ProcedureService(bridge)
models = ModelingService(bridge)
traffic = TrafficService(bridge)
evaluation = EvaluationService(bridge)
experiments = ExperimentService(bridge)
mcp = FastMCP("AirTOp modeling, traffic and evidence bridge")


@mcp.tool()
def diagnose_environment() -> dict:
    """Check paths, exact releases, persisted schemas and each configured Java; never enables an unverified runtime."""
    return bridge.doctor()


@mcp.tool()
def get_modeling_contract() -> dict:
    """Get typed airport, airspace and normal approach-network inputs plus native editing limits."""
    return models.contract()


@mcp.tool()
def list_object_types(version: str, search: str = "", offset: int = 0, limit: int = 40) -> dict:
    """Search/page real persisted object schemas from this exact installed version."""
    return models.catalog(version, search, offset, limit)


@mcp.tool()
def get_object_schema(version: str, object_type: str, project_id: str | None = None) -> dict:
    """Read actual writable columns and distinguish computed UI properties. Does not infer field semantics."""
    return models.schema(version, object_type, project_id)


@mcp.tool()
def read_model_objects(project_id: str, object_type: str, offset: int = 0, limit: int = 20, object_id: str | None = None) -> dict:
    """Read/page raw serialized object cells from an owned project, optionally by identity."""
    return models.query(project_id, object_type, offset, limit, object_id)


@mcp.tool()
def plan_model_changes(project_id: str, changes: list[dict]) -> dict:
    """Preview native object upserts against installed columns, unique IDs and selected references. Compound cells require explicit raw_fields; operational semantics still need AirTOP checks."""
    return models.plan_native(project_id, changes)


@mcp.tool()
def plan_airport_model(project_id: str, model: dict) -> dict:
    """Preview B5 airport, physical/logical runways and controller from explicit coordinates/metres. Surface traffic needs a separate ground network."""
    return models.plan_airport(project_id, model)


@mcp.tool()
def plan_airspace_model(project_id: str, model: dict) -> dict:
    """Preview B5 polygon/block/sector/controller inputs with explicit metre altitude bounds. Does not establish 3D airspace completeness."""
    return models.plan_airspace(project_id, model)


@mcp.tool()
def read_zsfz_chart_tables(project_id: str, source_ids: dict[str,str]) -> dict:
    """Review prepared ZSFZ 2024 vector PDFs. Map 4Y01, 4Z01..06, 3C, 3D, 4C, 4D to source IDs. Cross-check paths; no edits."""
    from chart_tables import review
    return review(bridge, project_id, source_ids)


@mcp.tool()
def audit_approach_paths(network: dict, expected_routes: list[dict]) -> dict:
    """Expand all Approach Leg branches to Final. Compare with {name,fix_ids,runway_id} itineraries through FAF. No edits."""
    from route_audit import check_paths
    return check_paths(network,expected_routes)


@mcp.tool()
def plan_approach_network(project_id: str, network: dict) -> dict:
    """Preview normal waypoint chains and direct branching/merging connections, Final first; retain point altitude/IAS limits and flag overlapping solid/dashed segments."""
    return models.plan_network(project_id, network)


@mcp.tool()
def create_auxiliary_fix(from_fix: dict, to_fix: dict, auxiliary_id: str, fraction: float = 0.5) -> dict:
    """Calculate a labelled modeling-only point inside an explicitly selected TF segment. Does not create a published fix, add constraints or modify a project."""
    return models.auxiliary_fix(from_fix, to_fix, auxiliary_id, fraction)


@mcp.tool()
def apply_model_plan(project_id: str, plan_id: str) -> dict:
    """Apply an unchanged owned model plan with lock, stale guards, before snapshots and rollback; invalidates previous run evidence."""
    return models.apply(project_id, plan_id)


@mcp.tool()
def get_traffic_contract() -> dict:
    """Get strict schedule/pattern schemas and departure/arrival/enroute binding requirements."""
    return traffic.contract()


@mcp.tool()
def generate_traffic_schedule(pattern: dict) -> dict:
    """Generate explicit unique flights/times from a bounded pattern; does not modify or run a model."""
    return traffic.generate(pattern)


@mcp.tool()
def plan_traffic_import(project_id: str, schedule: dict) -> dict:
    """Preview merge/replace traffic against existing aircraft types, routes, runways and procedures; clear derived state and retain evaluation targets."""
    return traffic.plan(project_id, schedule)


@mcp.tool()
def apply_traffic_plan(project_id: str, plan_id: str) -> dict:
    """Apply a source-bound traffic plan with rollback and a new model revision; previous run results become historical."""
    return traffic.apply(project_id, plan_id)


@mcp.tool()
def get_evaluation_contract() -> dict:
    """Read event-based completion/throughput/delay definitions and metrics requiring additional evidence."""
    return evaluation.contract()


@mcp.tool()
def evaluate_run(project_id: str, options: dict | None = None) -> dict:
    """Evaluate the current revision/run using fresh hashed output, actual movements, completion and explicit targets; unknown capacity/separation/workload stay unknown."""
    return evaluation.evaluate(project_id, options)


@mcp.tool()
def get_experiment_contract() -> dict:
    """Get demand-scenario, serial execution and descriptive comparison requirements."""
    return experiments.contract()


@mcp.tool()
def clone_project(project_id: str, label: str = "scenario") -> dict:
    """Clone an owned idle model for reuse, excluding prior generated output and retaining source identity."""
    return experiments.clone_project(project_id, label)


@mcp.tool()
def create_experiment(project_id: str, label: str, scenarios: list[dict]) -> dict:
    """Create independent scenarios from one owned model; validate every traffic schedule before applying any. Does not run AirTOP."""
    return experiments.create(project_id, label, scenarios)


@mcp.tool()
def start_experiment(experiment_id: str, estimate_times: bool = True, calculate_profiles: bool = True) -> dict:
    """Start a bounded asynchronous supervisor: run and evaluate scenarios serially; retain failures explicitly."""
    return experiments.start(experiment_id, estimate_times, calculate_profiles)


@mcp.tool()
def get_experiment_status(experiment_id: str) -> dict:
    """Read batch and individual scenario states, including blocked/failed/unfinished cases."""
    return experiments.status(experiment_id)


@mcp.tool()
def compare_experiment(experiment_id: str) -> dict:
    """Compare observed throughput, completion and explicit-target delays; no automatic airport-capacity acceptance."""
    return experiments.compare(experiment_id)


@mcp.tool()
def inspect_installations() -> dict:
    """Read configured versions and their runtime/offline validation status."""
    return bridge.inspect_installations()


@mcp.tool()
def create_project(version: str, label: str = "proof", template: str = "simple") -> dict:
    """Create a new independent project from a matching version's installed sample."""
    return bridge.create_project(version, label, template)


@mcp.tool()
def inspect_project(project_id: str) -> dict:
    """Read actual project headers and object counts without changing the project."""
    return bridge.inspect_project(project_id)


@mcp.tool()
def set_airport_name(project_id: str, airport_id: str, name: str) -> dict:
    """Edit an existing airport in a project copy using the version's identity field."""
    return bridge.set_airport_name(project_id, airport_id, name)


@mcp.tool()
def configure_airport_name_watch(project_id: str, step: str = "01:00:00") -> dict:
    """Add periodic Airport.Name output, with B5 or B54 output/adapter configuration."""
    return bridge.configure_airport_name_watch(project_id, step)


@mcp.tool()
def validate_project_static(project_id: str) -> dict:
    """Check airport IDs and watch references; this is not AirTOp's full project check."""
    return bridge.validate_project_static(project_id)


@mcp.tool()
def start_run(project_id: str, estimate_times: bool = False, calculate_profiles: bool = False) -> dict:
    """Queue a bounded run using an enabled isolated runtime; returns immediately."""
    return bridge.start_run(project_id, estimate_times, calculate_profiles)


@mcp.tool()
def get_procedure_contract() -> dict:
    """Get the strict evidence/units/graph draft schema and version-specific import limits."""
    return procedures.contract()


@mcp.tool()
def prepare_procedure_source(project_id: str, source_path: str) -> dict:
    """Snapshot an allowed local PDF/structured source, hash it, extract text and render pages. Does not interpret charts."""
    return procedures.prepare(project_id, source_path)


@mcp.tool()
def validate_procedure_draft(project_id: str, draft: dict) -> dict:
    """Check evidence, coordinates, units, graph continuity, bounds and true/magnetic track consistency. Not a flight validation."""
    return procedures.validate(project_id, draft)


@mcp.tool()
def plan_procedure_import(project_id: str, draft: dict, route_id: str, runway_id: str, approach_leg_id: str) -> dict:
    """Dry-run one normal arrival TF fix chain into versioned AirTOp tables. Unsupported semantics block writes. Retain excluded routes/notes."""
    return procedures.plan(project_id, draft, route_id, runway_id, approach_leg_id)


@mcp.tool()
def apply_procedure_plan(project_id: str, plan_id: str) -> dict:
    """Apply an unchanged B5 plan with before snapshots, stale-file guards and rollback. Requires later real AirTOp checks."""
    return procedures.apply(project_id, plan_id)


@mcp.tool()
def get_run_status(project_id: str) -> dict:
    """Read job state; terminal states include succeeded, completed_with_issues, failed."""
    return bridge.get_run_status(project_id)


@mcp.tool()
def read_results(project_id: str) -> dict:
    """Read fresh output evidence, trajectory rows and errors from this specific run."""
    return bridge.read_results(project_id)


if __name__ == "__main__":
    mcp.run(transport="stdio")
