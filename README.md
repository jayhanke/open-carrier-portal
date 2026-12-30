# open-carrier-portal

Open Carrier Portal is a **single self-hosted application per carrier**. Sign in
to your own instance to browse your network and connect directly to trusted
partner instances. No central account, hosted website, or pairing service is required.

| Page | What it does |
| --- | --- |
| **Home** (`/admin/home`) | Quick circuit search, shortcuts, and configuration to-dos. |
| **Our Circuits** (`/admin/circuits`) | Search a local database, view A/Z endpoints and ordered circuit layouts, and open the associated device or port. |
| **Inventory** (`/admin/inventory`) | Browse sites, racks, devices, and ports; follow related circuits and see current Observium readings where configured. Billing companies are source records, not accounts on the app. |
| **Shared With Us** (`/admin/shared`) | Browse approved circuits, monitored devices, and ports on each configured peer over its live API. |
| **Partner Connections** (`/admin/remote`) | Set up outbound peer connections and manage which resources a partner may receive. |
| **Setup** (`/admin/setup`) | Change this installation's company identity, configure source connections and mappings, and run readiness checks. |

### Main platform mode (opt in)

An instance can keep its own inventory in a dedicated SQLite database instead of
reading another inventory system. Create that database with
[`deploy/inventory.sqlite.sql`](deploy/inventory.sqlite.sql), then add it as an enabled
SQLite connection under **Connections** and select it as the instance's source.
The database must retain the `ocp_managed_inventory` marker; the app refuses to
write to an arbitrary customer database. In **Setup**, enable **Main platform mode**.
The new **Manage Inventory** page lets administrators create and edit companies,
sites, racks, devices, ports, services and endpoint circuits. Add records in that order so
references can be selected. The existing browse pages continue to show the records.
Disabling the mode hides the editing pages without deleting the inventory.
Monitoring remains optional and separate from this database.

Keep `/admin` and its assets on your private staff network. Partners use the
public HTTPS OAuth and resource API routes, not the staff interface or your databases.

The purpose of Open Carrier Portal [OCP] is to facilite the sharing of information between Internet Service Providers, Internet Exchanges, Data Centers and Transport Providers.

The implementation will primarily consist of a rest API as well as a reference implementation. The reference implementation will be targeted at smaller carriers and data centers.

Network Information Functionality

For instance, a data center could date one of their customer a particular CFA space for the purpose of issueing LOAs. The carrier, in their own portal, could issue a LOA/CFA and notify both the data center and the other party of the availablity of the allocated port. The data center could optionally issue paperwork for the ordering party to place a cross connect order. Following completion, that port status could be available for either party to query. So during turn up the installing party could verify the light levels at the far end receiver without contacting a NOC. Further, the data center operator could automatically get a notification that the polairty and loss reading are within the expected ranges.

A party can choose what information to share. For instance, an IXP could choose to share port status such as alarms, light levels or traffic stats. A party could also offer the functionality to open tickets for issues.

Social Network Functionality

In the portal, carriers would have the ability to establish a relationship with other entities and then restrict their communications to those entities. The relationships are bilateral only and require mutual consent. Parties outside the system could fall back to industry standard emails. The relationships would be between companies.

Tax/Compliance Functionality

The portal could also be used to exchange (and verify) compliance information such as 499 status in the US.

Maintenance/Outage Notifications

Maintenance notifications listing service affecting issues. Optionally, these notifications could be passed on to affected customers.

Escalation List Contacts

Carriers can provide an up-to-date escalation list for issue resolution.


Desired integrations

IXP Manager
FullCTL
Observium
LibreNMS
PeeringDB
NetBox
Docusign/AdobeSign etc.

## Current connector foundation

The first implementation is a self-hosted FastAPI connector for Observium. Each company
runs its own connector:

1. A partner company authenticates to the connector with an OAuth 2.0
   client-credentials client.
2. The connector verifies the client, requested scope, active bilateral relationship,
   and resource grant.
3. The connector uses its own private, read-only API token to query the local Observium
   installation.
4. Observium data is mapped to stable OCP models before it is returned. Partners never
   receive Observium credentials or unrestricted Observium responses.

The base objects are connector identity, partner organization, OAuth client, bilateral
relationship, resource grant, integration configuration, audit event, and a generic
monitoring adapter. The adapter boundary allows another monitoring system to implement
the same device, interface, alarm, capability, and metric contracts later.

Implemented partner routes:

