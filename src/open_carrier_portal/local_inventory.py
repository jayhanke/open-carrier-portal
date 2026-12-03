from __future__ import annotations

from dataclasses import replace
from html import escape
from urllib.parse import urlencode

from fastapi.concurrency import run_in_threadpool

from open_carrier_portal.circuits import CircuitReader
from open_carrier_portal.config import Settings
from open_carrier_portal.inventory_reader import KINDS, read_inventory_view
from open_carrier_portal.live_contract import (
    InventoryQuery,
    InventoryRef,
    InventoryResource,
    InventoryView,
    MonitoringStatus,
)
from open_carrier_portal.live_reader import monitoring_for_live
from open_carrier_portal.local_circuits import data_issues, local_namespace, port_status
from open_carrier_portal.models import CircuitDevice, CircuitPort
from open_carrier_portal.repository import Repository, SourceDatabaseProfile
from open_carrier_portal.source_database import configured_profile_database

LABELS: dict[InventoryResource, str] = {
    "locations": "Sites", "racks": "Racks", "devices": "Devices", "ports": "Ports",
    "companies": "Billing Companies", "circuits": "Circuits",
}


async def local_inventory(
    repository: Repository, settings: Settings, profile: SourceDatabaseProfile,
    query: InventoryQuery,
) -> InventoryView:
    return await run_in_threadpool(
        read_inventory_view, repository, profile, query, settings.database_path,
        namespace=local_namespace(profile),
    )


async def inventory_status(
    repository: Repository, settings: Settings, profile: SourceDatabaseProfile,
    record: InventoryRef,
) -> CircuitPort | CircuitDevice | None:
    if record.resource not in {"devices", "ports"}:
        return None
    namespace = local_namespace(profile)
    source_id = repository.source_resource_id(record.id, namespace, KINDS[record.resource])
    if source_id is None:
        return None
    source = configured_profile_database(
        replace(profile, timeout_seconds=min(profile.timeout_seconds, 10)), settings.database_path,
    )
    async with monitoring_for_live(settings, repository, enabled=True) as adapter:
        reader = CircuitReader(
            repository, source, adapter, integration=namespace, monitoring_required=False,
            allow_unresolved_path_items=True,
        )
        return (
            await reader.port(source_id) if record.resource == "ports"
            else await reader.device(source_id)
        )


def inventory_url(profile_id: str, resource: InventoryResource, **params: object) -> str:
    return "/admin/inventory?" + urlencode({"source": profile_id, "resource": resource, **params})


def _record_url(profile: SourceDatabaseProfile, record: InventoryRef) -> str:
    if record.resource == "circuits":
        return "/admin/circuits?" + urlencode({"source": profile.profile_id, "circuit": record.id})
    return inventory_url(profile.profile_id, record.resource, record=record.id)


def inventory_header(
    profiles: list[SourceDatabaseProfile], profile: SourceDatabaseProfile, query: InventoryQuery,
) -> str:
    tabs = '<nav class="inventory-tabs" aria-label="Inventory types">' + "".join(
        f'<a href="{escape(inventory_url(profile.profile_id, resource))}"'
        f'{" aria-current=\"page\"" if query.resource == resource else ""}>{label}</a>'
        for resource, label in LABELS.items() if resource != "circuits"
    ) + "</nav>"
    options = "".join(
        f'<option value="{escape(item.profile_id)}"'
        f'{" selected" if item == profile else ""}>{escape(item.name)}</option>'
        for item in profiles
    )
    return (
        tabs + '<form class="circuit-search" action="/admin/inventory" method="get">'
        f'<input type="hidden" name="resource" value="{query.resource}">'
        f'<label>Database<select name="source">{options}</select></label>'
        '<button type="submit">Open database</button></form>'
    )


def _status_panel(status: CircuitPort | CircuitDevice) -> str:
    observed = status.monitoring
    if observed is None:
        label = {
            "not_linked": "Not linked to Observium",
            "not_configured": "Observium is not configured",
            "unavailable": "Observium readings unavailable",
        }.get(status.monitoring_state, "No readings available")
        return f'<div class="record-summary"><h3>Current status</h3><p>{label}</p></div>'
    fields = {"operational_status", "last_observed_at"}
    if isinstance(status, CircuitPort):
        fields |= {"administrative_status", "speed_bps", "optical_rx_dbm", "optical_tx_dbm"}
    data = MonitoringStatus(state="available", **observed.model_dump(include=fields))
    if isinstance(status, CircuitDevice):
        text = f"<p>Operational status: {escape(data.operational_status or 'Unknown')}</p>"
        if data.last_observed_at is not None:
            text += f"<p>Last polled: {escape(data.last_observed_at.isoformat())}</p>"
    else:
        text = port_status(data)
    return '<div class="record-summary"><h3>Current status</h3>' + text + "</div>"


