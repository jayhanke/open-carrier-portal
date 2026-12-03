from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC
from html import escape
from urllib.parse import urlencode

from open_carrier_portal.circuits import CircuitReader
from open_carrier_portal.company_policies import source_fingerprint
from open_carrier_portal.config import Settings
from open_carrier_portal.errors import ResourceNotFoundError
from open_carrier_portal.live_contract import (
    CircuitPage,
    CircuitQuery,
    InventoryRef,
    LiveCircuit,
    LivePort,
    MonitoringStatus,
    UnavailableEndpoint,
)
from open_carrier_portal.live_reader import monitoring_for_live, read_circuit_view
from open_carrier_portal.repository import Repository, SourceDatabaseProfile
from open_carrier_portal.source_database import configured_profile_database

CIRCUITS_PATH = "/admin/circuits"


def local_namespace(profile: SourceDatabaseProfile) -> str:
    return f"local-circuits:{profile.profile_id}:{source_fingerprint(profile)}"


async def read_local_circuits(
    repository: Repository, settings: Settings, profile: SourceDatabaseProfile, query: CircuitQuery,
) -> CircuitPage | LiveCircuit:
    source = configured_profile_database(
        replace(profile, timeout_seconds=min(profile.timeout_seconds, 10)), settings.database_path,
    )
    async with monitoring_for_live(
        settings, repository, enabled=query.operation == "circuits.read",
    ) as monitoring:
        reader = CircuitReader(
            repository, source, monitoring,
            integration=local_namespace(profile),
            monitoring_required=False,
            allow_unresolved_path_items=True,
        )
        result = await asyncio.wait_for(
            read_circuit_view(reader, query, layout_enabled=True, allow_summary_detail=True),
            timeout=20,
        )
    if repository.get_source_database_profile_by_id(profile.profile_id) != profile:
        raise ResourceNotFoundError("The database connection changed during the read.")
    return result


def circuits_url(profile_id: str, query: CircuitQuery, *, offset: int | None = None) -> str:
    return CIRCUITS_PATH + "?" + urlencode({
        "source": profile_id, "q": query.query, "order": query.order,
        "offset": query.offset if offset is None else offset, "limit": query.limit,
    })


def circuit_search(
    profiles: list[SourceDatabaseProfile], selected: str, query: CircuitQuery,
) -> str:
    sources = "".join(
        f'<option value="{escape(profile.profile_id)}"'
        f'{" selected" if profile.profile_id == selected else ""}>{escape(profile.name)}</option>'
        for profile in profiles
    )
    orders = "".join(
        f'<option value="{key}"{" selected" if key == query.order else ""}>{label}</option>'
        for key, label in (
            ("source", "Source order"), ("name_asc", "Name A-Z"), ("name_desc", "Name Z-A"),
        )
    )
    return (
        f'<form class="circuit-search" action="{CIRCUITS_PATH}" method="get">'
        f'<label>Database<select name="source">{sources}</select></label>'
        '<label>Search circuits<input type="search" name="q" maxlength="120" '
        f'value="{escape(query.query)}" placeholder="Name, description or source ID"></label>'
        f'<label>Order<select name="order">{orders}</select></label>'
        f'<input type="hidden" name="limit" value="{query.limit}">'
        "<button type=\"submit\">Search / filter</button></form>"
    )


def data_issues(issues: list[str]) -> str:
    if not issues:
        return ""
    return (
        '<details class="layout-warning"><summary><strong>Incomplete data</strong> &mdash; '
        f"{len(issues)} issue(s)</summary><ul>"
        + "".join(f"<li>{escape(issue)}</li>" for issue in issues)
        + "</ul></details>"
    )


def circuit_list(page: CircuitPage, profile_id: str, query: CircuitQuery) -> str:
    base = circuits_url(profile_id, query)
    body = data_issues(page.issues)
    if page.items:
        body += (
            '<div class="scroll"><table><thead><tr><th>Circuit</th>'
            "<th>Description</th><th>Billing company</th></tr></thead><tbody>"
        )
        for item in page.items:
            target = escape(base + "&circuit=" + item.id)
            body += (
                f'<tr><td><a href="{target}">{escape(item.name or "Unnamed circuit")}</a></td>'
                f"<td>{escape(item.description or 'Not supplied')}</td>"
                f"<td>{escape(item.billing_company_name or 'Not supplied')}</td></tr>"
            )
        body += "</tbody></table></div>"
    else:
        body += (
            "<p>No matching circuits.</p>" if query.query else "<p>No circuits on this page.</p>"
        )
    links = []
    if query.offset:
        url = escape(circuits_url(profile_id, query, offset=max(0, query.offset - query.limit)))
        links.append(f'<a rel="prev" href="{url}">Previous page</a>')
    if page.next_offset is not None and page.next_offset <= 999_900:
        url = escape(circuits_url(profile_id, query, offset=page.next_offset))
        links.append(f'<a rel="next" href="{url}">Next page</a>')
    if links:
        body += '<nav aria-label="Circuit pages">' + "".join(links) + "</nav>"
    return body


def _fields(fields: list[tuple[str, str]]) -> str:
    return (
        '<dl class="record-fields">'
        + "".join(f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>"
                  for label, value in fields)
        + "</dl>"
    )