- `POST /oauth/token`
- `GET /v1/capabilities`
- `GET /v1/devices` and `GET /v1/devices/{device_id}`
- `GET /v1/interfaces` and `GET /v1/interfaces/{interface_id}`
- `GET /v1/alarms`
- `GET /v1/metrics`
- `GET /v1/circuits` (paged catalog of explicitly shared circuits within the caller's grant)
- `GET /v1/circuits/{circuit_id}`
- `GET /v1/circuits/{circuit_id}/path`
- `GET /health/live` and `GET /health/ready`

Resource IDs are opaque, list results are filtered by the partner's grant, pagination
cursors are signed and partner-bound, and access decisions are audited in the local
SQLite metadata database. Operational network data remains in Observium and NetTool.
Circuit path access additionally requires an active `circuits:read` grant and an
explicit active share for that partner; a circuit share alone never exposes other
circuit records or independent path-component routes.

### Read-only circuit-sharing v1

#### Our Circuits (self-hosted)

Sign in to your OCP instance with a local administrator account and select
**Our Circuits** (`/admin/circuits`). Add a read-only network database under
**Connections** and configure its circuit fields under **Mapping**. The page reads
directly from the selected enabled database: search and sort the circuit list, then
open a circuit for A/Z endpoints, ordered layout, and Observium readings where
configured and mapped. Incomplete source details are labeled rather than inferred.
No hosted account, pairing, or approval to export the database is required.

The page uses the existing local administrator session. Keep `/admin` and its assets
on the private staff network; do not expose them at a public partner API ingress.
This page only reads local sources. Use **Shared With Us** to browse the data
that a partner instance exposes under your peer credential.

The connector keeps identity, partners, relationships, OAuth clients, grants, circuit
shares, opaque resource-ID mappings, source configuration and audit records locally.
Local administration also needs its own accounts, sessions and settings. It does not
copy operational companies, sites, devices, ports, circuits or telemetry into that
database. Source records and monitoring results are read on demand; enrichment caches
exist only within a single request.

`GET /v1/circuits/{circuit_id}` returns the opaque circuit ID, name, description,
service name/type, bandwidth, legacy active state, A/Z rack/location context and the
visible ordered path. Bandwidth preserves `Service.ServiceBW` as text; no units are assumed.
The mapper exposes the full supported OCP target catalog, not just three broad groups.
The source `CompanyLocation` represents an OCP **Rack**; `Location` represents its
physical address, and `RackUnit` represents optional device positions such as U20/U21.
The relationship is port → device → rack → location. Multiple racks can share one
physical address. Rack names use `CompanyLocation.RackName` in the example mapping.
If rack positions are mapped, devices expose all matching positions, not an arbitrary
first matching row. Existing API response names (`site`, `rack_units`, `a_location`,
`z_location`) and opaque ID namespaces are retained for compatibility.

Path ports include device, company, rack, physical address and rack-position details, plus
current monitoring linked by source `Device.ObserviumID` and `Port.ObserviumID`.
Sharing a circuit includes monitoring for its visible components; separate grants
for arbitrary Observium resources are not required for this parent-authorized read.
Independent device/interface routes still require their own scopes and grants.
Existing visibility restrictions remain: `summary` returns no path; `endpoints`
returns endpoint ports; path modes return ordered components and their endpoint ports.
Legacy `metrics` shares return summary only; this does not enable historical telemetry.
Revoked, unshared and unauthorized circuit IDs are not disclosed.

Monitoring states distinguish `available`, `not_linked` and `not_configured`.
Configured-upstream errors are explicit failed responses and audited, not empty
successes. Port status includes interface name/description, speed, administrative
and operational status and last poll time. Optical fields are nullable, with
`optical_state=not_reported` when the adapter supplies neither value. The current
Observium adapter reads `sensor_rx_power` and `sensor_tx_power` (dBm) when supplied on
the verified port record, including a genuine zero reading. Missing values stay
unreported; invalid/non-finite readings are omitted with `response.optical_invalid`
warnings without discarding other valid port status. Separate sensor records and
sensor-description matching are not used. Detail reads accept the API's single
`port`/`device` response as well as its plural record collections; ambiguous detail
collections are rejected. A detail 404 reports `request.resource_missing` with
record-ID/API-route guidance, rather than implying every API endpoint is unavailable.
Port detail requests use `/api/v0/ports/{id}` without a trailing slash, matching SFNCustomer.
Skipped reads now produce Observium diagnostics: `circuit.port_unlinked` and
`circuit.device_unlinked` explain empty/zero/unmapped IDs, while
`circuit.monitoring_not_configured` and `live.monitoring_not_configured` explain missing
effective configuration. Circuit notices are deduplicated by reason for each reader;
source IDs, source records and credentials are not included. Listing circuits or browsing
inventory does not emit a live-monitoring configuration warning.

Public circuit responses whitelist fields; they never return source management IPs,
port IP addresses, MACs, asset IDs, service-order references, credentials or raw source
records. Private mapping fields may be inspected by authenticated local administrators,
but v1 has no policy switch to publish them. No new child-resource enumeration routes
are introduced by circuit sharing.

Mapping targets come from a separate OCP field catalog, not a copy of the source
schema. The mapping board shows connected database tables on the left and thirteen
OCP target tables on the right: **Circuits, Devices, Ports/interfaces, Locations,
Companies, Racks, Rack positions, Services, Circuit paths, Circuit path steps, Patches,
Pseudowires and Dark fiber circuits**. Search the right-hand catalog by table or field.
Each OCP table has a **?** button with its purpose, relationship meanings and example
source-column assignments. Open it by mouse or keyboard; close with **Close**, Escape
or a click outside. Opening help does not select a source section or change a draft.
Examples illustrate the supplied schema, not mandatory customer table names.
For example, `RackUnit` maps to **Rack positions**: `RackUnitID` to `source_id`,
`RackUnitName` to `name`, `DeviceID` to `device_id`, and `CompanyLocationID` to `rack_id`.
The last field points to the parent rack, not a company or physical address.
Locations contain only address, floor, suite and coordinate fields; rack identity
and company/location links belong to Racks. New connections start with empty mapping
slots, not example source assignments. Each database-mapped OCP row has a customer
drop box on the left and its fixed logical OCP field name on the right, for example
**[Drop customer field here] → devices.name**. After assigning a source, the left box
shows that source's table and column; the OCP target never changes. Drag a source
column into that box, or select a column and choose **Assign** beside the target.
Dropping into an unconfigured section selects that column's table as its primary
source; an additional table still needs a confirmed join. Select an OCP section
heading to choose which section to preview or configure.
Device/port hardware and monitoring fields appear on their respective cards, clearly
marked **API supplied** and without database drop boxes. Alarms and Metrics are not
shown in this inventory mapper; their separate APIs and authorization are unchanged.
These fields do not add permissions, adapter capabilities or historical telemetry to
circuit shares. Database mappings supply circuit inventory/path enrichment; independent
device/interface endpoints remain monitoring-backed.
Essential relationships are visible beside the display fields, not hidden under
advanced settings: port-to-device, device-to-rack, rack-to-location, circuit-to-path
and endpoint ports. Device and port Observium IDs are visible database
mapping targets; current status and hardware remain API supplied. Additional
compatibility/private fields and source joins are advanced. Joins must be confirmed,
never inferred from similar column names.

Only map the sections needed for the chosen sharing detail. A summary needs circuit
ID/name. Endpoint sharing needs the complete circuit-to-path-to-port-to-device-to-rack-
to-location graph. The six core mapping sections are circuits, circuit paths, ports,
devices, racks and locations. These are logical targets: a customer can map several
sections to the same source table rather than duplicate their database. Ordered-path sharing also
needs ordered route steps, plus patch/pseudowire mappings when those step types occur.
For the strict direct API and endpoint-only grants, primary endpoint references cannot be
NULL; an empty ordered path or missing device, rack or location record fails explicitly.
Explicitly approved full live layouts instead retain valid data with unavailable endpoints,
labeled gaps and visible warnings as described below.
Optional secondary patch port references may be NULL or zero (including `"0"`); these
mean no secondary port, not a reference to port 0. In strict reads, nonzero secondary
references must resolve to existing ports. Full live layouts retain valid primary
patch ports and report a missing secondary reference without inventing a connection.
Device and port Observium links treat NULL, zero (including `"0"`) and blank values as
unlinked, never as an Observium record to query. In full live layouts, a positive port
link without a linked inventory device keeps the layout visible with **Unavailable**
port readings and a `circuit.device_link_missing` diagnostic; no status is trusted without
device linkage. Strict direct/endpoint-only reads retain their existing missing-device-link
error. A returned interface/device identity mismatch still fails the read.
Companies, rack positions and service enrichment remain optional. If a service is
mapped, map its type and bandwidth as well as its ID. Unconfigured optional enrichment referenced
by a circuit is listed in `omitted_enrichment`. Full live layouts report unavailable optional
enrichment in `issues`; core query failures still reject the read. Strict direct reads keep
their existing incomplete-mapping and broken-reference errors. Optional source values can be NULL.

Circuits no longer offer separate A/Z location or Active mapping rows. Path-bearing
responses derive A/Z context from `circuit_layouts.port_a_id` / `port_z_id`, following
each port's device and rack; they do not guess endpoints from ordered-step position.
The API retains nullable `active`, `a_location` and `z_location` fields. Previously
configured Active mappings still supply that value; new mappings return `active=null`.
Summary-only mappings need no path graph and can leave location fields NULL; existing
summary location assignments remain readable for compatibility.

Monitoring is optional. When configured, both `devices.observium_id` and
`ports.observium_id` mapping keys are required for path-bearing views. NULL values
in those mapped columns mean genuinely unmonitored inventory and are allowed.
A monitored port must have a monitored parent device, and the monitoring API's
port/device relationship must agree with the mapped inventory. Monitoring IDs remain
internal; partners receive opaque public IDs.

The page and `ocp test-source` check the six core relationship sections plus enabled
sections, reporting missing fields. Each API response also enforces the mappings
needed by its share's visibility. `mapping_state` describes that mapping check, not
whether every optional enrichment section has been enabled.
Existing mappings are preserved. Older profiles missing these relationships must
be completed before sharing endpoint or ordered-path details; summary-only shares
can still use just the circuit ID/name mapping.
Legacy mapping resource names `company_locations` and `rack_units` load as `racks`
and `rack_positions`; device/position `company_location_id` loads as `rack_id`.
Loading a profile does not rewrite its stored JSON. An explicit save uses the current
names, preserves joins and retained legacy circuit fields, and rejects conflicting
legacy/current definitions rather than choosing one silently.
Use **Load example mappings as draft** under **Source configuration (advanced)** only
if you intentionally want the supplied example assignments. Review every table/column
assignment, then validate and save. The focused example template excludes
private fields, billing/order references and unused source metadata; the advanced
catalog remains available for existing mappings. Saved mappings and public ID
namespaces are preserved, not automatically replaced.

Service orders, billing workflows, tickets, LOAs, historical metrics and partner-submitted
changes remain outside this read-only v1. Hosted-portal pairing provides registration,
heartbeats, company-policy synchronization and an outbound live reader. The portal
can now request approved partner circuit lists and endpoint/status data without
accessing this connector's inbound API.

### Outbound hosted-portal connection

The separate hosted OpenPortal application supports organization-admin pairing
and outbound connection status. No inbound connector port is required for this
connection. It carries **registration, heartbeats, company-policy metadata and
authorized live circuit requests/results**, not remote management commands.
Legacy explicit portal circuit shares
are not synchronized as direct OAuth grants.
Partner API authorization remains unchanged.

#### Owner-approved company policies

Update and restart the portal and connector together. The recipient's company admin
opens portal **Sharing**, searches companies already on the portal, and selects
**Request circuit access** beside the data owner. Active operator-provisioned
companies count as verified for now; no new signup/verification step is added.
On the data owner's paired connector **Partners** page, select the requesting
company by name and choose a database. No ID copying is needed.
The connector verifies the recipient's portal company name and ID. Search the
mapped directory by company name or database ID, select the matching row, choose
endpoints or full circuit layout, and explicitly approve. The database ID is selected
from the directory, never guessed or matched by name. No bilateral relationship
approval or portal-side sharing proposal is needed, and the recipient needs no connector.
The Portal Company ID is a public identifier, not an access credential.
It remains available under the profile and a collapsed **Advanced: link manually
by Portal Company ID** connector form for manual links. Pending access requests
are authenticated to the targeted provider, grant nothing, and remain pending
until an exact accepted receipt activates sharing. Providers can decline requests
on portal Sharing. Reload Partners to refresh requests; failures are visible and
logged without hiding the local company directory or pretending the list is empty.
Company names are display-only, never an identity match.

The connector verifies the company through `companies.source_id`/`companies.name`
and requires mapped `circuits.source_id`/`circuits.billing_company_id`. Its local
organization ID is not assumed to equal the portal organization ID: the private
pairing file binds the policy's owner tenant and specific connector.
Approval is bound to the exact proposal revision, paired credential, source profile,
company ID and database/mapping fingerprint. The portal shows Active only after
receiving that receipt through a heartbeat.

The fixed policy covers all current/future circuits billed to that company,
endpoints and linked monitoring status only. The reusable `require_company_circuit`
guard queries the approved database on every call and filters by both circuit ID
and live billing-company ID. Ownership transfer/deletion removes access, and an
incoming partner cannot choose an owner-view bypass. It grants no standalone
device/port API access, writes or extra direct OAuth scopes. Missing monitoring
must remain Unavailable/Not linked, never healthy.

Changing the mapped database identity or mapping invalidates approval immediately,
even before a restart. **Stop sharing immediately** also invalidates it locally.
The next heartbeat reports Needs approval and advances the portal revision.
Relinking or connector replacement cannot reuse an old
acknowledgement. A changed pairing credential also cannot reuse local approval.
Authorization requires an enabled connector/source and a policy snapshot received
within 90 seconds; offline or stale policy metadata is denied.
New direct shares are owner-authorized and do not depend on bilateral relationships;
existing relationship-backed policies retain their relationship guard until explicitly
relinked. Relinking increments the revision and requires fresh local approval.
Lookup/form revision checks reject stale forms. Link creation, local approval, and
heartbeat acknowledgement are serialized with normal heartbeats. An acknowledgement
failure reports that activation is unconfirmed, rather than claiming success; later
heartbeats retry the saved receipt. Run only one agent per pairing file.

In the portal, **Browse Data** separates **My data** from **Shared company data**.
Recipients select the authorized sharing company to browse its company-billed circuits.
The **Sharing** page shows incoming/outgoing status and owner-admin stop controls.

V1 has one direct company/source-profile link per owner/recipient pair and a
bounded snapshot of at most 100 policy records per owner, including revoked records.
The portal rejects additional policies rather than silently dropping metadata.
Company/circuit/monitoring records are not persisted by this workflow; only policy,
local company/profile IDs, source fingerprints, approval decisions and audits are.
Existing direct OAuth sharing remains independent and unchanged.

The outbound live-data channel supports circuit lists, endpoint/status reads and explicitly
approved full-layout reads
in the portal's **Browse Data** interface. Partner access remains billing-company
filtered; own-company access is explicitly enabled on the connector. Dashboard
redesign remains later work.

#### Own-company inventory approval

On this connector, open **Carrier Portal → My company inventory**, choose a saved,
enabled database, explicitly consent to exposing its **full circuit inventory**
to your own portal company's administrators and members, then choose
**Enable own-company browsing**. Pairing alone exposes no inventory.
The mapping is validated before approval. In the portal, open
**Browse Data → My company data** to choose an enabled database, page through
circuits, and open A/Z endpoint/status details. This includes circuits billed to
other companies; it is not the partner billing filter.

To enable contextual browsing, also select the separate **hierarchy explorer** checkbox.
Existing circuit-only approvals do not gain broader access automatically. This grants your
own company's portal members read-only **Sites → racks → devices → ports → related circuits**
and company racks/devices/billed circuits, using the existing mappings. Circuit endpoint
links lead back into this hierarchy. Related circuits follow endpoint ports and configured
Port entries in circuit paths. Missing required mappings report errors, not invented data.
Private management addresses, credentials and raw source rows are not exposed.
No operational records are stored in the portal. Existing partner permissions remain
endpoint-only unless a new full-layout policy revision is explicitly approved.
Use the portal's teal/gold **Home** dashboard for navigation and bounded quick search;
one eligible approved database opens directly, while multiple databases require selection.
Explorer lists include safe mapped circuit company/service/status, site address and rack
context; company pages organize racks, devices and billed circuits. Circuit endpoint
cards keep physical context separate from expandable monitoring readings. Unknown inventory
state is not presented as active, and inventory state is not a health check.
Administration is grouped under **Setup**.

Full circuit layouts require separate, explicit connector-local consent. Under
**Carrier Portal → My company inventory**, enable **full circuit layouts** for your
own company. Existing circuit-only and hierarchy grants do not expand automatically.
For partner clients, select their requesting company under connector **Partners**,
select **Full circuit layout and monitoring**, choose their mapped database company
and approve with the separate full-layout checkbox. Relinking requires a fresh revision.
The company-billing filter and final live authorization
still apply; this exposes infrastructure within the circuit, not independent browsing.
The portal's combined Circuits view can search approved circuit names/source IDs/descriptions
and sort by name before pagination. Company-billing scope, local approvals, final
authorization and opaque-ID namespaces remain unchanged. Circuit-only owner
approval supports these list controls without granting hierarchy exploration.
Both apps must support the live list `query` and `order` fields before using them.
Circuit list summaries include the mapped description, without fetching endpoints
or monitoring per row. Descriptions longer than 1,000 characters are explicitly
shortened with `...` and a safe `circuit.description_shortened` diagnostic; full
circuit details retain their existing description limit. Unmapped or null
descriptions remain absent. Update the portal before restarting a connector that
emits the new summary field.
List summaries also include the mapped billing company name. Partner lists reuse
the authorized company lookup; owner lists resolve only the returned page's
distinct billing company references in one bounded batch, without per-circuit
endpoint or monitoring reads. Only the name is exposed, not the source company ID
or independent company inventory. Missing mappings/references or failed optional
lookups are reported in page issues and Logs. Names longer than 128
characters are shortened with `...` and an explicit issue. Update the portal first.
The ordered layout projects mapped ports, patches, pseudowires, dark-fiber segments and secondary patch ports
(up to 200 nodes), with device/rack/site context and live Observium port status.
Completely empty source rows (no component type or reference) remain visible as
blank slots, without missing-data warnings. They retain their source positions,
including when a real component shares that position; neither row is discarded.
Two nonblank components at the same position remain an ambiguous-layout error.
This does not change source rows or broaden sharing permissions. The portal must
support the `blank` layout kind before deploying this connector behavior.
Live portal layouts retain unknown component types as labeled steps using their declared
`item_type` (`TableName` in NetTool), in the original order. Unmapped component sections or
missing component records also retain their label with **Details unavailable**. The layout
is explicitly marked incomplete; no connections or healthy monitoring are invented. The
connector logs `path.item_unresolved` with its position and a safe reason code. Only approved
canonical mappings are queried: a source type label never becomes an arbitrary table query.
This behavior applies to full-layout owner and partner views, not endpoint-only shares.
Missing port/device records inside a full layout now become explicit unresolved steps rather
than aborting the circuit. A missing secondary patch port retains the patch's valid primary
ports and adds a warning identifying its layout position and A/Z side. Missing endpoint
port/device records retain the circuit summary, the other endpoint and resolvable layout steps;
the affected endpoint has **Details unavailable**, no invented identity and no monitoring readings.
Missing or empty layouts show an explicit unavailable layout step, not an apparently complete path.
Optional company/service/rack/location enrichment and invalid coordinates or inventory active
status no longer discard otherwise valid full-layout data. Safe, bounded `issues` accompany the
result and are logged as `circuit.data_unavailable`. The hierarchy explorer similarly keeps
selected inventory and child lists when ancestor records are missing, reports missing optional
service/company enrichment, and shows invalid inventory status as **Unknown**. Oversized inventory
display fields are shortened with a warning; source identifiers are never guessed or truncated.
Full layouts also shorten oversized display labels/descriptions with a warning. Malformed
optional monitoring readings become **Unavailable** for the affected port/device only, after
identity checks; other valid readings and the inventory layout remain visible.
Invalid ordering, ambiguous identities, core source-query failures and authorization failures
remain errors. Actual monitoring identity mismatches remain errors, not unavailable readings.
The direct shared-circuit API and existing endpoint-only shares stay strict.
Update both connector and portal before using partial endpoint results and the new warning fields.
`NewDarkFiberCircuit` steps use the optional **Dark fiber circuits** mapping:
`NewDarkFiberCircuitID` to `source_id` and `Description` to `name`. Like SFNCustomer,
the step shows the segment description; linked port status remains on surrounding Port
steps. No dark-fiber billing/order fields or independent browsing are exposed. Existing
saved mappings are not automatically expanded: add and validate this mapping when these
steps need enriched descriptions, then re-enable own-company browsing (or reapprove the
partner policy) because the source mapping fingerprint has changed. Default labels need
no new mapping or approval. Update both applications together.
`ports.observium_id` selects the exact Observium interface; `devices.observium_id`
verifies that it belongs to the mapped device. Keep the existing Observium connection
enabled and configured on the connector. No credentials or raw monitoring rows reach
the portal. Status is fetched once per unique port/device per read and shows operational
status, administrative status, speed and last-polled time. Full-layout monitoring outages
are explicit **Unavailable** readings, not a healthy fallback; missing links are **Not linked**.
Interface/device mismatches still fail the read. Reload or **Refresh layout and status**
fetches again; no background portal polling or operational persistence is added.

Approval is bound to the exact pairing credential, source profile and database/mapping
fingerprint. Re-pairing, changing the database/mapping, or disabling the profile requires
fresh consent. **Stop own-company browsing** immediately denies further reads; stopped
reads cannot finish enrichment with a successful response. Re-approval rotates the grant
and owner resource-ID namespace, so old links cannot be silently rebound. A pairing
supports up to 100 explicitly enabled databases.

Owner and partner requests have separate strict contracts and namespaces. The portal
derives an owner's tenant/connector from authenticated company membership; an incoming
partner cannot select an owner bypass. A live, owner-only source catalog advertises only
approved profile IDs, grant IDs and labels; it never includes database credentials or
connection details. Catalogs and operational responses are not persisted by the portal.

#### Live reader operation

`ocp serve` starts a live-reader task alongside its existing heartbeat. The standalone
`ocp run-portal-agent` also serves requests, while `--once` still sends only a heartbeat.
Do not run two agents for one pairing file. No public inbound listener is required.
Update both apps; no new environment variables are needed. The reader uses the
existing private pairing credential and portal CA configuration, never the source
database/Observium credentials as portal credentials.

V1 requires **one portal worker/replica** because pending requests/results live only
in the portal process's memory. A shared PostgreSQL database does not share this
broker. Run one Uvicorn worker (no `WEB_CONCURRENCY>1`) and keep machine clocks
synchronized. Portal restart/disconnection makes in-flight requests fail; no old
record cache is substituted.

Recipients use **Browse Data → Shared company data**, or **Sharing → Browse circuits**.
The existing recipient JSON APIs remain available independently of the retired
Permissions page.
Partner reads support only `circuits.list` and `circuits.read`, scoped to the exact
owner, recipient, connector, approved policy revision and source fingerprint.
Listings use parameterized billing-company filters, stable source-ID ordering,
1–100-row pages and a next offset (maximum request offset 999900). Detail IDs come
from those lists and use a source-profile/mapping namespace, independent of legacy
direct-OAuth IDs. The source database remains read-only.

The endpoint renderer is reused, then projected onto a strict live response:
circuit metadata, A/Z port/device identities and linked monitoring only. No raw
rows, credentials, management addresses, unrelated devices, arbitrary SQL or writes
can be requested. Monitoring failure is Unavailable, never a healthy fallback.
Ownership and approval are rechecked after enrichment so a transfer or local stop
during a read cannot release the old circuit response.

The portal holds a waiting HTTP request for at most 20 seconds. The connector
long-polls outbound for at most 5 seconds at a time; requests expire, results are
single-use and bounded to 1 MiB, and revoked/obsolete results are discarded.
Operational payloads are not stored in either metadata database or application
logs. Only opaque/source-ID mappings and request/outcome audit metadata persist.
Private-network HTTP test mode also exposes these responses without encryption.

In the hosted portal, sign in as your **organization admin**, open **Connector**,
and generate a pairing code. Platform owners create client organizations but do
not implicitly become members of them.

In this connector's installed environment with its usual `OCP_*` configuration:

```powershell
# Only if this connector has not already been initialized:
ocp init --organization-name "Your Company"

ocp pair-portal --portal-url http://127.0.0.1:8080
# Paste the one-time code at the private prompt.
ocp run-portal-agent
```

Use the portal's reachable HTTPS origin in production. Localhost HTTP is allowed
for development on the same machine. For testing on a trusted private network,
the single default-off `OCP_TEST_MODE=true` testing-mode setting permits
private-IP HTTP for both the connector listener and portal pairing/heartbeats.
It accepts literal RFC1918 IPv4 or ULA IPv6 addresses only:

```ini
OCP_PORTAL_URL=http://10.210.4.224:8080
OCP_TEST_MODE=true
```

Set these in the connector service's environment and restart it before pairing.
Include the `http://` scheme; do not append `/portal` or `/api`. This opt-in is
required for pairing, loading a saved HTTP connection and sending heartbeats,
including the CLI agent. It is not stored in the pairing file, so disabling it
blocks further private HTTP heartbeats. Pairing codes and portal credentials
travel without encryption; restrict both hosts and the network to trusted users,
and switch to HTTPS and disable the option for production. HTTP to public IPs,
non-localhost DNS names, link-local addresses or malformed origins remains blocked.
Use this one flag for supported testing-mode behavior; there is no separate portal
testing flag. Set it in each service's environment when running both apps over
private HTTP. It does not relax authentication, authorization, Observium or outbound
partner connection requirements, or HTTPS certificate verification.
When updating an existing test deployment, replace `OCP_ALLOW_INSECURE_HTTP` or
`OCP_PORTAL_ALLOW_INSECURE_HTTP` with `OCP_TEST_MODE`; the old names no longer enable testing.
The agent verifies TLS for HTTPS and does not
follow redirects or use environment-provided proxies. The portal's organization
association comes from the pairing code, not a user-supplied tenant ID; pairing
does not rewrite the connector's existing local identity or partner configuration.

The pairing command stores a bearer credential in
`~/.open-carrier-portal/portal-connection.json` and refuses to overwrite an existing
file. On Unix it creates the directory with mode 700 and file with mode 600; on
Windows keep this file in your private user profile and restrict its ACL to the
service account. Do not commit, share, or log this file. Both commands accept
`--connection-file` for a service-account-specific location. To replace a pairing,
generate a new code in the portal and use a new private file path with **both**
commands, then securely remove the old credential file.

Run the agent under your service supervisor for persistent operation. It sends
a heartbeat every 30 seconds, reports network/server errors, and retries those
errors at that interval. Invalid/revoked credentials stop the agent with an error
instead of silently reconnecting. `ocp run-portal-agent --once` sends a single
heartbeat for troubleshooting. Stop an interactive agent with Ctrl+C.
Refresh the portal page for current status; **Connected** means a heartbeat was
received within 90 seconds, not that Observium or the source database is healthy.
Use the portal's **Disconnect connector** action to revoke the credential.

## Connector administration web UI

This is a **local UI for the carrier connector**, not the separately deployed
Carrier-Portal hosted application. It works without the hosted portal. **One connector
process serves both the partner API and the authenticated UI on the same port.**

### First start

Use this connector's Python **3.14+** virtual environment, with its usual private
`OCP_TOKEN_SIGNING_KEY`, `OCP_DATABASE_PATH`, issuer, and source credentials loaded.
The hosted portal's Python environment and `open-portal` accounts are not used here.

```bash
# Run inside the connector checkout, with its virtual environment active:
ocp create-admin --username admin
ocp serve
```

Choose a private password of 10-256 characters at the terminal prompts. There is no
default account, public account registration, or web-based first-admin bootstrap.
Open **http://127.0.0.1:8000/admin**. After sign-in, Home shows quick circuit search
and setup to-dos for any missing company identity, source connections, or mappings.
Review and run readiness checks under **Setup** (`/admin/setup`). Existing `ocp init`
identities and source profiles are reused. Changing the company name preserves
organization and connector IDs. Hosted pairing, heartbeat and remote job workers
are disabled by default even if an old pairing file still exists. For short-term
migration only, existing deployments can set `OCP_ENABLE_LEGACY_HOSTED=true`
to restore the old screens, workers, and commands. Existing permissions for hosted
sharing do not automatically become direct peer grants.

Open **Partner Connections** (`/admin/remote`) to configure either direction. On the
instance sharing data, provision a credential for the receiving company and explicitly
grant and share the circuits it should see. Send the public HTTPS partner API address,
client ID, one-time-displayed client secret and allowed scope privately. On the receiving
instance, put the secret in the service environment, then enter its variable name and
the other connection details and test the connection. For mutual sharing, repeat in
the other direction. Open **Shared With Us** on the receiving instance to browse the
approved data. To share circuits, the owner explicitly selects the database used by
the partner API (under Connections or via `OCP_SOURCE_DB_PROFILE`), restarts the
service after changing that selection, and creates a share for each circuit.
Reapprove older direct circuit shares after upgrading, or after changing the
API database or mappings. New shares are bound to the source they were approved for.
Monitored devices and ports use their own scopes and resource grants. A circuit share
alone does not grant independent access to its devices or ports. This workflow does
not use a hosted account or an invitation link.

For a connector on another server, use an SSH tunnel from your workstation:

```bash
ssh -L 8000:127.0.0.1:8000 YOUR_USER@CONNECTOR_SERVER
```

Then browse the same localhost URL. The connector CLI refuses non-loopback
bind addresses by default. For an HTTPS reverse proxy, pass `--base-url https://YOUR_ADMIN_HOSTNAME` while
keeping the listener loopback. The proxy must preserve that Host header and
restrict `/admin` and `/admin/*` to authorized operators; publish only the required
API routes to partners. With a different port, supply matching
`--port` and `--base-url` values.

Use one `ocp-connector` systemd service running `ocp serve`; no `ocp-admin` service is
needed. Default deployments do not start a hosted portal agent. When using the
temporary legacy opt-in, do not run multiple workers or a separate agent against
the same pairing file.
The legacy `ocp serve-admin` command now starts the same combined application,
also on port 8000 by default.

For temporary testing on a trusted private network only, explicitly set
`OCP_TEST_MODE=true` in the connector environment. This permits literal
RFC1918/ULA private IPs, not public IPs or arbitrary HTTP hostnames. For example:

```ini
OCP_TEST_MODE=true
OCP_ISSUER_URL=http://10.210.4.223:8000
OCP_ADMIN_BASE_URL=http://10.210.4.223:8000
```

Start with `ocp serve --host 10.210.4.223` and open
`http://10.210.4.223:8000/admin/setup`. The bind IP must match the configured UI
origin; wildcard network binds are not allowed. A warning is logged: admin
passwords, session cookies, partner secrets and data travel without encryption.
Restrict the listener to authorized test clients using your firewall. Disable
the option and return to a loopback listener behind HTTPS after testing.
The same flag also enables private-IP HTTP portal pairing and heartbeats as described
above. It does not relax TLS requirements for Observium or outbound partner connections,
or disable authentication or sharing permissions.

Missing/disabled source profiles, invalid mappings, or missing saved integration
credentials are logged and shown to signed-in administrators. Integration endpoints
and readiness return 503 while configuration is invalid; the UI remains available
for repairs. Core configuration errors such as a missing signing key still prevent
startup. Use the same existing absolute `OCP_DATABASE_PATH` and secrets when
switching from the old two-process setup.
Set a private umask (for example `umask 077`) before first initialization and protect
the metadata database and its backups: they contain local admin credential hashes,
session hashes, partner grants, configuration and audit events.

### Administration sections

- **Setup:** one numbered checklist for company identity, connections, database
  mapping and optional Carrier Portal pairing, followed by verification and sharing last.
  Connections links to database/monitoring setup and partner connections so the
  checklist stays compact as more connections are added. Database badges
  distinguish selected, missing and disabled profiles; selecting a source does not
  mark it healthy. Run the explicit source connectivity/mapping check before sharing.
  Portal pairing is optional; a heartbeat does not mean source data is ready.
- **Identity:** initialize or rename your company without rotating identity IDs.
- **Carrier Portal:** a guided page opens the portal's **Connector** page in a new
  tab, explains how a company administrator generates a one-time code (valid for
  15 minutes), and accepts only that code. It warns that generating a replacement
  code disconnects the previous connector. The installer sets `OCP_PORTAL_URL`
  to the hosted portal's HTTPS origin and optionally `OCP_PORTAL_CA_BUNDLE` to a
  trusted PEM CA file, then restarts the connector. These are not editable form
  fields; submitted URL/CA fields cannot override installer settings. Without a
  configured portal address or an enabled company identity, the page explains what
  is missing instead of accepting a code. Existing pairings continue to use their
  saved portal address; existing saved CA settings remain a fallback if no CA is
  configured in the environment. Certificate verification remains mandatory.
  The pairing
  credential is saved locally using the existing protected connection file, never
  rendered back into a page. While the connector runs it sends heartbeats every
  30 seconds. The page distinguishes pairing from a confirmed connection and shows
  connection errors. Use **Check connection** to verify immediately. Do not run another
  `run-portal-agent` against the same connection file simultaneously.
  **Disconnect locally** deletes the saved credential; also revoke the connection
  in the hosted portal to invalidate the server-side credential. Disconnect before
  replacing a pairing. `serve --connection-file PATH` selects an existing
  CLI pairing file or a service-account-specific private location.
- **Connections:** a compact database card contains database name, host, port,
  username and password. Driver, connection name, password environment variable,
  TLS CA and profile status are under collapsed **Advanced settings**. Mapping,
  activation and optional monitoring have their own collapsed sections.
  **Test connection** tests the submitted details without saving them or checking
  mappings; re-enter an unsaved password when returning to the form. **Save connection**
  validates configuration and saves it without claiming connectivity or read-only
  permissions. Blank passwords retain the existing saved credential.
  If the configured password environment variable has a value, the page says
  **Password managed by server configuration**, hides the password input, and
  rejects UI attempts to override it. Otherwise UI passwords are saved in private
  files alongside the metadata database, in `<metadata-filename>.credentials/`,
  not inside SQLite, the environment file, logs or rendered pages. Environment
  credentials take precedence. API startup, CLI source testing and UI mapping/
  connection checks all load the same credentials. Keep these files with protected
  database backups. Unix directories/files use modes 700/600; on Windows restrict
  the directory ACL to the connector service account. These files contain plaintext
  secrets protected by filesystem permissions, not an encrypted vault.
  Use absolute paths for SQLite. Remote MySQL requires a trusted TLS CA; existing
  CLI plaintext opt-ins are preserved but cannot be newly enabled through the UI.
  Connectivity/mapping tests are SELECT-only and **cannot prove** a MySQL account
  has no write privileges; provision a dedicated read-only account yourself.
  For optional Observium monitoring, set the actual read-only API token in the
  **connector service's environment**, normally as `OCP_OBSERVIUM_API_TOKEN`.
  Connections accepts the **environment-variable NAME**, never the token itself.
  The form saves only the HTTPS URL, variable name and optional CA path;
  Observium token entry and local token-file storage are not supported.
  For a manual Linux launch, run `export OCP_OBSERVIUM_API_TOKEN='<your-read-only-api-token>'`
  in the same shell before starting the connector. For systemd or Docker, configure
  the service/container environment and restart it. Setting the variable in another
  terminal does not update a running process. The app does not automatically load
  `.env` files; the deployment must load them. Protect any environment files and
  exclude secrets from source control.
  Save the URL and variable name, then use **Test effective Observium connection**.
  Explicit `OCP_OBSERVIUM_BASE_URL`/`OCP_OBSERVIUM_API_TOKEN` deployment settings
  override saved UI settings, and the test checks those effective settings.
  Restart after saving to apply changes to the partner API.
  Secrets remain on this connector, never in the hosted portal.
- **Mapping:** browse/filter your database schema, choose a connector resource and
  source table, then drag columns onto connector fields. Keyboard users can select
  a column and choose **Assign** instead. Schema discovery returns identifiers, not
  records, up to 50,000 columns and 50,000 foreign-key columns. Larger databases
  fail explicitly without truncating the schema; expose a dedicated read-only schema
  containing the tables needed for sharing if those bounds are exceeded.
  Collapsed source tables create their column controls only when expanded or found
  by search, keeping large catalogs usable. Declared single-column foreign keys suggest joins; explicitly confirm
  each suggestion or select a relationship manually. Similar column names are
  never treated as a relationship automatically.
  Up to eight joins per resource are supported. Each target must have a
  single-column primary or full, non-partial unique key; one-to-many and composite
  joins are not supported because they could multiply resource rows. Map child
  collections as separate resources instead. **LEFT JOIN** preserves unmatched
  source rows with NULL fields; **INNER JOIN** excludes them. The required
  `source_id` must stay on the primary source table.
  Preview reads at most five rows of explicitly mapped columns and shows the
  generated, parameterized SQL. Preview does not save the draft. **Validate and
  save mappings** checks every enabled resource and join before persisting;
  invalid mappings are not saved. Clear individual fields or remove a resource
  explicitly. Advanced JSON remains available; legacy single-table mappings are
  compatible. There is no arbitrary SQL editor and no writes to the source
  database. Validation checks schema and join keys, not complete source-data
  referential integrity or read-only permissions. Restart the connector after
  saving to apply mappings to the running API.
- **Partners:** a numbered linking workflow sits alongside a sharing-status panel.
  Incoming requests have a **Review request** shortcut; existing links have readable
  status badges, database names, **Review / change sharing**, and immediate stop controls.
  Technical IDs and legacy direct OAuth configuration stay under expandable details.
  Select a company that requested circuit access from portal Sharing,
  verify the resolved company, and link it to a mapped company row. Previously linked
  companies are also selectable for deliberate reapproval. Manual Company ID entry
  is collapsed under Advanced. The
  **Companies from your database** directory reads company names
  and local source IDs through the saved `companies.source_id` and `companies.name`
  mapping. It defaults to the selected source connection, or lets you choose a
  connection explicitly. The searchable, scrollable directory shows up to 100 companies
  per page, with previous/next links to reach later records. Search matches company
  names or source IDs across the whole mapped directory, not just the current page.
  After a verified portal lookup, select the matching database company row;
  the review shows its name and exact source ID without copying or typing it.
  Full-layout access reveals an additional required consent; the server enforces
  both approvals even without JavaScript. Searching or
  paging clears the database-company selection but retains the selected portal company.
  Listing or selecting companies does not persist company records, create partners,
  or grant access. Missing mappings and database failures are shown explicitly,
  with failures recorded in Logs without company records.
  **Shared portal companies** lists received revisions and local approval status.
  Link/approve here or stop an existing approval immediately. Successful linking
  confirms active portal acknowledgement; connection errors explicitly report
  unconfirmed activation and appear in Logs.
  **Connect without the portal** jumps to the direct inbound OAuth controls under
  **Advanced**. Direct connector-to-connector access requires no portal account or pairing:
  the owner issues a credential and grants, and the recipient configures the owner's HTTPS
  address and credential under **Partner connections**. Repeat in the opposite direction
  for bilateral access. These controls are not needed for portal company sharing.
  Provision direct inbound partners after confirming bilateral
  approval out of band. Select scopes and specific opaque resource IDs, or
  explicitly opt in to all resources for those scopes. Client secrets appear
  **once**, only in the successful creation response. Copy them privately;
  diagnostics and subsequent pages do not reveal stored secrets/hashes.
  Circuit shares additionally require a matching `circuits:read` grant. Revoking
  a partner disables its relationship, OAuth clients and circuit shares; already
  issued tokens then fail the API's existing live authorization checks.
- **Partner connections:** portal recipients need no direct connection setup;
  a short explanation links to Partners. Collapsed **Advanced** controls configure
  named outbound connections to other companies' connectors,
  using OAuth credentials they issue to you. Each secret stays in a named local
  environment variable. Test token acquisition and capabilities, or retrieve an
  explicitly authorized opaque circuit path. The connector's capabilities endpoint
  requires `observium:devices:read` and an available monitoring adapter; circuits-only
  connections report OAuth authentication separately without requesting capabilities.
  HTTPS is required outside localhost;
  TLS verification cannot be disabled, redirects are rejected, and tokens are
  neither persisted nor displayed. This is manual browsing, not background
  synchronization. Saving a new connection name preserves other saved connections.
- **Navigation:** Setup, Logs, Account and sign-out controls appear in the utility row.
  Setup navigation below shows checkmarks for configured company identity, enabled
  database connections, required mappings, valid portal pairing, sharing and direct partner
  connections. Checks are derived from current saved settings, not page visits, and
  disappear when the relevant configuration is disabled, removed or becomes incomplete.
  Mapping checks include the extra references required when monitoring is enabled.
  Connections does not require selecting a legacy API-default profile. Mapping is
  complete when every enabled database connection has its required fields configured;
  disabled profiles do not block completion. Without an explicit API-default profile,
  readiness checks validate all enabled database connections without selecting one,
  changing API configuration or granting access.
  They do not perform network/database tests or claim live service health; use
  readiness checks to validate connectivity and source schema. Portal and sharing
  remain optional.
- **Logs:** All recent operational events, with component, action and interaction
  filters and an Observium connection-log shortcut, alongside the existing
  administration/partner API audit trails. `/admin/diagnostics` is an authenticated
  compatibility redirect to `/admin/logs`; there is no separate Diagnostics page.
  Audit histories show the latest 50 rows each and are separate from operational
  filtering and retention.
  Operational logs cover startup/configuration, HTTP request outcomes, administrator
  actions/session failures, database connectivity/mapping errors, Observium HTTP and
  transport failures, portal pairing/heartbeats and CLI outcomes. The newest 100 events
  per view are displayed; the newest 2,000 operational events are retained in the
  connector metadata database. This does not prune the existing audit trails.
  Each HTTP response includes a generated `X-Request-ID`; error pages show this
  diagnostic reference, which ties request and integration events together.
  Existing `X-Correlation-ID` API behavior remains separate and unchanged.
  Tokens, passwords, cookies, pairing codes, query strings, SQL/parameters and
  source/response records are not included in operational logs. Upstream failures
  record safe categories, HTTP status and target origin without URL credentials
  or paths. Unhandled server errors retain stack locations, not raw exception
  messages or payloads. Raw Uvicorn access logs are replaced with safe route-template
  request logs.
  Events are also written to service stderr: use `journalctl -u your-service-name -f`
  for systemd or `docker logs --tail 100 -f your-container-name` for Docker.
  Configure long-term collection/retention in your deployment. If local diagnostics
  persistence fails, `diagnostics.storage_failed` is reported in service output
  rather than silently hiding the logging failure.
  For an Observium failure, check **Observium connection logs** first: missing
  setup/token, expired admin form verification, DNS/TLS/timeout, rejected credentials,
  HTTP 404/429/5xx, redirects and invalid JSON are distinguished. No raw
  configuration/secret bundle is exported.
- **Logs:** A dedicated `/admin/logs` page for signed-in local administrators,
  separate from the portal's platform-owner Logs page. Only this connector's
  `local_operational_logs` records are displayed; no portal logs are copied or
  fetched. Click an **Action ID** to group uses of the same control, or an
  **Interaction ID** to see a single press and its requests/events. Both fields
  also have exact-match filters, with 100 events per page and the existing 2,000
  event retention. Old log rows remain available with blank interaction fields.
  Logs are independently written to connector service output:
  `journalctl -u ocp-connector -f`.
  Buttons, form submissions, links and disclosure controls receive DOM IDs and
  `data-action-id` attributes, including controls created by the mapping editor.
  Primary actions have readable IDs such as `connector.mapping.preview`,
  `connector.mapping.save` and `connector.action.readiness`; other IDs derive from
  static page/control identity/structure, not control labels or entered values.
  Set an explicit `data-action-id` for new controls that must keep their logical ID
  through layout redesigns. Each press gets a fresh UUID; requests keep separate
  generated `X-Request-ID` references. JavaScript is required to identify the
  pressed control; direct requests remain usable and are labelled `connector.direct`.
  `X-Action-ID` / `X-Interaction-ID` headers, or reserved `__ocp_action` /
  `__ocp_interaction` link/form parameters, carry the press through requests and
  same-origin redirects. The browser removes reserved parameters after loading.
  Invalid IDs are explicitly rejected, and recording a UI activation requires a
  local admin session and its CSRF token. IDs are diagnostic metadata, never
  credentials or authorization claims.
  Portal live reads carry the originating press in poll response headers and
  result-upload headers without changing job/result JSON. Source/monitoring events
  inherit that interaction and use the live-job UUID as their request reference.
  Copy the Interaction ID between the two separate log pages to follow a read.
  Routine background/assets/session checks stay quiet; checks explicitly made by
  a button press and failures are logged. Existing audit retention is unchanged.
  Same-turn fetches are tagged automatically. Async handlers must capture
  `const interaction = window.ocpInteractions.capture(button)` before awaiting or
  scheduling work, then use `interaction.fetch(...)` for each follow-up request.
  This preserves the press across asynchronous work even when another control is
  clicked meanwhile. The bundled mapping and session UI follow this behavior.
  Observium redirects do not pass a health check, even if they contain success-shaped
  JSON; configure the final HTTPS installation base URL instead.
  The read-only Observium health check requests `api/v0/devices/` with `pageno=1`
  and `pagesize=1`, and validates the device collection (an empty collection is valid).
  It does not depend on the installation serving an OpenAPI specification. Returned
  device records are not logged or persisted by this check.
- **Account:** change your password and invalidate that account's admin sessions.
  Additional local admins and forgotten-password recovery require CLI operator
  access:

  ```bash
  ocp create-admin --username another-admin
  ocp reset-admin-password --username admin
  ```

Create/reset commands report the resolved connector metadata database path.
Use the running connector service's environment, service user and working directory
so these commands update the same database as the web UI. A successful reset takes
effect without restarting the connector. Existing login-attempt throttling still
applies; wait five minutes if the browser reports too many attempts.

Admin sessions expire after **one hour of inactivity**, not one hour after login.
Authenticated page navigation and CSRF-validated actions renew both the server
expiry and cookie. Signed-in pages also report real keyboard, pointer, scroll and
drag/drop activity at most once per minute, so editing mappings without saving
counts as activity. Hidden or untouched tabs do not send periodic keepalive requests;
asset loads and status checks do not extend a session.

The page warns five minutes before inactivity expiry. On expiry, it keeps the page
and in-memory mapping draft rather than redirecting or clearing it. Sign in in a
separate tab, then choose **Resume session** on the original page. Resume verifies
the same administrator and refreshes CSRF values without replacing draft assignments
or previews. Known-expired forms are blocked from submitting until resumed.
Drafts are not persisted by this mechanism: closing or reloading a page can still
discard unsaved edits. Network renewal failures are shown explicitly and retried.

Sessions are stored server-side as token hashes, and
are separate from partner OAuth credentials. State-changing forms require CSRF
tokens. The UI enforces its configured host, checks supplied Origin headers, and
uses HttpOnly/SameSite=Strict cookies (Secure cookies on HTTPS). Failed logins are
rate-limited by client address. Password resets revoke existing admin sessions.

### Applying source changes and limitations

After validating a source profile, use **Select for API restart**. Restart the
connector service to apply the selection and any Observium changes. Saved UI
settings are read at API startup. Explicit environment settings
`OCP_SOURCE_DB_PROFILE` and `OCP_OBSERVIUM_BASE_URL` take precedence. Changes are not silently
hot-reloaded into existing API workers.

The existing Uvicorn factory entry point also serves both API and UI.
With that entry point, `OCP_ADMIN_BASE_URL` sets the UI's trusted origin (default:
`OCP_ISSUER_URL`) and `OCP_PORTAL_CONNECTION_FILE` can select a private pairing
file. `ocp serve` defaults its UI origin to `http://127.0.0.1:8000`, or the chosen
port; `--base-url`/`OCP_ADMIN_BASE_URL` override it. The issuer remains the OAuth
token issuer and does not need changing just to use an SSH tunnel for the UI.

