from __future__ import annotations

import os
import re
from html import escape
from typing import Literal
from urllib.parse import quote, urlencode

import httpx
from pydantic import Field, model_validator

from open_carrier_portal.config import validate_connector_url
from open_carrier_portal.errors import ConfigurationError, ConnectorError, UpstreamResponseError
from open_carrier_portal.live_contract import CircuitSummary, MonitoringStatus, WireModel
from open_carrier_portal.local_circuits import data_issues, port_status
from open_carrier_portal.models import CircuitDetails, CircuitPort, Device, Interface, Page

PeerResource = Literal["circuits", "devices", "interfaces"]
PeerResult = (
    Page[CircuitSummary] | Page[Device] | Page[Interface] | CircuitDetails | Device | Interface
)
PEER_RESOURCES: dict[PeerResource, tuple[str, str, str]] = {
    "circuits": ("Circuits", "circuits:read", r"circuit_[a-f0-9]{24}"),
    "devices": ("Devices", "observium:devices:read", r"device_[a-f0-9]{24}"),
    "interfaces": ("Ports", "observium:interfaces:read", r"interface_[a-f0-9]{24}"),
}
MAX_RESPONSE_BYTES = 2_000_000


class PeerQuery(WireModel):
    resource: PeerResource = "circuits"
    record: str | None = Field(default=None, pattern=r"^(circuit|device|interface)_[a-f0-9]{24}$")
    cursor: str | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def valid_context(self) -> PeerQuery:
        if self.record and (
            self.cursor or not re.fullmatch(PEER_RESOURCES[self.resource][2], self.record)
        ):
            raise ValueError("the record must match the selected inventory type")
        return self


