"""Opt-in editing for an OCP-owned SQLite inventory database."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from open_carrier_portal.repository import SourceDatabaseProfile

FIELDS: dict[str, tuple[tuple[str, str, str | None], ...]] = {
    "companies": (("name", "Company name", None),),
    "locations": (
        ("address1", "Site address / label", None),
        ("address2", "Address line 2", None),
        ("city", "City", None),
        ("state", "State / region", None),
        ("postal_code", "Postal code", None),
        ("floor", "Floor", None),
        ("suite", "Suite", None),
    ),
    "racks": (
        ("name", "Rack name", None),
        ("location_id", "Site", "locations"),
        ("company_id", "Company", "companies"),
        ("site_code", "Site code", None),
    ),
    "devices": (
        ("name", "Device name", None),
        ("rack_id", "Rack", "racks"),
        ("company_id", "Company", "companies"),
        ("type", "Device type", None),
        ("management_ip", "Management IP", None),
    ),
    "ports": (
        ("name", "Port name", None),
        ("device_id", "Device", "devices"),
        ("owner_company_id", "Owner company", "companies"),
        ("connector_type", "Connector type", None),
        ("vlan", "VLAN", None),
        ("ip_address", "IP address", None),
    ),
    "services": (
        ("name", "Service name", None),
        ("type", "Service type", None),
        ("bandwidth", "Bandwidth", None),
    ),
    "circuits": (
        ("name", "Circuit name", None),
        ("port_a_id", "A-end port", "ports"),
        ("port_z_id", "Z-end port", "ports"),
        ("billing_company_id", "Billing company", "companies"),
        ("service_id", "Service", "services"),
        ("description", "Description", None),
    ),
}
LABELS = {
    "companies": "Companies",
    "locations": "Sites",
    "racks": "Racks",
    "devices": "Devices",
    "ports": "Ports",
    "services": "Services",
    "circuits": "Circuits",
}
SINGULAR = {
    "companies": "company",
    "locations": "site",
    "racks": "rack",
    "devices": "device",
    "ports": "port",
    "services": "service",
    "circuits": "circuit",
}
REQUIRED = {
    "companies": {"name"},
    "locations": {"address1"},
    "racks": {"name", "location_id"},
    "devices": {"name", "rack_id"},
    "ports": {"name", "device_id"},
    "services": {"name", "type", "bandwidth"},
    "circuits": {"name", "port_a_id", "port_z_id"},
}


class ManagedInventory:
    def __init__(self, profile: SourceDatabaseProfile):
        if profile.driver != "sqlite" or not profile.enabled:
            raise ValueError("Main platform mode requires an enabled local SQLite connection")
        original = Path(profile.database_name)
        if original.is_symlink():
            raise ValueError("Managed inventory must be a regular local database file")
        try:
            self.path = original.resolve(strict=True)
            if not self.path.is_file():
                raise ValueError("Managed inventory must be a regular local database file")
            with self.connect() as db:
                version = db.execute("SELECT schema_version FROM ocp_managed_inventory").fetchone()
                if version is None or version[0] != 1:
                    raise ValueError("This database is not an OCP-managed inventory")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS circuit_layout_items ("
                    "source_id TEXT PRIMARY KEY, "
                    "circuit_layout_id TEXT NOT NULL "
                    "REFERENCES circuit_layouts(source_id) ON DELETE CASCADE, "
                    "position INTEGER NOT NULL, "
                    "item_type TEXT NOT NULL CHECK (item_type IN ('Port')), "
                    "item_source_id TEXT NOT NULL REFERENCES ports(source_id), "
                    "UNIQUE (circuit_layout_id, position))"
                )
                for resource, fields in FIELDS.items():
                    columns = {row["name"] for row in db.execute(f"PRAGMA table_info({resource})")}
                    expected = {"source_id"} | {
                        name for name, _, _ in fields if name not in {"port_a_id", "port_z_id"}
                    }
                    if resource == "circuits":
                        expected.add("circuit_layout_id")
                    if not expected <= columns:
                        raise ValueError("Managed inventory schema is incomplete")
                layout_columns = {
                    row["name"] for row in db.execute("PRAGMA table_info(circuit_layouts)")
                }
                if not {"source_id", "port_a_id", "port_z_id"} <= layout_columns:
                    raise ValueError("Managed inventory schema is incomplete")
        except (OSError, sqlite3.Error) as exc:
            raise ValueError("This database is not an OCP-managed inventory") from exc

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def rows(self, resource: str) -> list[sqlite3.Row]:
        self._resource(resource)
        with self.connect() as db:
            if resource == "ports":
                return db.execute(
                    "SELECT p.source_id, d.name || ' / ' || p.name AS name "
                    "FROM ports p JOIN devices d ON d.source_id=p.device_id "
                    "ORDER BY d.name, p.name LIMIT 200"
                ).fetchall()
            if resource == "devices":
                return db.execute(
                    "SELECT d.source_id, l.address1 || ' / ' || d.name AS name "
                    "FROM devices d JOIN racks r ON r.source_id=d.rack_id "
                    "JOIN locations l ON l.source_id=r.location_id "
                    "ORDER BY l.address1, d.name LIMIT 200"
                ).fetchall()
            if resource == "locations":
                return db.execute(
                    "SELECT source_id, address1 AS name FROM locations ORDER BY address1 LIMIT 200"
                ).fetchall()
            return db.execute(
                f"SELECT source_id, name FROM {resource} ORDER BY name LIMIT 200"
            ).fetchall()

    def record(self, resource: str, record_id: str) -> dict[str, str]:
        self._resource(resource)
        if len(record_id) > 64:
            raise ValueError("Invalid inventory record")
        with self.connect() as db:
            if resource == "circuits":
                row = db.execute(
                    "SELECT c.*, l.port_a_id, l.port_z_id FROM circuits c "
                    "JOIN circuit_layouts l ON l.source_id = c.circuit_layout_id "
                    "WHERE c.source_id = ?",
                    (record_id,),
                ).fetchone()
            else:
                row = db.execute(
                    f"SELECT * FROM {resource} WHERE source_id = ?",
                    (record_id,),
                ).fetchone()
        if row is None:
            raise ValueError("Inventory record not found")
        return {key: "" if value is None else str(value) for key, value in dict(row).items()}

    def save(self, resource: str, values: dict[str, str], record_id: str = "") -> str:
        self._resource(resource)
        if record_id and len(record_id) > 64:
            raise ValueError("Invalid inventory record")
        allowed = {name for name, _, _ in FIELDS[resource]}
        if set(values) != allowed:
            raise ValueError("Inventory form fields do not match this record type")
        cleaned = {key: value.strip() for key, value in values.items()}
        if any(len(value) > 500 for value in cleaned.values()):
            raise ValueError("Inventory fields must be 500 characters or fewer")
        if any(not cleaned[key] for key in REQUIRED[resource]):
            raise ValueError("Complete the required inventory fields")
        if resource == "circuits" and cleaned["port_a_id"] == cleaned["port_z_id"]:
            raise ValueError("A-end and Z-end ports must differ")
        identifier = record_id or str(uuid.uuid4())
        columns = [name for name in cleaned if name not in {"port_a_id", "port_z_id"}]
        try:
            with self.connect() as db:
                if record_id:
                    old = self.record(resource, record_id)
                    if resource == "circuits":
                        middle_ports = {
                            row[0] for row in db.execute(
                                "SELECT item_source_id FROM circuit_layout_items "
                                "WHERE circuit_layout_id=?", (old["circuit_layout_id"],)
                            )
                        }
                        if {cleaned["port_a_id"], cleaned["port_z_id"]} & middle_ports:
                            raise ValueError(
                                "An endpoint cannot also be an intermediate route port"
                            )
                        db.execute(
                            "UPDATE circuit_layouts SET port_a_id=?, port_z_id=? WHERE source_id=?",
                            (cleaned["port_a_id"], cleaned["port_z_id"], old["circuit_layout_id"]),
                        )
                    db.execute(
                        f"UPDATE {resource} SET "
                        + ", ".join(f"{column}=?" for column in columns)
                        + " WHERE source_id=?",
                        (*[cleaned[column] or None for column in columns], record_id),
                    )
                else:
                    if resource == "circuits":
                        layout_id = str(uuid.uuid4())
                        db.execute(
                            "INSERT INTO circuit_layouts "
                            "(source_id, port_a_id, port_z_id) VALUES (?, ?, ?)",
                            (layout_id, cleaned["port_a_id"], cleaned["port_z_id"]),
                        )
                        cleaned["circuit_layout_id"] = layout_id
                        columns.append("circuit_layout_id")
                    db.execute(
                        f"INSERT INTO {resource} (source_id, "
                        + ", ".join(columns)
                        + ") VALUES ("
                        + ", ".join("?" for _ in range(len(columns) + 1))
                        + ")",
                        (identifier, *[cleaned[column] or None for column in columns]),
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Choose records that exist and complete required fields") from exc
        return identifier

    def route(self, circuit_id: str) -> list[dict[str, str]]:
        circuit = self.record("circuits", circuit_id)
        with self.connect() as db:
            rows = db.execute(
                "SELECT i.source_id, i.position, i.item_source_id, "
                "d.name AS device, p.name AS port, l.address1 AS site "
                "FROM circuit_layout_items i "
                "JOIN ports p ON p.source_id=i.item_source_id "
                "JOIN devices d ON d.source_id=p.device_id "
                "JOIN racks r ON r.source_id=d.rack_id "
                "JOIN locations l ON l.source_id=r.location_id "
                "WHERE i.circuit_layout_id=? ORDER BY i.position",
                (circuit["circuit_layout_id"],),
            ).fetchall()
        return [dict(row) for row in rows]

    def route_action(
        self, circuit_id: str, action: str, port_id: str = "", item_id: str = ""
    ) -> None:
        circuit = self.record("circuits", circuit_id)
        layout_id = circuit["circuit_layout_id"]
        with self.connect() as db:
            rows = db.execute(
                "SELECT source_id, item_source_id FROM circuit_layout_items "
                "WHERE circuit_layout_id=? ORDER BY position",
                (layout_id,),
            ).fetchall()
            ids = [row["source_id"] for row in rows]
            if action == "add":
                if port_id in {circuit["port_a_id"], circuit["port_z_id"]}:
                    raise ValueError("The endpoints are already part of this route")
                if port_id in {row["item_source_id"] for row in rows}:
                    raise ValueError("This port is already in the route")
                if not db.execute("SELECT 1 FROM ports WHERE source_id=?", (port_id,)).fetchone():
                    raise ValueError("Choose an existing port")
                db.execute(
                    "INSERT INTO circuit_layout_items "
                    "(source_id,circuit_layout_id,position,item_type,item_source_id) "
                    "VALUES (?,?,?,?,?)",
                    (str(uuid.uuid4()), layout_id, len(rows) + 1, "Port", port_id),
                )
                return
            if item_id not in ids:
                raise ValueError("Route step not found")
            index = ids.index(item_id)
            if action == "remove":
                ids.pop(index)
                db.execute("DELETE FROM circuit_layout_items WHERE source_id=?", (item_id,))
            elif action == "up" and index > 0:
                ids[index - 1], ids[index] = ids[index], ids[index - 1]
            elif action == "down" and index < len(ids) - 1:
                ids[index + 1], ids[index] = ids[index], ids[index + 1]
            elif action not in {"up", "down"}:
                raise ValueError("Unknown route action")
            # Clear positions before rewriting to honor the unique layout/position constraint.
            for position, identifier in enumerate(ids, 1):
                db.execute(
                    "UPDATE circuit_layout_items SET position=? WHERE source_id=?",
                    (-position, identifier),
                )
            for position, identifier in enumerate(ids, 1):
                db.execute(
                    "UPDATE circuit_layout_items SET position=? WHERE source_id=?",
                    (position, identifier),
                )

    def page(self, resource: str, csrf: str, record_id: str = "") -> str:
        self._resource(resource)
        current = self.record(resource, record_id) if record_id else {}
        tabs = (
            '<nav class="inventory-tabs" aria-label="Manage inventory">'
            + "".join(
                f'<a href="/admin/manage?resource={kind}"'
                + (' aria-current="page"' if kind == resource else "")
                + f">{label}</a>"
                for kind, label in LABELS.items()
            )
            + "</nav>"
        )
        items = self.rows(resource)
        listing = (
            "".join(
                '<tr><td><a href="/admin/manage?'
                + escape(urlencode({"resource": resource, "id": row["source_id"]}))
                + '">'
                + escape(row["name"])
                + "</a></td></tr>"
                for row in items
            )
            or "<tr><td>No records yet.</td></tr>"
        )
        inputs = ""
        for name, label, related in FIELDS[resource]:
            value = escape(current.get(name, ""))
            required = " required" if name in REQUIRED[resource] else ""
            if related:
                options = '<option value="">Choose ' + escape(label.lower()) + "</option>"
                for row in self.rows(related):
                    selected = " selected" if row["source_id"] == current.get(name) else ""
                    options += (
                        f'<option value="{escape(row["source_id"])}"{selected}>'
                        f"{escape(row['name'])}</option>"
                    )
                inputs += (
                    f'<label class="managed-field">{escape(label)}<select name="{name}"{required}>'
                )
                inputs += options + "</select></label>"
            else:
                input_type = "text"
                if name == "management_ip":
                    input_type = "text"
                inputs += (
                    f'<label class="managed-field">{escape(label)}'
                    f'<input type="{input_type}" name="{name}" value="{value}" '
                    f'maxlength="500"{required}></label>'
                )
        guidance = {
            "companies": "Add the organizations that own equipment or receive service.",
            "locations": "Create the physical sites where your racks and devices live.",
            "racks": "Place a rack at a site, then assign devices to it.",
            "devices": "Assign each device to a rack before adding its ports.",
            "ports": "Use the interface name shown on the device, such as xe-0/0/0.",
            "services": "Define the product and bandwidth used by circuits.",
            "circuits": (
                "Set the A and Z endpoints, then add intermediate ports to the ordered route."
            ),
        }[resource]
        route_html = ""
        if resource == "circuits" and record_id:
            steps = self.route(record_id)

            def step(label: str, detail: str, controls: str = "") -> str:
                return (
                    '<li class="route-step"><span class="route-dot"></span>'
                    f"<div><strong>{escape(label)}</strong><span>{escape(detail)}</span></div>"
                    f'<div class="route-controls">{controls}</div></li>'
                )

            ports = {row["source_id"]: row["name"] for row in self.rows("ports")}
            route_html = step("A end", ports.get(current["port_a_id"], current["port_a_id"]))
            for index, item in enumerate(steps):
                controls = "".join(
                    '<form method="post" action="/admin/platform-route">'
                    f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
                    f'<input type="hidden" name="circuit_id" value="{escape(record_id)}">'
                    f'<input type="hidden" name="item_id" value="{escape(item["source_id"])}">'
                    f'<input type="hidden" name="action" value="{action}">'
                    f'<button type="submit" aria-label="{escape(title)}">{symbol}</button></form>'
                    for action, title, symbol in (
                        *([("up", "Move step up", "↑")] if index else []),
                        *([("down", "Move step down", "↓")] if index < len(steps) - 1 else []),
                        ("remove", "Remove step", "×"),
                    )
                )
                route_html += step(
                    f"Step {index + 1}",
                    f"{item['site']} / {item['device']} / {item['port']}",
                    controls,
                )
            route_html += step("Z end", ports.get(current["port_z_id"], current["port_z_id"]))
            options = '<option value="">Choose an intermediate port</option>' + "".join(
                f'<option value="{escape(row["source_id"])}">{escape(row["name"])}</option>'
                for row in self.rows("ports")
                if row["source_id"] not in {current["port_a_id"], current["port_z_id"]}
                and row["source_id"] not in {item["item_source_id"] for item in steps}
            )
            route_html = (
                '<section class="managed-route"><div class="managed-section-head">'
                '<div><p class="managed-eyebrow">Circuit builder</p><h3>Ordered route</h3>'
                "<p>Trace the circuit from A end to Z end. "
                "Add the ports it passes through in order.</p>"
                '</div></div><ol class="route-list">' + route_html + "</ol>"
                '<form class="route-add" method="post" action="/admin/platform-route">'
                f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
                f'<input type="hidden" name="circuit_id" value="{escape(record_id)}">'
                '<input type="hidden" name="action" value="add">'
                f'<label>Add route port<select name="port_id" required>{options}</select></label>'
                '<button type="submit">Add to route</button></form></section>'
            )
        return (
            '<div class="managed-intro"><p class="managed-eyebrow">Main platform / Inventory</p>'
            f"<h2>{escape(LABELS[resource])}</h2><p>{escape(guidance)}</p></div>"
            + tabs
            + '<div class="managed-grid"><section class="managed-list">'
            + f'<div class="managed-section-head"><h3>{escape(LABELS[resource])}</h3>'
            f'<a href="/admin/manage?resource={resource}">'
            f'+ New {escape(SINGULAR[resource])}</a></div>'
            '<div class="scroll"><table><thead><tr>'
            "<th>Name</th></tr></thead><tbody>"
            + listing
            + "</tbody></table></div></section>"
            + '<section class="managed-form">'
            + '<p class="managed-eyebrow">Record details</p>'
            + f"<h3>{'Edit' if record_id else 'Add'} {SINGULAR[resource].title()}</h3>"
            '<form method="post" action="/admin/platform-save">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<input type="hidden" name="resource" value="{resource}">'
            f'<input type="hidden" name="record_id" value="{escape(record_id)}">'
            + '<div class="managed-fields">'
            + inputs
            + "</div>"
            f'<button type="submit">'
            f'{"Save changes" if record_id else "Create " + SINGULAR[resource]}</button>'
            "</form></section></div>" + route_html
        )

    @staticmethod
    def _resource(resource: str) -> None:
        if resource not in FIELDS:
            raise ValueError("Unknown inventory type")