The hosted portal connection supports **pairing, heartbeats, company-policy
approval synchronization and live own-company/partner circuit list/endpoint/status requests**.
Remote management commands are not implemented; legacy explicit share metadata is not converted into direct
OAuth grants. Remote portal pairing requires HTTPS and
certificate trust, except for the explicit private-IP HTTP testing opt-in above. Direct partner
sharing and outbound partner browsing are independent of the hosted portal.

Run the UI integration tests with `python -m pytest tests/test_admin.py`. They
cover authentication, CSRF/Host/Origin checks, throttling, password reset,
identity preservation, source/mapping discovery and previews, API activation,
direct sharing/revocation, portal pairing/heartbeat, and outbound OAuth browsing.

## Requirements

- Python 3.14 or newer
- An Observium Subscription Edition installation with its REST API enabled
- A dedicated Observium API token configured for read-only access
- HTTPS for both partner-to-connector and connector-to-Observium traffic

Observium's documented REST API supports devices, ports, and alerts using an API token.
Its separately documented Graph API returns rendered graph images and uses HTTP Basic
authentication. Because that is not a numeric time-series API, this connector currently
advertises no numeric metric capability and returns a capability-not-supported error
from `/v1/metrics`. It does not fabricate points or store a broader Observium password.

## Development setup