def inventory_content(
    profile: SourceDatabaseProfile,
    query: InventoryQuery,
    view: InventoryView,
    status: CircuitPort | CircuitDevice | None,
    status_unavailable: bool,
) -> str:
    record = view.selected or view.parent
    links = ""
    if record:
        links = '<nav class="breadcrumbs" aria-label="Inventory path">' + " / ".join(
            [f'<a href="{escape(inventory_url(profile.profile_id, query.resource))}">'
             f'{LABELS[query.resource]}</a>']
            + [f'<a href="{escape(_record_url(profile, parent))}">{escape(parent.name)}</a>'
               for parent in (view.selected.parents if view.selected else [])]
            + [escape(record.name)]
        ) + "</nav>"
    heading = record.name if record else LABELS[view.resource]
    body = links + f'<header class="record-header"><h3>{escape(heading)}</h3></header>'
    body += data_issues(view.issues)
    if view.selected and view.selected.attributes:
        body += '<dl class="record-summary">' + "".join(
            f"<div><dt>{escape(field.label)}</dt><dd>{escape(field.value)}</dd></div>"
            for field in view.selected.attributes
        ) + "</dl>"
    if status_unavailable:
        body += '<p class="layout-warning">Current status could not be read. Check Logs.</p>'
    elif status is not None:
        body += _status_panel(status)
    if view.relations:
        body += '<nav class="inventory-tabs" aria-label="Related inventory">' + "".join(
            f'<a href="{escape(inventory_url(
                profile.profile_id, relation.resource, parent_resource=relation.parent.resource,
                parent_id=relation.parent.id,
            ))}">{escape(relation.label)}</a>'
            for relation in view.relations
        ) + "</nav>"

    params: dict[str, object] = {"limit": query.limit, "q": query.query}
    if query.record_id:
        params["record"] = query.record_id
    if query.parent_id:
        params.update(parent_id=query.parent_id, parent_resource=query.parent_resource)
    hidden = (
        f'<input type="hidden" name="{key}" value="{escape(str(value))}">'
        for key, value in {
            "source": profile.profile_id, "resource": query.resource, **params,
        }.items() if key != "q"
    )
    body += (
        '<form class="circuit-search" action="/admin/inventory" method="get">'
        + "".join(hidden)
        + f'<label>Search {LABELS[view.listing_resource].lower()}'
        f'<input type="search" name="q" value="{escape(query.query)}" maxlength="120"></label>'
        '<button type="submit">Search</button></form>'
    )
    body += (
        '<div class="scroll"><table><thead><tr>'
        f'<th scope="col">{LABELS[view.listing_resource]}</th><th scope="col">Details</th>'
        '</tr></thead><tbody>'
    )
    for item in view.items:
        url = escape(_record_url(profile, item))
        details = " &middot; ".join(
            [f'<a href="{escape(_record_url(profile, parent))}">{escape(parent.name)}</a>'
             for parent in item.parents]
            + [f"{escape(field.label)}: {escape(field.value)}" for field in item.attributes]
        )
        body += f'<tr><td><a href="{url}">{escape(item.name)}</a></td><td>{details}</td></tr>'
    if not view.items:
        body += '<tr><td colspan="2">No matching records.</td></tr>'
    body += '</tbody></table></div><nav aria-label="Inventory pages">'
    if query.offset:
        offset = max(0, query.offset - query.limit)
        url = escape(inventory_url(profile.profile_id, query.resource, offset=offset, **params))
        body += f'<a rel="prev" href="{url}">Previous page</a>'
    if view.next_offset is not None and view.next_offset <= 999_900:
        url = escape(inventory_url(
            profile.profile_id, query.resource, offset=view.next_offset, **params,
        ))
        body += f'<a rel="next" href="{url}">Next page</a>'
    return body + "</nav>"
