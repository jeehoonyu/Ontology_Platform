# Project Tenancy And Ontology Packages

Production resources are scoped by both a global role and project membership. A global permission alone does not grant access to a project.

## Identity Claims

OIDC sessions recognize:

- `organization_id` or `org_id`: the organization boundary;
- `project_ids` or `projects`: a string array of directly assigned projects; and
- the configured roles claim: global capabilities such as `view`, `edit`, `publish`, and `restore`.

Persisted project memberships can grant `viewer`, `editor`, `operator`, `publisher`, `approver`, or `administrator` capabilities within a project. Effective permission is the intersection of global capability and project capability. Local development is explicitly represented as the wildcard project principal; this bypass is unavailable in the production profile.

Service-account tokens can use scopes such as `project:operations:execute`. The middle segment grants project visibility and the final segment grants the corresponding global capability for that token.

Administrative APIs are under `/tenancy/*`. `POST /tenancy/bootstrap` idempotently creates a first organization, project, and administrator membership.

## Analytics, Client Generation And Agent Tools

Contour, Quiver and Fusion analyses have no project column of their own, so each one belongs to the project of the dataset or object type it reads. Creating, listing, running and evaluating one needs view access to that project, and an analysis over another project's data answers 404, the same as one that does not exist. A Fusion formula that names another project's object type evaluates like a type with no objects. `POST /osdk/generate-client` includes only the object types, link types, actions and type-bound functions the caller can see, and the MCP tools under `/mcp/tools` apply the same view and edit scope. Analysis events in the audit log record the caller, not `system`.

Tests: `python oms/test_analytics_project_scope.py`.

The Quiver time-series library follows the same rule. `POST /quiver/timeseries/from-objects` and `POST /quiver/object-sets/aggregate-to-chart` answer 404 for an object type in a project the caller can't view, read rows only from the type's own project, and refuse (403, naming the fields) a request whose time, value, group-by, metric or filter field is masked for a caller without `view_sensitive`. Tests: `python oms/test_quiver_library_project_scope.py`.

Fusion sheets (`/fusion/...`) are not owned by a project yet, but the ontology data they read and write is. An object-set reference, a `LOOKUP()` formula and the `/fusion/lookup*` endpoints read only object types and datasets in projects the caller can view; anything else answers like something that does not exist (404, or `#N/A` inside a formula). Write-back needs view access to the target type's project (else 404) and edit access (else 403), even to stage a preview, and only matches objects that live in that type's own project. Reference and write-back events in the audit log record the caller.

Tests: `python oms/test_fusion_project_scope.py`.

Saved Quiver and Fusion analyses respect sensitive-property masking. For a caller without `view_sensitive`, `POST /analytics/quiver/{id}/compute` refuses (403, naming the fields) an analysis whose time or value field is masked, and in `POST /analytics/fusion/{id}/evaluate` a `SUM`, `AVG`, `MIN` or `MAX` over a masked property evaluates to nothing, while `COUNT` and unmasked aggregates evaluate as before. Tests: `python oms/test_analytics_property_masking.py`.

The AIP OSDK generator (`POST /osdk/generate`) describes only object types in projects the caller can view; a requested type outside them is reported as not found. Its class and field names are valid TypeScript and Python even when a display name or property name has spaces, punctuation, a leading digit or a Python keyword. An agent's function tool must name a function that exists and, when the function is bound to an object type, that type must be in the agent's project; the check runs when tools are configured and again on every invocation.

Tests: `python oms/test_aip_osdk_function_scope.py`.

Automate conditions respect sensitive-property masking. Whether a condition fires on a sensitive value would tell its author or runner that value, so a caller without `view_sensitive` gets 403 when adding a condition, or a dependency's extra condition, that filters on a masked property or compares one in `threshold_crossed` (a count threshold is fine), and when running an automation that holds such a condition itself or in a dependent it would fire. A refused run records nothing. Tests: `python oms/test_automate_masking.py`.

Automate and Autopilot read only the caller's projects. An automation's object conditions (`object_count`, `run_on_all`, `object_added`, `object_modified`) read objects in the caller's visible projects, and a condition that names a type reads only that type's own project; a condition over another project's type reads as a type with no objects, and adding one answers 404 like a missing type. An Autopilot board can be built only over a visible type; another project's board is left out of the list and answers 404 on read, state rules and kanban, and the kanban places only objects stored in the tracked type's own project. Retrying a failed batch of a run that triggered no objects now runs that batch again, as the run itself did. Tests: `python oms/test_automate_autopilot_project_scope.py`.