Create a Python 3.14 virtual environment and install the package:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

The [`app.env.example`](./app.env.example) file shows the required and integration-specific
environment settings; omitted optional settings use application defaults. Copy it to a
private environment file, replace the secret placeholders, and restrict its permissions
(for example, `chmod 600 app.env`). Do not commit the live environment file. When running
the API as a systemd service, point `EnvironmentFile` to that private file. The example
uses an HTTPS issuer URL; set `OCP_ISSUER_URL` to the connector's actual HTTPS URL before
using it outside localhost. A full connector deployment requires both a configured
source database profile and an Observium URL with a read-only API token.

For a local development instance, use a secret manager rather than shell environment
variables in production:

```powershell
$env:OCP_TOKEN_SIGNING_KEY = python -c "import secrets; print(secrets.token_urlsafe(48))"
$env:OCP_ISSUER_URL = "https://connector.company.example"
$env:OCP_TOKEN_AUDIENCE = "open-carrier-portal"
$env:OCP_DATABASE_PATH = ".\ocp.db"
$env:OCP_OBSERVIUM_BASE_URL = "https://observium.company.example"
$env:OCP_OBSERVIUM_API_TOKEN = "<read-only-observium-api-token>"
```

The operational source database connection is separate from the connector metadata
database. Configure a source profile once; it stores connection settings and a mapping
in the connector's SQLite metadata database, but stores only the name of the environment
variable containing the password. Currently supported drivers are MySQL and read-only
SQLite (useful for development or a local NetTool export):