def port_status(status: MonitoringStatus) -> str:
    if status.state != "available":
        label = "Not linked" if status.state == "not_linked" else "Unavailable"
        return f'<p class="port-status">Observium: <strong>{label}</strong></p>'
    labels = {
        "1": "Up", "2": "Down", "3": "Testing", "4": "Unknown", "5": "Dormant",
        "6": "Not present", "7": "Lower layer down", "up": "Up", "down": "Down",
    }

    def state(raw: str | None) -> str:
        return labels.get((raw or "").strip().casefold(), raw or "Unknown")

    def optical(value: float | None) -> str:
        return "Not reported" if value is None else f"{value:g} dBm"

    observed = status.last_observed_at
    return '<div class="port-status"><strong>Observium</strong>' + _fields([
        ("Oper", state(status.operational_status)), ("Admin", state(status.administrative_status)),
        ("Speed", f"{status.speed_bps:,} bps" if status.speed_bps is not None else "Not reported"),
        ("RX", optical(status.optical_rx_dbm)), ("TX", optical(status.optical_tx_dbm)),
        ("Last polled",
         observed.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
         if observed is not None and observed.tzinfo is not None
         else observed.isoformat() + " (timezone not supplied)" if observed else "Not reported"),
    ]) + "</div>"


def _port_fields(port: LivePort, *, label: str = "Port", source: str | None = None) -> str:
    fields = [
        (label, InventoryRef(
            resource="ports", id=port.port_id, name=port.port_name or "Unnamed port",
        )),
        ("Device", InventoryRef(resource="devices", id=port.device_id, name=port.device_name)),
    ]
    if port.rack is not None:
        fields.append(("Rack", port.rack))
    if port.location is not None:
        fields.append(("Site", port.location))
    body = _fields([(label, record.name) for label, record in fields])
    if source is not None:
        body += '<p class="inventory-links">' + " &middot; ".join(
            f'<a href="/admin/inventory?{escape(urlencode({
                "source": source, "resource": record.resource, "record": record.id,
            }))}">Open {escape(label.lower())}</a>'
            for label, record in fields
        ) + "</p>"
    return body + port_status(port.port_status)


def _layout(circuit: LiveCircuit, source: str | None) -> str:
    start = '<div class="layout-panel"><h3>Circuit layout</h3>'
    if circuit.layout is None:
        return start + "<p>Ordered layout details are unavailable.</p></div>"
    body = start + '<ol class="circuit-path" aria-label="Ordered circuit layout">'
    labels = {
        "port": ("P", "Port"), "patch": ("/", "Patch"), "pseudowire": ("PW", "Pseudowire"),
        "dark_fiber": ("DF", "Dark fiber"), "unresolved": ("?", "Layout item"),
    }
    roles = {"a": "Side A", "z": "Side Z", "a_secondary": "Side A secondary",
             "z_secondary": "Side Z secondary", "port": "Port"}
    for item in circuit.layout.items:
        if item.kind == "blank":
            body += (
                f'<li class="path-step path-blank" data-position="{item.position}" '
                'aria-label="Empty layout slot"></li>'
            )
            continue
        marker, title = labels[item.kind]
        detail = item.name or item.patch_type or (
            item.ports[0].port_name if item.kind == "port" and item.ports else None
        ) or title
        body += (
            f'<li class="path-step path-{item.kind}" data-position="{item.position}">'
            f'<span class="path-marker" aria-hidden="true">{marker}</span><div class="path-body">'
            f'<div class="path-heading"><span class="eyebrow">{title}</span> '
            f'<strong>{escape(detail)}</strong><small>Position {item.position}</small></div>'
        )
        if item.kind == "unresolved":
            body += "<p>Details unavailable. No connection or status is inferred.</p>"
        else:
            body += "".join(
                _port_fields(port, label=roles[port.role], source=source) for port in item.ports
            )
        body += "</div></li>"
    return body + "</ol></div>"


def circuit_detail(circuit: LiveCircuit, return_url: str, *, source: str | None = None) -> str:
    state = "Unknown" if circuit.active is None else "Active" if circuit.active else "Inactive"
    body = (
        f'<p><a href="{escape(return_url)}">Back to circuit list</a></p>'
        '<div class="circuit-detail"><header class="circuit-identification"><div>'
        f'<p class="eyebrow">Circuit</p><h3>{escape(circuit.name or "Unnamed circuit")}</h3>'
        f'<p class="record-description">{escape(circuit.description or "")}</p></div>'
        f'<span class="circuit-state">{state}</span></header>'
        '<p><small>Inventory state is not a health check.</small></p>'
        + data_issues(circuit.issues)
        + '<div class="endpoint-grid" role="group" aria-label="Circuit endpoints">'
    )
    for endpoint in circuit.endpoints:
        position = endpoint.position.upper()
        body += (
            f'<article class="endpoint-card"><h4><span class="endpoint-marker">{position}</span>'
            f"Endpoint {position}</h4>"
        )
        if isinstance(endpoint, UnavailableEndpoint):
            body += '<p class="layout-warning">Details unavailable from this source.</p>'
        else:
            body += _port_fields(endpoint, source=source)
        body += "</article>"
    return body + "</div>" + _layout(circuit, source) + "</div>"