Automations belong to a project. `AtmAutomation` carries `project_id`, and its conditions, effects, execution settings, retry config, runs, activity and dependencies reach that project through the automation. Creating one needs `edit` on its project (the default is `default`); the list holds only automations in the caller's viewable projects; reading one, its conditions, effects, dependencies, runs, activity and history needs `view`; changing it (conditions, effects, settings, retries, pause, resume, mute, unmute, dependencies) needs `edit`; running it or retrying its failed batches needs `execute`. A dependency needs `edit` on both automations, because it makes the dependent run whenever the source fires. A run fires only the dependents its runner may `execute`, and lists the rest in `skipped_dependent_ids`. A fallback effect may hang only off an effect of the same automation. An automation made before projects has none (migration 0052) and is reachable only by a principal who holds every project until it is assigned with `POST /automations/{id}/project`, which needs `edit` on the automation and on the target project and is audited. Tests: `python oms/test_automation_project_scope.py`, `python oms/test_automation_project_migration.py`.

The developer toolchain belongs to projects. `CodeRepository`, `CodeWorkspace`, `CodeWorkbook` and the dev-toolchain `ComputeModuleDef` each carry `project_id`; branches, files, commits, branch protection and pull requests reach it through their repository, workbook runs through their workbook, and functions through their module. Creating any of the four needs `edit` on its project (the default is `default`), and a workspace that opens a repository also needs `view` on that repository; lists hold only rows in the caller's viewable projects; reading needs `view`; writing (branches, files, commits, checks, pull requests, approvals, merges, workspace status, function registration) needs `edit`; running a code workbook and starting or stopping a compute module need `execute`; changing branch protection needs `administer`, because loosening it lets any editor merge unreviewed code. Branch protection is also closed against three bypasses: a protected branch takes no direct file write or commit (409), so it changes only by merge; an approval is recorded for the caller only, never in a `reviewer` name the caller is not (403) and never by the pull request's own author (409), whose name is likewise the caller and not a request field, as a commit's author is; and a merge that names a pull request must be merging that pull request's own source branch into its own target while it is still open (409), so an approved pull request cannot carry another branch in. A row made before projects has none (migration 0053) and is reachable only by a principal who holds every project until it is assigned with `POST /code-repositories/{id}/project`, `/code-workspaces/{id}/project`, `/code-workbooks/{id}/project` or `/devtools/compute-modules/{id}/project`, each needing `edit` on the row and on the target project and each audited. Tests: `python oms/test_dev_toolchain_project_scope.py`, `python oms/test_dev_toolchain_project_migration.py`.

Fusion sheets respect sensitive-property masking. A sheet belongs to no project and its cells are stored, so `POST /fusion/sheets/{id}/references` writes a property masked for the caller as `***` and refuses (403, naming the fields) a filter on one, and the write-back preview (`POST /fusion/sheets/{id}/write-back`) reports a masked property's current value as `***`. Tests: `python oms/test_fusion_sheet_masking.py`.

Vertex graphs also respect sensitive-property masking. A graph's stored nodes keep the real values, and every response that returns the graph shows a caller without `view_sensitive` each sensitive property as `***`. A filter on a masked property is refused with 403, a masked time field gives the node no time on the timeline (so it is never faded by a time window), and a scenario's baseline and diff show `***` for a masked value while keeping the values the scenario itself set. Tests: `python oms/test_vertex_masking.py`.

Vertex graphs keep to the caller's projects. A graph has no project column of its own: it is made of objects and links, so a caller sees a graph only when every object and link it holds lives in one of their projects. Seeding a graph with another project's object answers 404 like a missing one, exploring walks only links in the caller's projects into objects in the caller's projects, and a link type from another project answers 404. A template that names another project's object type or link type is left out of the list and answers 404 when run, and making one answers 404. Graph audit entries name the caller. Tests: `python oms/test_vertex_project_scope.py`.

The MCP object tools read a type's rows only from that type's own project. `query_foundry_objects` and `aggregate_foundry_objects` already answered 404 for a type the caller can't see; a row of a visible type that was recorded in another project no longer appears in their results or totals. Tests: `python oms/test_mcp_tools_row_scope.py`.