```powershell
$env:OCP_SOURCE_DB_PASSWORD = "<read-only-database-password>"
ocp configure-source `
  --name nettool `
  --driver mysql `
  --host "nettool-db.company.example" `
  --port 3306 `
  --database "nettool" `
  --username "ocp_reader" `
  --password-env OCP_SOURCE_DB_PASSWORD `
  --tls-ca "C:\certs\database-ca.pem"
ocp test-source --name nettool
$env:OCP_SOURCE_DB_PROFILE = "nettool"
```

New `configure-source` profiles also start unmapped. Use the administration mapper or
pass `--mapping-file` explicitly; updating a connection without that option preserves
its existing mapping. `ocp test-source` reports `ocp_contract_ready=false` and missing
fields until the core mapping is configured. Map the fields before using the profile
for partner data.

The optional source example template follows the supplied NPDB schema: `company`, `Location`,
`CompanyLocation`, `RackUnit`, `Device`, `Port`, `LitCircuit`, `Service`, `CircuitLayout`,
`CircuitLayoutItem`, `Patch` and `PseudoWire`. It maps `DeviceName`, `PortName`,
the separate physical-address columns, and `CompanyLocationA`/`CompanyLocationZ`;
it does not invent `Location.Name`, `Location.Address`, or `ALocationID`/`ZLocationID`.
It is verified against an independently declared SQLite fixture shaped like the
supplied schema, not against a live customer MySQL deployment.
`CircuitLayoutItem.TableName` is the
polymorphic item discriminator used by NetTool (`Port`, `Patch`, or `PW`), and `TablePK`
identifies the corresponding source row. Check the mapping against the actual database
with `ocp test-source`; if table or column names differ, provide a JSON mapping file with
`--mapping-file`. Mappings select only explicitly listed columns and accept simple
table/column identifiers, not arbitrary SQL. Use a dedicated read-only database account.
Remote MySQL connections require TLS with a CA file. Keep the password environment
variable available to the connector process as well as to the CLI when testing the
profile. For a trusted, isolated network where the database cannot negotiate modern
verified TLS, an administrator may instead explicitly select plaintext mode:

