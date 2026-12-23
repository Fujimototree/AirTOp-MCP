# Native objects and versioned interfaces

Prefer a typed builder when it expresses the requested semantics. Otherwise use
`list_object_types(version, search, ...)`, `get_object_schema` and
`read_model_objects`. Page results and select exact identities instead of loading
an installation's complete tables into the conversation.

Only returned persisted columns are writable here. A property in a `.fcl` editor
may be computed, transient or an action; the schema distinguishes those cases.
Do not create a CSV column simply because the GUI shows a property.

`plan_model_changes(project_id, changes)` previews upserts. A change contains
`object_type`, `key_field`, `object_id`, atomic `fields`, and optional `raw_fields`
or `copy_from`. `raw_fields` carries explicitly serialized compound cells, not
free-form executable rules. Inspect errors, selected reference checks and file
changes before `apply_model_plan`. Create a new plan when input changed rather
than forcing a stale plan through.

Native planning checks installed columns, identities and selected references.
It does not validate every condition tree, unit, separation rule, aircraft
performance, controller task or ground dependency. Discovery/read/write support
is different from a mature typed builder and actual runtime acceptance. Report
the achieved level; no full teaching-course completion claim follows from catalog
coverage.

## Reusable REA findings

The 2026-11-19 research used REA 6.4.0 CLI for B5/B54 JAR inventory and separately
labeled CFR for selected non-licensing model/UI classes. Both inspected builds
have ToLegList target ID plus 17 parameters. A B5 vendor sample has unconditional
None branches as consecutive 18-token comma records. WaypointList has waypoint
plus altitude range, speed range and nominal altitude.

Use the implemented connection adapter, not manual comma counting. These findings
do not prove every mode's behavior, B54 execution or another release's
compatibility. Unknown condition syntax and special identifier encoding must not
be guessed. Named condition references require actual condition objects.

## Version and deployment discipline

Retain exact-version guards. Even B5/B54 differ in Airport identity, Routing
columns and adapter-setting storage. Use each installation's real schema and
runtime configuration. New releases need their own validation before enabling
typed writes and execution.

Keep reusable model data, evidence and instructions portable. Resolve paths on
the destination; copying an old absolute path or virtual environment does not
verify deployment. The bridge package should not distribute AirTOp binaries,
source installation files or licensing data. Follow package DEPLOYMENT.md and
diagnose the destination runtime before actual runs.