def _read_response(
    client: httpx.Client, method: str, url: str, *,
    auth: tuple[str, str] | None = None,
    data: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> bytes:
    with client.stream(method, url, auth=auth, data=data, headers=headers) as response:
        if response.status_code in {401, 403, 404}:
            raise ConnectorError(
                response.status_code, "peer_access_denied", "The partner denied this request.",
            )
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise UpstreamResponseError("The partner response exceeds the browser limit")
        return bytes(body)


class PeerToken(WireModel):
    access_token: str = Field(min_length=1, max_length=8192, pattern=r"^[!-~]+$")
    token_type: str = "Bearer"
    expires_in: int | None = None
    scope: str | None = None


def read_peer(client: httpx.Client, remote: dict[str, str], query: PeerQuery) -> PeerResult:
    url = validate_connector_url(remote.get("url", ""))
    scope = PEER_RESOURCES[query.resource][1]
    if scope not in remote.get("scope", "").split():
        raise ConnectorError(
            403, "peer_scope_missing", "This scope is not configured for the peer.",
        )
    secret = os.getenv(remote.get("secret_env", ""))
    client_id = remote.get("client")
    if not client_id or not secret:
        raise ConfigurationError("The partner credential is not configured in the service")
    token = PeerToken.model_validate_json(_read_response(
        client, "POST", url + "/oauth/token", auth=(client_id, secret),
        data={"grant_type": "client_credentials", "scope": scope},
    ))
    if token.token_type.casefold() != "bearer":
        raise UpstreamResponseError("The peer did not issue a bearer token")
    path = "/v1/" + query.resource
    if query.record:
        path += "/" + quote(query.record, safe="")
    elif query.cursor:
        path += "?" + urlencode({"cursor": query.cursor})
    result = _read_response(
        client, "GET", url + path, headers={"Authorization": "Bearer " + token.access_token},
    )
    match (query.resource, bool(query.record)):
        case ("circuits", True):
            return CircuitDetails.model_validate_json(result)
        case ("circuits", False):
            return Page[CircuitSummary].model_validate_json(result)
        case ("devices", True):
            return Device.model_validate_json(result)
        case ("devices", False):
            return Page[Device].model_validate_json(result)
        case ("interfaces", True):
            return Interface.model_validate_json(result)
        case _:
            return Page[Interface].model_validate_json(result)


def peer_url(peer: str, resource: PeerResource, **params: str) -> str:
    return "/admin/shared?" + urlencode({"peer": peer, "resource": resource, **params})


def peer_picker(names: list[str], peer: str, query: PeerQuery, scopes: str) -> str:
    options = "".join(
        f'<option value="{escape(name)}"{" selected" if name == peer else ""}>'
        f"{escape(name)}</option>" for name in names
    )
    shortcuts = "".join(
        f'<a href="{escape(peer_url(peer, resource))}"'
        f'{" aria-current=\"page\"" if query.resource == resource else ""}>{label}</a>'
        for resource, (label, scope, _) in PEER_RESOURCES.items() if scope in scopes.split()
    )
    return (
        '<form class="circuit-search" action="/admin/shared" method="get">'
        f'<label>Partner<select name="peer">{options}</select></label>'
        '<button type="submit">Open partner</button></form>'
        f'<nav class="inventory-tabs" aria-label="Shared inventory types">{shortcuts}</nav>'
    )


def _peer_port(port: CircuitPort) -> str:
    name = escape(port.name or "Unnamed port")
    device = f" on {escape(port.device.name)}" if port.device else ""
    status = port.monitoring
    return f"<p>{name}{device}</p>" + (
        port_status(MonitoringStatus(
            state="available",
            **status.model_dump(include={
                "operational_status", "administrative_status", "speed_bps",
                "optical_rx_dbm", "optical_tx_dbm", "last_observed_at",
            }),
        ))
        if status is not None and port.monitoring_state == "available"
        else "<p>No current port readings supplied.</p>"
    )


def peer_content(result: PeerResult, peer: str, query: PeerQuery) -> str:
    base = escape(peer_url(peer, query.resource))
    if isinstance(result, Page):
        body = '<div class="scroll"><table><thead><tr><th>Name</th><th>Details</th></tr></thead>'
        body += "<tbody>"
        for item in result.items:
            target = escape(peer_url(peer, query.resource, record=item.id))
            details = (
                item.description if isinstance(item, CircuitSummary)
                else item.operational_status
            )
            body += (
                f'<tr><td><a href="{target}">{escape(item.name or "Unnamed record")}</a></td>'
                f"<td>{escape(details or 'Not supplied')}</td></tr>"
            )
        if not result.items:
            body += '<tr><td colspan="2">No shared records on this page.</td></tr>'
        body += "</tbody></table></div>"
        if result.next_cursor:
            target = escape(peer_url(peer, query.resource, cursor=result.next_cursor))
            body += (
                f'<nav aria-label="Shared pages"><a rel="next" href="{target}">Next page</a></nav>'
            )
        return body
    if result.id != query.record:
        raise UpstreamResponseError("The partner returned a different record")
    body = (
        f'<p><a href="{base}">Back to shared list</a></p>'
        f'<header class="record-header"><h3>{escape(result.name or "Unnamed record")}</h3></header>'
    )
    if isinstance(result, Device):
        return body + (
            '<div class="record-summary"><h3>Current status</h3>'
            f"<p>Operational status: {escape(result.operational_status or 'Unknown')}</p>"
            f"<p>Last polled: {escape(str(result.last_observed_at or 'Not reported'))}</p></div>"
        )
    if isinstance(result, Interface):
        return body + port_status(MonitoringStatus(
            state="available",
            **result.model_dump(include={
                "operational_status", "administrative_status", "speed_bps",
                "optical_rx_dbm", "optical_tx_dbm", "last_observed_at",
            }),
        ))
    body += f"<p>{escape(result.description or '')}</p>" + data_issues(result.issues)
    if result.path is None:
        return body + "<p>The partner did not share endpoints or layout for this circuit.</p>"
    body += '<div class="circuit-detail"><div class="layout-panel">'
    if result.path.circuit_id != result.id:
        raise UpstreamResponseError("The partner returned a path for a different circuit")
    endpoints = result.path.visibility == "endpoints"
    body += "<h3>A/Z endpoints</h3>" if endpoints else "<h3>Shared circuit path</h3>"
    body += '<ol class="circuit-path">'
    for step in result.path.items:
        label = "Endpoint " + ("A" if step.position == 0 else "Z") if (
            endpoints and step.position in {0, 1}
        ) else f"Step {step.position}"
        body += f'<li class="path-step"><div class="path-body"><strong>{escape(label)}</strong> '
        body += escape(step.name or step.kind.replace("_", " ").title())
        body += "".join(
            _peer_port(port)
            for port in (step.port, step.port_a, step.port_b,
                         step.port_a_secondary, step.port_b_secondary) if port is not None
        )
        body += "</div></li>"
    return body + "</ol></div></div>"