```bash
ocp configure-source \
  --name nettool \
  --driver mysql \
  --host "10.0.0.20" \
  --port 3306 \
  --database "nettool" \
  --username "ocp_reader" \
  --password-env OCP_SOURCE_DB_PASSWORD \
  --allow-insecure
```

Use either `--tls-ca` for verified TLS or `--allow-insecure` to disable MySQL TLS;
they cannot be combined. Remote connections fail closed if neither option is provided.
Plaintext mode exposes the database credentials and traffic to anyone able to monitor
that network segment. Use it only on a controlled, isolated network with firewall rules
limiting access to the connector host. Prefer verified TLS or an encrypted tunnel.

To authorize a partner for circuits, create its client with the circuit scope and
explicitly share each permitted circuit. `share-circuit` prints the opaque public circuit
ID the partner uses; revoke a share at any time:

```powershell
ocp add-partner --name "Trusted Partner" --scope circuits:read
ocp share-circuit `
  --partner-id "<partner-id>" `
  --circuit-source-id "926" `
  --visibility sfn_path
ocp revoke-circuit-share `
  --partner-id "<partner-id>" `
  --circuit-source-id "926"
```

`endpoints` visibility returns only the configured A/Z ports. `sfn_path` and
`full_shared_path` return the ordered `CircuitLayoutItem` path, resolving only its
`Port`, `Patch`, `PW`, and mapped `NewDarkFiberCircuit` source records. Every returned component ID is opaque and is
available only inside the authorized parent circuit response.

Initialize the owning organization and create the first mutually approved partner:

```powershell
ocp init --organization-name "Example Carrier"
ocp add-partner --name "Trusted Partner"
```

`ocp add-partner` prints the new client secret once. Transfer it through an approved
secret-sharing channel. The bootstrap command currently records both relationship
approvals, so it should be run only after approval has occurred outside the connector.

Run the API:

```powershell
uvicorn open_carrier_portal.main:create_app_from_env --factory --host 127.0.0.1 --port 8000
```

Terminate TLS at an approved reverse proxy or configure an HTTPS-capable application
server before exposing the connector to partners. The interactive OpenAPI documentation
is available at `/docs`.

Run validation:

```powershell
python -m ruff check .
python -m ruff format --check .
python -m pytest
```

## ZIP download and Git

A GitHub ZIP contains project files but not the `.git` directory. This downloaded folder
is therefore not currently a Git repository: it has no commit history, branches, remote,
or normal pull/push behavior. Clone the original repository to retain its history, or run
`git init` here and add the correct GitHub remote before using Git workflows. The files
in this ZIP do not identify the original remote URL.
