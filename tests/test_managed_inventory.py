import os
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from open_carrier_portal.admin import create_admin_app
from open_carrier_portal.config import Settings
from open_carrier_portal.managed_inventory import FIELDS, ManagedInventory
from open_carrier_portal.repository import SourceDatabaseProfile


def inventory(tmp_path: Path) -> ManagedInventory:
    database = tmp_path / "inventory.db"
    with sqlite3.connect(database) as db:
        db.executescript((Path(__file__).parents[1] / "deploy/inventory.sqlite.sql").read_text())
    profile = SourceDatabaseProfile(
        profile_id="qcix",
        name="QCIX inventory",
        driver="sqlite",
        host=None,
        port=None,
        database_name=str(database),
        username=None,
        password_env_var=None,
        tls_ca_path=None,
        allow_insecure=False,
        timeout_seconds=10,
        mapping_json="{}",
        enabled=True,
        created_at="",
        updated_at="",
    )
    return ManagedInventory(profile)


def values(resource: str, **changes: str) -> dict[str, str]:
    result = {name: "" for name, _, _ in FIELDS[resource]}
    result.update(changes)
    return result


def test_build_and_edit_complete_local_inventory(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    company = managed.save("companies", values("companies", name="QCIX"))
    site = managed.save("locations", values("locations", address1="Downtown", city="Chicago"))
    rack = managed.save(
        "racks", values("racks", name="Rack A", location_id=site, company_id=company)
    )
    device = managed.save("devices", values("devices", name="Router A", rack_id=rack))
    port_a = managed.save("ports", values("ports", name="xe-0/0/0", device_id=device))
    port_z = managed.save("ports", values("ports", name="xe-0/0/1", device_id=device))
    service = managed.save(
        "services",
        values(
            "services",
            name="Transport",
            type="Ethernet",
            bandwidth="10 Gbps",
        ),
    )
    circuit = managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-1",
            port_a_id=port_a,
            port_z_id=port_z,
            billing_company_id=company,
            service_id=service,
        ),
    )
    assert managed.record("circuits", circuit)["port_a_id"] == port_a
    managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-1 updated",
            port_a_id=port_z,
            port_z_id=port_a,
            billing_company_id=company,
            service_id=service,
        ),
        circuit,
    )
    assert managed.record("circuits", circuit)["port_a_id"] == port_z
    assert managed.record("locations", site)["address1"] == "Downtown"
    assert "QCIX-1 updated" in managed.page("circuits", "csrf")
    assert "Ordered route" in managed.page("circuits", "csrf", circuit)


def test_circuit_route_uses_ordered_existing_ports(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    site = managed.save("locations", values("locations", address1="Downtown"))
    rack = managed.save("racks", values("racks", name="Core", location_id=site))
    device = managed.save("devices", values("devices", name="Router", rack_id=rack))
    ports = [
        managed.save("ports", values("ports", name=f"et-0/0/{i}", device_id=device))
        for i in range(4)
    ]
    circuit = managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-2",
            port_a_id=ports[0],
            port_z_id=ports[3],
        ),
    )
    managed.route_action(circuit, "add", port_id=ports[1])
    managed.route_action(circuit, "add", port_id=ports[2])
    route = managed.route(circuit)
    assert [step["item_source_id"] for step in route] == ports[1:3]
    managed.route_action(circuit, "up", item_id=route[1]["source_id"])
    assert [step["item_source_id"] for step in managed.route(circuit)] == [ports[2], ports[1]]
    with pytest.raises(ValueError, match="already in the route"):
        managed.route_action(circuit, "add", port_id=ports[1])
    with pytest.raises(ValueError, match="existing port"):
        managed.route_action(circuit, "add", port_id="unknown")
    managed.route_action(circuit, "remove", item_id=route[0]["source_id"])
    assert [step["item_source_id"] for step in managed.route(circuit)] == [ports[2]]


def test_rejects_missing_references_and_unmanaged_database(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    with pytest.raises(ValueError, match="Choose records"):
        managed.save("racks", values("racks", name="Rack A", location_id="unknown"))
    with pytest.raises(ValueError, match="Unknown inventory type"):
        managed.rows("source_database_profiles")
    with pytest.raises(ValueError, match="A-end and Z-end"):
        managed.save(
            "circuits",
            values(
                "circuits",
                name="Invalid",
                port_a_id="same",
                port_z_id="same",
            ),
        )
    plain = tmp_path / "plain.db"
    with sqlite3.connect(plain):
        pass
    profile = SourceDatabaseProfile(
        profile_id="plain",
        name="Plain",
        driver="sqlite",
        host=None,
        port=None,
        database_name=str(plain),
        username=None,
        password_env_var=None,
        tls_ca_path=None,
        allow_insecure=False,
        timeout_seconds=10,
        mapping_json="{}",
        enabled=True,
        created_at="",
        updated_at="",
    )
    with pytest.raises(ValueError, match="not an OCP-managed inventory"):
        ManagedInventory(profile)


@pytest.mark.skipif(os.name == "nt", reason="Starlette TestClient stalls on this Windows host")
def test_platform_mode_is_opt_in_and_admin_forms_create_sites(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    settings = Settings(
        database_path=tmp_path / "metadata.db",
        issuer_url="http://localhost:8000",
        token_audience="ocp",
        token_signing_key="s" * 48,
    )
    app = create_admin_app(
        settings,
        base_url="http://127.0.0.1:8000",
        connection_file=tmp_path / "portal.json",
    )
    app.state.admin_store.set_password("operator", "operator-password")
    app.state.repository.put_source_database_profile(
        name="QCIX inventory",
        driver="sqlite",
        database_name=str(managed.path),
        host=None,
        port=None,
        username=None,
        password_env_var=None,
        tls_ca_path=None,
        timeout_seconds=10,
        mapping_json="{}",
        enabled=True,
    )
    app.state.admin_store.save("source", {"name": "QCIX inventory"})
    with TestClient(app, base_url="http://127.0.0.1:8000") as browser:
        sign_in = browser.get("/admin/login")
        token = re.search(r'name="csrf" value="([^"]+)"', sign_in.text).group(1)
        browser.post(
            "/admin/login",
            data={
                "csrf": token,
                "username": "operator",
                "password": "operator-password",
            },
            follow_redirects=False,
        )
        assert browser.get("/admin/manage").status_code == 404
        setup = browser.get("/admin/setup")
        csrf = re.search(r'name="csrf" value="([^"]+)"', setup.text).group(1)
        response = browser.post(
            "/admin/platform-mode",
            data={
                "csrf": csrf,
                "enabled": "yes",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert browser.get("/admin/manage").status_code == 200
        invalid = browser.post(
            "/admin/platform-save",
            data={
                "csrf": "wrong",
                "resource": "locations",
                "record_id": "",
                **values("locations", address1="Not saved"),
            },
        )
        assert invalid.status_code == 403
        saved = browser.post(
            "/admin/platform-save",
            data={
                "csrf": csrf,
                "resource": "locations",
                "record_id": "",
                **values("locations", address1="QCIX Downtown", city="Chicago"),
            },
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert "QCIX Downtown" in browser.get("/admin/manage").text
        assert len(managed.rows("locations")) == 1
