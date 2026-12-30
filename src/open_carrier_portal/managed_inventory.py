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
        ("city", "City", None), ("state", "State / region", None),
        ("postal_code", "Postal code", None),
    ),
    "racks": (
        ("name", "Rack name", None), ("location_id", "Site", "locations"),
        ("company_id", "Company", "companies"), ("site_code", "Site code", None),
    ),
    "devices": (
        ("name", "Device name", None), ("rack_id", "Rack", "racks"),
        ("company_id", "Company", "companies"), ("type", "Device type", None),
        ("management_ip", "Management IP", None),
    ),
    "ports": (
        ("name", "Port name", None), ("device_id", "Device", "devices"),
        ("connector_type", "Connector type", None), ("vlan", "VLAN", None),
    ),
    "services": (
        ("name", "Service name", None), ("type", "Service type", None),
        ("bandwidth", "Bandwidth", None),
    ),
    "circuits": (
        ("name", "Circuit name", None), ("port_a_id", "A-end port", "ports"),
        ("port_z_id", "Z-end port", "ports"),
        ("billing_company_id", "Billing company", "companies"),
        ("service_id", "Service", "services"),
        ("description", "Description", None),
    ),
}
LABELS = {
    "companies": "Companies", "locations": "Sites", "racks": "Racks",
    "devices": "Devices", "ports": "Ports", "services": "Services",
    "circuits": "Circuits",
}
SINGULAR = {
    "companies": "company", "locations": "site", "racks": "rack",
    "devices": "device", "ports": "port", "services": "service",
    "circuits": "circuit",
}
REQUIRED = {
    "companies": {"name"}, "locations": {"address1"},
    "racks": {"name", "location_id"}, "devices": {"name", "rack_id"},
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
                version = db.execute(
                    "SELECT schema_version FROM ocp_managed_inventory"
                ).fetchone()
                if version is None or version[0] != 1:
                    raise ValueError("This database is not an OCP-managed inventory")
                for resource, fields in FIELDS.items():
                    columns = {
                        row["name"] for row in db.execute(f"PRAGMA table_info({resource})")
                    }
                    expected = {"source_id"} | {
                        name for name, _, _ in fields
                        if name not in {"port_a_id", "port_z_id"}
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
            if resource == "locations":
                return db.execute(
                    "SELECT source_id, address1 AS name FROM locations "
                    "ORDER BY address1 LIMIT 200"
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
                    "WHERE c.source_id = ?", (record_id,),
                ).fetchone()
            else:
                row = db.execute(
                    f"SELECT * FROM {resource} WHERE source_id = ?", (record_id,),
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
                        db.execute(
                            "UPDATE circuit_layouts SET port_a_id=?, port_z_id=? "
                            "WHERE source_id=?",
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
                        f"INSERT INTO {resource} (source_id, " + ", ".join(columns)
                        + ") VALUES (" + ", ".join("?" for _ in range(len(columns) + 1))
                        + ")",
                        (identifier, *[cleaned[column] or None for column in columns]),
                    )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Choose records that exist and complete required fields") from exc
        return identifier

    def page(self, resource: str, csrf: str, record_id: str = "") -> str:
        self._resource(resource)
        current = self.record(resource, record_id) if record_id else {}
        tabs = '<nav class="inventory-tabs" aria-label="Manage inventory">' + "".join(
            f'<a href="/admin/manage?resource={kind}"'
            + (' aria-current="page"' if kind == resource else '')
            + f'>{label}</a>' for kind, label in LABELS.items()
        ) + "</nav>"
        items = self.rows(resource)
        listing = "".join(
            '<tr><td><a href="/admin/manage?'
            + escape(urlencode({"resource": resource, "id": row["source_id"]}))
            + '">' + escape(row["name"]) + '</a></td></tr>' for row in items
        ) or '<tr><td>No records yet.</td></tr>'
        inputs = ""
        for name, label, related in FIELDS[resource]:
            value = escape(current.get(name, ""))
            required = " required" if name in REQUIRED[resource] else ""
            if related:
                options = '<option value="">Choose ' + escape(label.lower()) + '</option>'
                for row in self.rows(related):
                    selected = " selected" if row["source_id"] == current.get(name) else ""
                    options += (
                        f'<option value="{escape(row["source_id"])}"{selected}>'
                        f'{escape(row["name"])}</option>'
                    )
                inputs += f'<label>{escape(label)}<select name="{name}"{required}>'
                inputs += options + '</select></label>'
            else:
                inputs += (
                    f'<label>{escape(label)}<input name="{name}" value="{value}" '
                    f'maxlength="500"{required}></label>'
                )
        return (
            '<p>Manage this instance’s own inventory. Add sites before racks, racks before '
            'devices, and devices and ports before circuits.</p>' + tabs
            + '<div class="managed-grid"><section class="managed-list">'
            + f'<h3>{escape(LABELS[resource])}</h3><div class="scroll"><table><thead><tr>'
            '<th>Name</th></tr></thead><tbody>' + listing + '</tbody></table></div></section>'
            + '<section class="managed-form">'
            + f'<h3>{"Edit" if record_id else "Add"} {SINGULAR[resource].title()}</h3>'
            '<form method="post" action="/admin/platform-save">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            f'<input type="hidden" name="resource" value="{resource}">'
            f'<input type="hidden" name="record_id" value="{escape(record_id)}">'
            + inputs + f'<button type="submit">{"Save changes" if record_id else "Create"}</button>'
            '</form></section></div>'
        )

    @staticmethod
    def _resource(resource: str) -> None:
        if resource not in FIELDS:
            raise ValueError("Unknown inventory type")
