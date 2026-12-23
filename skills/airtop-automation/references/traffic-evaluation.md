# Traffic, experiments and evidence-based evaluation

## Bind traffic to the actual model

Read `get_traffic_contract` and inspect actual objects. Import does not create
aircraft performance, airport geometry, Routing, SID or approach definitions.
The supported Routing.Structure is a flat list of existing airport/waypoint IDs.
Departures, arrivals and enroute flights have different required bindings; use
the contract and returned blockers.

Times are AirTOp simulation `day HH:MM:SS`, not calendar or local timezone times.
`start_time` means scheduled departure/entry and never implies a takeoff/touchdown
target. Preserve day crossings and select a suitable simulation window.

For regular demand, `generate_traffic_schedule(pattern)` expands explicit flight
semantics using count, interval_seconds, start_time, unique callsign/registration
prefixes, mode and optional simulation_window. Pattern flight templates omit
callsign, registration, start_time and absolute evaluation_targets. Use explicit
schedules for varying fleets, phases, routes or individual targets; do not replace
supplied traffic with an interval pattern without justification.

Use `plan_traffic_import`, review counts, references and targets, then
`apply_traffic_plan`. Merge adds flights and rejects conflicting callsigns or
already-used registrations; it is not silent upsert. Replace replaces FlightPlan
rows while retaining Aircraft objects and other references. Linked aircraft
rotations/chained schedules are not a typed compiler capability.

Optional evaluation_targets.takeoff_time/touchdown_time are explicit comparison
baselines retained with the applied plan. They are not operational clearances or
commands forcing an aircraft to meet a time. Newly estimated flight times cannot
substitute for user-specified scheduled targets.

## Run and compare

Single model: `start_run` with required preprocessing, poll `get_run_status`,
then `read_results` and `evaluate_run`. No edits during the run. Model or schedule
changes invalidate earlier output as current evidence.

Demand sweep: read `get_experiment_contract`; use `clone_project` for an
independent baseline or `create_experiment(project_id, label, scenarios)` for
explicit scenario schedules. The batch clones a common source, validates all
schedules before applying any, and retains the source-model identity. Use
`start_experiment(experiment_id, estimate_times=True, calculate_profiles=True)`,
poll `get_experiment_status`, then `compare_experiment`. Execution is serial.
Inspect failed scenarios rather than excluding them from the comparison. Confirm
these tools are actually advertised by the connected server; internal module
classes alone do not create a client-visible API.

Keep runway configuration, performance, fleet mix, weather, demand distribution,
duration, warm-up and thresholds explicit. Report different windows/cohorts;
hourly rates do not make them automatically equivalent. Several demand levels
still do not establish accepted capacity.

## Evaluate exactly what evidence supports

Read `get_evaluation_contract`. `evaluate_run` supports window_start/window_end,
bin_minutes, optional airport_id and bounded flight details. Current model/run
identity and recorded trajectory hashes establish freshness, with explicitly
labeled legacy mtime fallback. Missing/stale evidence is not an empty valid run.

- Departure completion requires LiftOffTime; airport-to-airport additionally
  requires TouchDownTime. Arrival completion requires TouchDownTime. Enroute
  completion means a nonempty profile and valid begin/end, not destination arrival.
- Throughput counts actual lift-off/touchdown events on actual runways inside
  the half-open interval `[start,end)`. Planned traffic count is not throughput.
- Delay is actual event minus explicit target. Missing target/event means
  unknown. Negative values mean early; do not clamp to zero. Retain sample
  counts with mean, p95 and maximum.
- Show completion denominators, missing events, excluded/out-of-window data,
  warnings and procedure conformance beside headline metrics.

Separate technical run completion, requested event completion and operational
conformity. Evaluated does not mean passed. Preserve speed/descent and other
findings even when the process technically succeeded.

Capacity limit, separation/collision compliance and controller workload remain
unknown/not established without required dedicated reports, calibrated models,
acceptance criteria and repetitions. Never report absent evidence as workload 0,
zero conflicts, unlimited capacity or a pass. A demand sweep remains descriptive
unless those further conditions are actually satisfied.
