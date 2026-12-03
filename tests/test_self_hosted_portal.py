from __future__ import annotations

import re
from contextlib import asynccontextmanager
from html import unescape
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from npdb_fixture import create_npdb
from test_admin import BASE, login, post

from open_carrier_portal.adapters.observium import ObserviumAdapter
from open_carrier_portal.config import Settings
from open_carrier_portal.main import create_app
from open_carrier_portal.repository import Repository
from open_carrier_portal.source_database import SourceMapping


def instance(root: Path, *, source: bool, key: str):
    root.mkdir()
    settings = Settings(
        root / "metadata.db", BASE, "test", key * 48,
        source_database_profile="inventory" if source else None,
    )
    repository = Repository(settings.database_path, settings.token_signing_key)
    repository.initialize()
    if source:
        database = root / "source.db"
        create_npdb(database)
        repository.put_source_database_profile(
            name="inventory", driver="sqlite", database_name=str(database),
            host=None, port=None, username=None, password_env_var=None, tls_ca_path=None,
            timeout_seconds=10, mapping_json=SourceMapping.nettool_defaults().to_json(),
        )
    stale = root / "hosted.json"
    stale.write_text('{"saved":"legacy"}', encoding="utf-8")
    app = create_app(settings, repository=repository, connection_file=stale)
    app.state.admin_store.set_password("operator", "operator-password")
    return app, repository


def link(markup: str, text: str) -> str:
    match = re.search(r'href="([^"]*)"[^>]*>' + re.escape(text) + r"</a>", markup)
    assert match, f"Missing link to {text}"
    return unescape(match[1])


def test_local_dashboard_and_circuit_to_device_and_port_status(tmp_path, monkeypatch):
    app, repository = instance(tmp_path / "carrier", source=True, key="a")
    outbound = []
    monkeypatch.setattr(
        "open_carrier_portal.admin.http_client", lambda *_: outbound.append("unexpected"),
    )

    def monitoring(request):
        if "/devices/" in request.url.path:
            return httpx.Response(200, json={"device": {
                "device_id": 1301, "hostname": "edge-a", "status": 1,
            }})
        return httpx.Response(200, json={"port": {
            "port_id": 1101, "device_id": 1301, "ifName": "xe-0/0/1",
            "ifOperStatus": "up", "ifAdminStatus": "up", "ifSpeed": 10000000000,
            "sensor_rx_power": 0, "sensor_tx_power": -2.5,
        }})

    @asynccontextmanager
    async def monitored(_settings, _repository, *, enabled):
        assert enabled
        adapter = ObserviumAdapter(
            base_url="https://monitor.example", api_token="test-token",
            repository=repository, transport=httpx.MockTransport(monitoring),
        )
        try:
            yield adapter
        finally:
            await adapter.close()

    monkeypatch.setattr("open_carrier_portal.local_inventory.monitoring_for_live", monitored)
    with TestClient(app, base_url=BASE) as browser:
        assert browser.get("/admin/inventory").url.path == "/admin/login"
        assert browser.get("/admin/shared").url.path == "/admin/login"
        login(browser)
        home = browser.get("/")
        assert home.url.path == "/admin/home"
        assert "Sites" in home.text and "Shared With Us" in home.text
        assert "Legacy hosted integration" not in browser.get("/admin/setup").text
        assert browser.get("/admin/portal").status_code == 404
        assert browser.get("/admin/partners").status_code == 404
        assert browser.post("/admin/heartbeat").status_code == 404
        site = browser.get(link(home.text, "Open Sites &rarr;"))
        assert "100 Main Street" in site.text
        site_detail = browser.get(link(site.text, "Example City, IA, 100 Main Street"))
        assert "Rack A" in site_detail.text
        rack = browser.get(link(site_detail.text, "Rack A"))
        assert "edge-a" in rack.text
        device = browser.get(link(rack.text, "edge-a"))
        assert device.status_code == 200 and "Operational status: up" in device.text
        port = browser.get(link(device.text, "xe-0/0/1"))
        assert port.status_code == 200
        assert "0 dBm" in port.text and "-2.5 dBm" in port.text
        circuit = browser.get(link(port.text, "Example circuit"))
        assert circuit.status_code == 200
        assert "Endpoint A" in circuit.text and "Endpoint Z" in circuit.text
        assert browser.get(link(circuit.text, "Open port")).status_code == 200
    assert not outbound


def test_two_instances_can_browse_shared_circuit_and_revoke(tmp_path, monkeypatch):
    owner, repository = instance(tmp_path / "owner", source=True, key="a")
    recipient, _ = instance(tmp_path / "recipient", source=True, key="b")
    with (
        TestClient(owner, base_url=BASE) as owner_client,
        TestClient(recipient, base_url=BASE) as recipient_client,
    ):
        login(owner_client)
        login(recipient_client)
        public_id = repository.ocp_resource_id("nettool", "circuit", "926")
        credential = post(
            owner_client, "partner", name="Receiving carrier", scope="circuits:read",
            resources=public_id, consent="yes",
        )
        assert credential.status_code == 200
        partner, client_id, secret = re.findall(r"<td>([^<]+)</td>", credential.text)[-3:]
        for source_id in ("926", "927"):
            share = post(owner_client, "share", partner=partner, circuit=source_id,
                         visibility="endpoints")
            assert share.status_code == 200
        monkeypatch.setenv("OCP_TEST_PEER_SECRET", secret)
        remote = post(
            recipient_client, "remote", name="Owner", url="https://owner.example",
            client=client_id, scope="circuits:read", secret_env="OCP_TEST_PEER_SECRET",
        )
        assert remote.status_code == 200

        calls = []

        def bridge(request):
            assert request.url.host == "owner.example"
            calls.append(request.url.path)
            path = str(request.url.copy_with(scheme="", host="", port=None))
            response = owner_client.request(
                request.method, path, headers={
                    key: value for key, value in request.headers.items() if key != "host"
                }, content=request.content,
            )
            return httpx.Response(response.status_code, json=response.json())

        monkeypatch.setattr(
            "open_carrier_portal.admin.http_client",
            lambda _ca: httpx.Client(transport=httpx.MockTransport(bridge), follow_redirects=False),
        )
        response = recipient_client.get("/admin/shared")
        assert response.status_code == 200
        assert secret not in response.text
        assert "Example circuit" in response.text and "Unshared circuit" not in response.text
        detail_url = link(response.text, "Example circuit")
        detail = recipient_client.get(detail_url)
        assert detail.status_code == 200
        assert "A/Z endpoints" in detail.text and "Endpoint Z" in detail.text
        assert "private-order-123" not in detail.text
        assert calls == [
            "/oauth/token", "/v1/circuits", "/oauth/token", f"/v1/circuits/{public_id}",
        ]
        assert post(owner_client, "unshare", partner=partner, circuit="926").status_code == 200
        assert "No shared records" in recipient_client.get("/admin/shared").text
        assert recipient_client.get(detail_url).status_code == 404
        assert post(
            owner_client, "share", partner=partner, circuit="926", visibility="endpoints",
        ).status_code == 200
        second_source = tmp_path / "replacement.db"
        create_npdb(second_source)
        repository.put_source_database_profile(
            name="inventory", driver="sqlite", database_name=str(second_source),
            host=None, port=None, username=None, password_env_var=None, tls_ca_path=None,
            timeout_seconds=10, mapping_json=SourceMapping.nettool_defaults().to_json(),
        )
        assert recipient_client.get(detail_url).status_code == 503
        assert "Example circuit" not in recipient_client.get("/admin/shared").text
        assert "Example circuit" in recipient_client.get("/admin/circuits").text
