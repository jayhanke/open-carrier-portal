import json
import os
import re
import sqlite3
from html import escape as html_escape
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
    order = managed.save(
        "service_orders",
        values("service_orders", company_id=company, service_id=service),
    )
    circuit = managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-1",
            service_order_id=order,
            port_a_id=port_a,
            port_z_id=port_z,
            service_id=service,
        ),
    )
    assert managed.record("circuits", circuit)["port_a_id"] == port_a
    managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-1 updated",
            service_order_id=order,
            port_a_id=port_z,
            port_z_id=port_a,
            service_id=service,
            active="0",
        ),
        circuit,
    )
    assert managed.record("circuits", circuit)["port_a_id"] == port_z
    assert managed.record("circuits", circuit)["active"] == "0"
    assert managed.record("locations", site)["address1"] == "Downtown"
    assert "QCIX-1 updated" in managed.page("circuits", "csrf")
    assert "Committed Path" in managed.page("circuits", "csrf", circuit)
    assert "QCIX-1 updated" in managed.page("service_orders", "csrf", order)


def test_site_rack_device_details_show_children_and_circuits(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    company = managed.save("companies", values("companies", name="QCIX"))
    site = managed.save(
        "locations",
        values(
            "locations",
            address1="2814 North Clark Street",
            city="Davenport",
            state="IA",
        ),
    )
    rack = managed.save(
        "racks",
        values(
            "racks",
            name="RR109",
            location_id=site,
            company_id=company,
        ),
    )
    device = managed.save(
        "devices",
        values(
            "devices",
            name="QCIX-SW3",
            rack_id=rack,
            company_id=company,
            management_ip="192.0.2.4",
        ),
    )
    port_a = managed.save("ports", values("ports", name="Ethernet1", device_id=device))
    port_z = managed.save("ports", values("ports", name="Ethernet2", device_id=device))
    order = managed.save("service_orders", values("service_orders", company_id=company))
    circuit = managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-CID-1",
            service_order_id=order,
            port_a_id=port_a,
            port_z_id=port_z,
        ),
    )
    with managed.connect() as db:
        db.execute("UPDATE circuits SET description=? WHERE source_id=?", ("Davenport uplink", circuit))
        db.execute(
            "INSERT INTO circuit_patch_links(circuit_id,port_id,patch_id,patch_type,remote_ports) "
            "VALUES (?,?,?,?,?)",
            (circuit, port_a, "P-12", "Fiber", "Remote switch / Ethernet3"),
        )
    site_html = managed.page("locations", "csrf", site, view="detail")
    assert "RR109" in site_html and "Davenport" in site_html
    assert html_escape(ManagedInventory.detail_url("racks", rack)) in site_html
    rack_html = managed.page("racks", "csrf", rack, view="detail")
    assert "QCIX-SW3" in rack_html
    assert html_escape(ManagedInventory.detail_url("devices", device)) in rack_html
    device_html = managed.page("devices", "csrf", device, view="detail")
    assert "192.0.2.4" in device_html
    assert "Ethernet1" in device_html and "Ethernet2" in device_html
    assert "<th>Description</th>" in device_html
    assert "<th>Patch</th>" in device_html
    assert "<th>IP address</th>" not in device_html
    assert "<th>NNI</th>" not in device_html
    assert "Davenport uplink" in device_html
    assert "Patch P-12" in device_html
    assert "Remote switch / Ethernet3" in device_html
    assert "QCIX-CID-1" in device_html
    assert f"id={circuit}" in device_html
    port_html = managed.page("ports", "csrf", port_a, view="detail")
    assert "QCIX-CID-1" in port_html
    assert f'name="device_id" value="{device}"' in managed.page("ports", "csrf", parent_id=device)
    assert f'name="location_id" value="{site}"' in site_html
    assert f'name="rack_id" value="{rack}"' in rack_html
    assert 'select name="rack_id"' not in rack_html
    assert "Davenport, IA / RR109" in managed.page("devices", "csrf", device)
    assert "Davenport, IA / RR109 / QCIX-SW3" in managed.page("ports", "csrf", port_a)
    second = managed.save(
        "devices",
        values(
            "devices",
            name="QCIX-Transit",
            rack_id=rack,
            company_id=company,
        ),
    )
    transit_port = managed.save(
        "ports",
        values(
            "ports",
            name="Ethernet9",
            device_id=second,
        ),
    )
    with managed.connect() as db:
        db.execute(
            "INSERT INTO circuit_port_links(circuit_id,port_id,link_type) VALUES (?,?,?)",
            (circuit, transit_port, "patch"),
        )
    transit_html = managed.page("devices", "csrf", second, view="detail")
    assert "QCIX-CID-1" in transit_html
    assert "QCIX" in transit_html and "Active" in transit_html