Object Views keep to the caller's projects. A configured view belongs to its object type's project, and so do its tabs, widgets, versions and sidebar. A view in another project is left out of the list and answers 404 on every route, exactly as a missing one; changing a view the caller can see needs edit on its project (403 otherwise). Rendering reads only an object stored in a visible project, and the links widget, link-based tab conditions and the standard view's linked types use only links and link types inside the caller's projects. Audit entries name the caller. Tests: `python oms/test_object_views_project_scope.py`.

Object Views also respect sensitive-property masking. A caller without `view_sensitive` sees a sensitive property as `***` in the standard view, in property-list widgets, inside markdown templates and in the panel's property values. A tab whose condition reads a masked property stays hidden for that caller, so the tab's presence says nothing about the hidden value, and the panel reads only an object of the type it was opened for. Tests: `python oms/test_object_views_masking.py`.

Notepad live blocks and the GIS routes keep to the caller's projects. A Notepad document's project decides who reads its text, and every live block in it still resolves as the reader: an object or object type outside the reader's projects reads as missing (an empty table, a count of 0), rows are taken only from the type's own project, sensitive values are masked, and a metric or chart that aggregates, groups or filters on a masked property returns `masked_fields` instead of a value. GIS routing, value styling and the time-window spatial query follow `/gis/spatial-query`: the object type's project must be visible (403 otherwise), only rows and links in that project are used, and a masked geometry, styled field, time field or filter refuses the read with 403. Notepad audit entries name the caller. Tests: `python oms/test_notepad_gis_project_scope.py`.

Notepad documents and templates belong to a project. Listing returns only those in the caller's projects; reading, rendering, exporting and validating need view on the row's project, and creating, rewriting blocks and instantiating a template into a document need edit on the document (and view on the template). A row is created in the project the request names, or in `default`. Documents and templates made before migration 0051 have no project and are reachable only by a principal who holds every project, until `POST /notepad/documents/{id}/project` or `POST /notepad/templates/{id}/project` assigns one, as with media sets and Fusion workbooks. Tests: `python oms/test_notepad_project_scope.py`, `python oms/test_notepad_project_migration.py`.

GIS displays follow their map layer. A display whose `layer_id` names a map layer definition belongs to that layer's project: `POST /gis/displays` needs `edit` there, and `GET /gis/displays` and `GET /gis/displays/{id}` leave out, or answer 404 for, displays on layers in projects the caller can't view. A display whose `layer_id` names no map layer belongs to no project and stays visible to everyone, as before; if a map layer with that id is created later, the display follows it from then on. Tests: `python oms/test_gis_display_project_scope.py`.

The maintenance summary keeps to the caller's projects and masks. `GET /domains/maintenance/summary` counts the maintenance object types and lists open work orders only in projects the caller can view, as the Command Center already did, and a work order's sensitive `title`, `priority`, `status` or `asset_id` reads `***` for a caller without `view_sensitive`. An order whose status is hidden stays listed, so its absence never shows that it is closed. Tests: `python oms/test_maintenance_summary_scope.py`.

Data lineage keeps to the caller's projects. The lineage graph, a resource's neighbours, upstream and downstream traversal, impact analysis and staleness use only datasets, pipelines, pipeline runs, objects and object types in the caller's projects, so no edge reaches into another project and a resource there answers 404 as a missing one. Column search finds only datasets the caller can see. A dataset in another project reads as having no schema, markings, builds or rollbacks; changing a dataset's schema, markings, builds or rollbacks answers 404 for a hidden dataset and needs edit on its project (403 otherwise), and a build cannot name another project's pipeline. Audit entries name the caller. Tests: `python oms/test_lineage_project_scope.py`.

Autopilot kanban boards respect sensitive-property masking. A caller without `view_sensitive` reads each card's sensitive properties as `***`, and a board whose state property or state rules read a masked property answers 403, because the column a card lands in would reveal the hidden value. Tests: `python oms/test_autopilot_masking.py`.

Workshop's live variables and widgets keep to the module's project and the caller's mask, and Carbon, which reuses them, does too. Object sets, aggregations, function values, single-object properties and table widgets read only rows in the module's project, so an object in another project reads as missing. A row whose own project was never set (left at `default`) counts as its type's project, the same fallback `semantic_scope.object_type_project` applies to types, so a legacy console still renders its rows. For a caller without `view_sensitive`, sensitive values come back as `***`; a sum, average, minimum or maximum over one resolves to nothing, and an object set, count or table filtered on one comes back empty with `masked_fields` naming it. Tests: `python oms/test_workshop_runtime_project_scope.py`.

Slate's live queries keep to the person running the app. A Slate app belongs to no project, so its `object_set` and `object_aggregation` queries are scoped by the caller: a query over a type in a project the caller can't view reads as a missing type (an empty set, or nothing for an aggregation), rows are read only from the type's own project, and for a caller without `view_sensitive` sensitive values come back as `***`, a sum, average, minimum or maximum over one resolves to nothing, and a set filtered on one comes back empty with `masked_fields` naming it. This covers `run-query`, `resolve`, `render`, `event` and Carbon workspaces that open a Slate app. Tests: `python oms/test_slate_query_project_scope.py`.

Sentinel case reads keep to the caller's projects and mask. `GET /cases/{id}/graph`, `/timeline` and `/provenance`, `POST /graph/neighbors` and `/graph/shortest-path`, the case agent routes (`/cases/{id}/agent/...`), `GET /cases` and `GET /domains/sentinel/summary` follow only links recorded in a project the caller can view whose two ends are in one too, so a walk never passes through or shows an object of another project. A case or object outside those projects is a 404. For a caller without `view_sensitive` each sensitive value reads `***`; a hidden title or name is never used as a timeline label, a summary line or a drafted report's title, which fall back to the object id. Tests: `python oms/test_sentinel_graph_scope.py`.

Outbox dispatchers claim only events in projects the caller may execute in. `POST /api/v1/outbox/workers/run-next` and `POST /api/v1/outbox/kafka/workers/run-next` skip other projects' events, so a worker limited to one project is no longer stuck behind an older event it may not send, and naming another project's event answers `{"claimed": false}` without leasing it. Tests: `python oms/test_outbox_worker_project_scope.py`.

The audit log keeps to the caller's projects. An audit row has no project column, so `GET /audit-logs`, `/audit-logs/search` and `/audit-logs/action-log` place each row by the project its payload names (`project_id`, or `project`): a project's rows are read by whoever may view that project, and rows naming no project, such as sign-ins, role grants and user changes, are read only by an administrator. An action's parameters and an approval's inputs travel in these rows, so before this an analyst in one project could read what was done in another. A limit counts only the rows the caller may read, and `/audit-logs` refuses a limit outside 1 to 1000. Parameter values inside a row the caller may read are not masked. Tests: `python oms/test_audit_log_scope.py`.

The schema change preview keeps to what the caller can see. `POST /ontology/changes/impact` lists only link types in projects the caller may view; a dependent link type in another project still counts toward `summary.link_types` and is reported as a number in `summary.link_types_in_other_projects`, so the preview never understates the impact, but its id and name stay hidden. `summary.reports_reviewed` counts investigation reports in the object type's own project only. Tests: `python oms/test_ontology_impact_project_scope.py`.

Investigations respect sensitive-property masking. `GET /investigations/{id}` and its graph show a caller without `view_sensitive` each sensitive property, and each sensitive value kept in a merge's lineage, as `***`. A graph node's label is the object's `name`, then its `title`, then its id, skipping a masked value, so the label never reveals one. Tests: `python oms/test_investigation_masking.py`.

## Governed Ontology Packages

An ontology package has an owning organization and project. Each version is immutable and contains:

- schema version and package ID;
- object types and property schemas;
- link types and cardinality;
- governed action types;
- exact package-version dependencies;
- validation evidence; and
- a canonical SHA-256 checksum.

The lifecycle is:

1. Create a package with `POST /ontology-packages`.
2. Capture existing object types or submit a structured manifest.
3. Validate the version.
4. Publish it with the expected checksum.
5. Install it into an authorized target project and namespace.
6. Upgrade by installing a newer published version into the same namespace.
7. Roll back the active installation when necessary.

Installations create namespaced resource IDs and persistent ownership records. An installer cannot overwrite a resource owned outside that package and namespace. Dependencies must already be active in the target project. Rollback restores the prior schema and installation; it refuses to remove a newly installed object type when live object instances depend on it.

Every create, publish, install, and rollback operation emits audit evidence. Package versions, installations, ownership records, tenancy records, durable builder command receipts, and collaboration events are included in project JSON snapshot export/import. Database backup remains the authoritative disaster-recovery mechanism.

## User Interface

Ontology Manager includes a Governed Packages panel. Administrators can initialize a workspace, create a package from the selected object type, capture a semantic version, publish it, and install it without editing JSON.