def test_order_can_create_circuit_before_endpoints_are_known(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    company = managed.save("companies", values("companies", name="QCIX"))
    order = managed.save(
        "service_orders",
        values("service_orders", company_id=company, description="New cross connect"),
    )
    circuit = managed.save(
        "circuits",
        values("circuits", name="QCIX-NEW", service_order_id=order),
    )
    record = managed.record("circuits", circuit)
    assert record["port_a_id"] == record["port_z_id"] == ""
    assert record["billing_company_id"] == company
    assert record["active"] == "1"
    assert record["service_order_id"] == order
    assert "To be assigned" in managed.page("circuits", "csrf", circuit)
    assert "Create circuit for this order" in managed.page("service_orders", "csrf", order)
    assert f'value="{order}" selected' in managed.page("circuits", "csrf", order_id=order)
    with pytest.raises(ValueError, match="existing service order"):
        managed.save("circuits", values("circuits", name="Orphan", service_order_id="missing"))


def test_existing_endpoint_schema_upgrades_without_losing_circuits(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    company = managed.save("companies", values("companies", name="QCIX"))
    order = managed.save("service_orders", values("service_orders", company_id=company))
    site = managed.save("locations", values("locations", address1="Downtown"))
    rack = managed.save("racks", values("racks", name="Core", location_id=site))
    device = managed.save("devices", values("devices", name="Router", rack_id=rack))
    a = managed.save("ports", values("ports", name="A", device_id=device))
    z = managed.save("ports", values("ports", name="Z", device_id=device))
    circuit = managed.save(
        "circuits",
        values("circuits", name="Legacy", service_order_id=order, port_a_id=a, port_z_id=z),
    )
    with sqlite3.connect(managed.path) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute(
            "CREATE TABLE circuit_layouts_upgrade (source_id TEXT PRIMARY KEY, "
            "port_a_id TEXT NOT NULL REFERENCES ports(source_id), "
            "port_z_id TEXT NOT NULL REFERENCES ports(source_id), name TEXT)"
        )
        db.execute(
            "INSERT INTO circuit_layouts_upgrade "
            "SELECT source_id,port_a_id,port_z_id,name FROM circuit_layouts"
        )
        db.execute("DROP TABLE circuit_layouts")
        db.execute("ALTER TABLE circuit_layouts_upgrade RENAME TO circuit_layouts")
    reopened = inventory(tmp_path)
    assert reopened.record("circuits", circuit)["port_a_id"] == a
    with sqlite3.connect(reopened.path) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        columns = {row[1]: row[3] for row in db.execute("PRAGMA table_info(circuit_layouts)")}
        assert columns["port_a_id"] == columns["port_z_id"] == 0


def test_circuit_route_uses_ordered_existing_ports(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    site = managed.save("locations", values("locations", address1="Downtown"))
    rack = managed.save("racks", values("racks", name="Core", location_id=site))
    device = managed.save("devices", values("devices", name="Router", rack_id=rack))
    company = managed.save("companies", values("companies", name="QCIX"))
    order = managed.save("service_orders", values("service_orders", company_id=company))
    ports = [
        managed.save("ports", values("ports", name=f"et-0/0/{i}", device_id=device))
        for i in range(4)
    ]
    circuit = managed.save(
        "circuits",
        values(
            "circuits",
            name="QCIX-2",
            service_order_id=order,
            port_a_id=ports[0],
            port_z_id=ports[3],
        ),
    )
    builder = managed.page("circuits", "csrf", circuit)
    assert 'id="draft-sort-list"' in builder and "Add Pseudowire" in builder
    assert "Back to Circuit Detail" in builder and "Start Draft" not in builder
    assert 'action="/admin/platform-save"' not in builder
    assert 'action="/admin/platform-save"' in managed.page("circuits", "csrf", circuit, view="edit")
    managed.route_action(circuit, "Patch", ports[0], other=ports[3])
    assert "Replace connection" in managed.page("circuits", "csrf", circuit)
    managed.route_action(circuit, "discard")
    assert "Replace connection" not in managed.page("circuits", "csrf", circuit)
    managed.route_action(circuit, "add", port_id=ports[1])
    managed.route_action(circuit, "add", port_id=ports[2])
    assert managed.route(circuit) == []
    managed.route_action(circuit, "commit")
    route = managed.route(circuit)
    managed.route_action(circuit, "start")
    assert [step["item_source_id"] for step in route] == ports[1:3]
    managed.route_action(circuit, "up", item_id=route[1]["source_id"])
    managed.route_action(circuit, "commit")
    managed.route_action(circuit, "start")
    assert [step["item_source_id"] for step in managed.route(circuit)] == [ports[2], ports[1]]
    with pytest.raises(ValueError, match="already in the route"):
        managed.route_action(circuit, "add", port_id=ports[1])
    with pytest.raises(ValueError, match="existing port"):
        managed.route_action(circuit, "add", port_id="unknown")
    managed.route_action(circuit, "remove", item_id=route[0]["source_id"])
    managed.route_action(circuit, "commit")
    managed.route_action(circuit, "start")
    assert [step["item_source_id"] for step in managed.route(circuit)] == [ports[2]]
    managed.route_action(circuit, "add", port_id=ports[1])
    managed.route_action(circuit, "discard")
    assert len(managed.route(circuit)) == 1
    managed.route_action(circuit, "start")
    managed.route_action(circuit, "Patch", ports[0], other=ports[2])
    managed.route_action(circuit, "PW", ports[2], other=ports[3], pwid="PW-44")
    html = managed.page("circuits", "csrf", circuit)
    keys = re.findall(r'data-key="([^"]+)"', html)
    assert len(keys) == 5
    managed.route_action(circuit, "reorder", order=",".join(reversed(keys)))
    with pytest.raises(ValueError, match="immediately"):
        managed.route_action(circuit, "commit")
    managed.route_action(circuit, "reorder", order=",".join(keys))
    managed.route_action(circuit, "ends", ports[1], other=ports[3])
    assert managed.record("circuits", circuit)["port_a_id"] == ports[0]
    managed.route_action(circuit, "commit")
    assert managed.record("circuits", circuit)["port_a_id"] == ports[1]
    assert "PW-44" in managed.page("circuits", "csrf", circuit)
    managed.route_action(circuit, "start")
    managed.route_action(circuit, "replace", ports[2], keys[3], ports[0], "PW-45")
    managed.route_action(circuit, "commit")
    assert managed.record("circuits", circuit)["port_z_id"] == ports[0]


def test_manage_ports_shows_records_beyond_first_200(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    site = managed.save("locations", values("locations", address1="Downtown"))
    rack = managed.save("racks", values("racks", name="Core", location_id=site))
    device = managed.save("devices", values("devices", name="Router", rack_id=rack))
    with managed.connect() as db:
        db.executemany(
            "INSERT INTO ports(source_id,name,device_id) VALUES (?,?,?)",
            [(f"port-{number}", f"Port {number:03}", device) for number in range(205)],
        )
    assert len(managed.rows("ports")) == 205
    assert "Port 204" in managed.page("ports", "csrf")


def test_rejects_missing_references_and_unmanaged_database(tmp_path: Path) -> None:
    managed = inventory(tmp_path)
    company = managed.save("companies", values("companies", name="QCIX"))
    order = managed.save("service_orders", values("service_orders", company_id=company))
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
                service_order_id=order,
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
        mapping_json=json.dumps(
            {
                "resources": {
                    "locations": {
                        "table": "locations",
                        "columns": {
                            "source_id": "source_id",
                            "address1": "address1",
                            "city": "city",
                            "state": "state",
                        },
                    },
                    "racks": {
                        "table": "racks",
                        "columns": {
                            "source_id": "source_id",
                            "name": "name",
                            "location_id": "location_id",
                        },
                    },
                }
            }
        ),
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
        detail = browser.get(saved.headers["location"])
        for kind, parent_field, label in (
            ("racks", "location_id", "Rack 109"),
            ("devices", "rack_id", "Core switch"),
            ("ports", "device_id", "Ethernet1"),
        ):
            assert detail.status_code == 200
            parent = re.search(f'name="{parent_field}" value="([^"]+)"', detail.text).group(1)
            detail = browser.post("/admin/platform-save", data={
                "csrf": csrf, "resource": kind, "record_id": "",
                **values(kind, name=label, **{parent_field: parent}),
            }, follow_redirects=True)
            assert label in detail.text
        assert detail.url.params["resource"] == "devices"
        assert "Add Port" in detail.text
        assert "QCIX Downtown" in browser.get("/admin/manage").text
        assert len(managed.rows("locations")) == 1
        browse = browser.get("/admin/inventory?resource=locations")
        assert browse.status_code == 200
        record_url = (
            re.search(r'href="([^"]*record=location_[a-f0-9]{24}[^"]*)"', browse.text)
            .group(1)
            .replace("&amp;", "&")
        )
        detail_redirect = browser.get(record_url, follow_redirects=False)
        assert detail_redirect.status_code == 303
        assert "view=detail" in detail_redirect.headers["location"]
        assert "QCIX Downtown" in browser.get(detail_redirect.headers["location"]).text
        assert browser.get("/admin/orders").status_code == 200
        company = managed.save("companies", values("companies", name="QCIX"))
        created_order = browser.post(
            "/admin/platform-save",
            data={
                "csrf": csrf,
                "resource": "service_orders",
                "record_id": "",
                **values("service_orders", company_id=company, description="New link"),
            },
            follow_redirects=False,
        )
        assert created_order.status_code == 303
        assert created_order.headers["location"].startswith("/admin/orders?id=")
        order_id = created_order.headers["location"].split("id=", 1)[1]
        order_page = browser.get(created_order.headers["location"])
        assert "Create circuit for this order" in order_page.text
        created_circuit = browser.post(
            "/admin/platform-save",
            data={
                "csrf": csrf,
                "resource": "circuits",
                "record_id": "",
                **values("circuits", name="QCIX-LINK", service_order_id=order_id),
            },
            follow_redirects=False,
        )
        assert created_circuit.status_code == 303
        assert "To be assigned" in browser.get(created_circuit.headers["location"]).text
