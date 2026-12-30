"""Opt-in editing for an OCP-owned SQLite inventory database."""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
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
    "service_orders": (
        ("company_id", "Customer company", "companies"),
        ("service_id", "Service", "services"),
        ("description", "Description", None),
        ("note", "Internal note", None),
        ("open_date", "Open date", None),
        ("projected_delivery", "Projected delivery", None),
        ("status", "Status", None),
    ),
    "circuits": (
        ("name", "Circuit name", None),
        ("service_order_id", "Service order", "service_orders"),
        ("port_a_id", "A-end port", "ports"),
        ("port_z_id", "Z-end port", "ports"),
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
    "service_orders": "Service Orders",
    "circuits": "Circuits",
}
SINGULAR = {
    "companies": "company",
    "locations": "site",
    "racks": "rack",
    "devices": "device",
    "ports": "port",
    "services": "service",
    "service_orders": "service order",
    "circuits": "circuit",
}
REQUIRED = {
    "companies": {"name"},
    "locations": {"address1"},
    "racks": {"name", "location_id"},
    "devices": {"name", "rack_id"},
    "ports": {"name", "device_id"},
    "services": {"name", "type", "bandwidth"},
    "service_orders": {"company_id"},
    "circuits": {"name", "service_order_id"},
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
            self._upgrade_schema()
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

    def _upgrade_schema(self) -> None:
        with sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True) as db:
            db.row_factory = sqlite3.Row
            marker = db.execute("SELECT schema_version FROM ocp_managed_inventory").fetchone()
            if marker is None or marker[0] != 1:
                raise ValueError("This database is not an OCP-managed inventory")
            columns = {row["name"]: row for row in db.execute("PRAGMA table_info(circuit_layouts)")}
            if not {"source_id", "port_a_id", "port_z_id", "name"} <= columns.keys():
                raise ValueError("Managed inventory schema is incomplete")
            if columns["port_a_id"]["notnull"] or columns["port_z_id"]["notnull"]:
                db.execute("PRAGMA foreign_keys = OFF")
                with db:
                    db.execute(
                        "CREATE TABLE circuit_layouts_upgrade ("
                        "source_id TEXT PRIMARY KEY, port_a_id TEXT REFERENCES ports(source_id), "
                        "port_z_id TEXT REFERENCES ports(source_id), name TEXT)"
                    )
                    db.execute(
                        "INSERT INTO circuit_layouts_upgrade "
                        "SELECT source_id,port_a_id,port_z_id,name FROM circuit_layouts"
                    )
                    db.execute("DROP TABLE circuit_layouts")
                    db.execute("ALTER TABLE circuit_layouts_upgrade RENAME TO circuit_layouts")
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise ValueError("Managed inventory has broken references")
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS service_orders ("
                    "source_id TEXT PRIMARY KEY, order_number INTEGER NOT NULL UNIQUE, "
                    "company_id TEXT NOT NULL REFERENCES companies(source_id), "
                    "service_id TEXT REFERENCES services(source_id), description TEXT, note TEXT, "
                    "open_date TEXT NOT NULL, projected_delivery TEXT, "
                    "status TEXT NOT NULL DEFAULT 'Open' "
                    "CHECK (status IN ('Open','Delivered','Closed','Cancelled')))"
                )
                circuit_columns = {row["name"] for row in db.execute("PRAGMA table_info(circuits)")}
                if "service_order_id" not in circuit_columns:
                    db.execute(
                        "ALTER TABLE circuits ADD COLUMN service_order_id TEXT "
                        "REFERENCES service_orders(source_id)"
                    )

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
            if resource == "service_orders":
                return db.execute(
                    "SELECT so.source_id, 'SO-' || so.order_number || ' / ' || "
                    "co.name || ' / ' || COALESCE(so.description, '') AS name "
                    "FROM service_orders so JOIN companies co ON co.source_id=so.company_id "
                    "ORDER BY so.order_number DESC LIMIT 200"
                ).fetchall()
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
        if (
            resource == "circuits"
            and cleaned["port_a_id"]
            and cleaned["port_a_id"] == cleaned["port_z_id"]
        ):
            raise ValueError("A-end and Z-end ports must differ")
        identifier = record_id or str(uuid.uuid4())
        columns = [name for name in cleaned if name not in {"port_a_id", "port_z_id"}]
        try:
            with self.connect() as db:
                if resource == "service_orders":
                    cleaned["open_date"] = cleaned["open_date"] or date.today().isoformat()
                    cleaned["status"] = cleaned["status"] or "Open"
                    if cleaned["status"] not in {"Open", "Delivered", "Closed", "Cancelled"}:
                        raise ValueError("Choose a valid service order status")
                    for field in ("open_date", "projected_delivery"):
                        if cleaned[field]:
                            try:
                                date.fromisoformat(cleaned[field])
                            except ValueError as exc:
                                raise ValueError(
                                    f"Enter a valid {field.replace('_', ' ')}"
                                ) from exc
                if resource == "circuits":
                    order = db.execute(
                        "SELECT company_id,service_id FROM service_orders WHERE source_id=?",
                        (cleaned["service_order_id"],),
                    ).fetchone()
                    if order is None:
                        raise ValueError("Choose an existing service order")
                    cleaned["billing_company_id"] = order["company_id"]
                    if not cleaned["service_id"]:
                        cleaned["service_id"] = order["service_id"] or ""
                    columns.append("billing_company_id")
                if record_id:
                    old = self.record(resource, record_id)
                    if resource == "circuits":
                        middle_ports = {
                            row[0]
                            for row in db.execute(
                                "SELECT item_source_id FROM circuit_layout_items "
                                "WHERE circuit_layout_id=?",
                                (old["circuit_layout_id"],),
                            )
                        }
                        if {cleaned["port_a_id"], cleaned["port_z_id"]} & middle_ports:
                            raise ValueError(
                                "An endpoint cannot also be an intermediate route port"
                            )
                        db.execute(
                            "UPDATE circuit_layouts SET port_a_id=?, port_z_id=? WHERE source_id=?",
                            (
                                cleaned["port_a_id"] or None,
                                cleaned["port_z_id"] or None,
                                old["circuit_layout_id"],
                            ),
                        )
                    db.execute(
                        f"UPDATE {resource} SET "
                        + ", ".join(f"{column}=?" for column in columns)
                        + " WHERE source_id=?",
                        (*[cleaned[column] or None for column in columns], record_id),
                    )
                else:
                    if resource == "service_orders":
                        cleaned["order_number"] = db.execute(
                            "SELECT COALESCE(MAX(order_number),0)+1 FROM service_orders"
                        ).fetchone()[0]
                        columns.append("order_number")
                    if resource == "circuits":
                        layout_id = str(uuid.uuid4())
                        db.execute(
                            "INSERT INTO circuit_layouts "
                            "(source_id, port_a_id, port_z_id) VALUES (?, ?, ?)",
                            (
                                layout_id,
                                cleaned["port_a_id"] or None,
                                cleaned["port_z_id"] or None,
                            ),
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

    def page(self, resource: str, csrf: str, record_id: str = "", order_id: str = "") -> str:
        self._resource(resource)
        current = self.record(resource, record_id) if record_id else {}
        if resource == "circuits" and not record_id and order_id:
            order = self.record("service_orders", order_id)
            current = {
                "service_order_id": order_id,
                "service_id": order["service_id"],
            }
        base = "/admin/orders" if resource == "service_orders" else "/admin/manage"

        def tab_url(kind: str) -> str:
            return "/admin/orders" if kind == "service_orders" else f"/admin/manage?resource={kind}"

        tabs = (
            '<nav class="inventory-tabs" aria-label="Manage inventory">'
            + "".join(
                f'<a href="{tab_url(kind)}"'
                + (' aria-current="page"' if kind == resource else "")
                + f">{label}</a>"
                for kind, label in LABELS.items()
            )
            + "</nav>"
        )
        items = self.rows(resource)
        listing = (
            "".join(
                f'<tr><td><a href="{base}?'
                + escape(
                    urlencode(
                        {"id": row["source_id"]}
                        if resource == "service_orders"
                        else {"resource": resource, "id": row["source_id"]}
                    )
                )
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
                if resource == "service_orders" and name == "status":
                    choices = "".join(
                        f'<option value="{status}"'
                        + (" selected" if (current.get(name) or "Open") == status else "")
                        + f">{status}</option>"
                        for status in ("Open", "Delivered", "Closed", "Cancelled")
                    )
                    inputs += (
                        f'<label class="managed-field">{escape(label)}'
                        f'<select name="{name}">{choices}</select></label>'
                    )
                else:
                    input_type = (
                        "date"
                        if resource == "service_orders"
                        and name in {"open_date", "projected_delivery"}
                        else "text"
                    )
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
            "service_orders": (
                "Start with the customer and service. Create circuits from the saved order."
            ),
            "circuits": (
                "Choose a service order and save the circuit. Assign endpoint ports when known."
            ),
        }[resource]
        route_html = ""
        if resource == "service_orders" and record_id:
            with self.connect() as db:
                linked = db.execute(
                    "SELECT source_id,name FROM circuits WHERE service_order_id=? ORDER BY name",
                    (record_id,),
                ).fetchall()
            links = (
                "".join(
                    '<li><a href="/admin/manage?'
                    + escape(urlencode({"resource": "circuits", "id": row["source_id"]}))
                    + '">'
                    + escape(row["name"])
                    + "</a></li>"
                    for row in linked
                )
                or "<li>No circuits on this order yet.</li>"
            )
            route_html = (
                '<section class="managed-route"><p class="managed-eyebrow">Fulfillment</p>'
                f"<h3>SO-{escape(current['order_number'])} circuits</h3>"
                f'<ul>{links}</ul><a class="managed-create-link" href="/admin/manage?'
                + escape(urlencode({"resource": "circuits", "order_id": record_id}))
                + '">+ Create circuit for this order</a></section>'
            )
        if resource == "circuits" and record_id:
            steps = self.route(record_id)

            def step(label: str, detail: str, controls: str = "") -> str:
                return (
                    '<li class="route-step"><span class="route-dot"></span>'
                    f"<div><strong>{escape(label)}</strong><span>{escape(detail)}</span></div>"
                    f'<div class="route-controls">{controls}</div></li>'
                )

            ports = {row["source_id"]: row["name"] for row in self.rows("ports")}
            route_html = step("A end", ports.get(current["port_a_id"], "To be assigned"))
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
            route_html += step("Z end", ports.get(current["port_z_id"], "To be assigned"))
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
            f'<a href="{base}{"" if resource == "service_orders" else "?resource=" + resource}">'
            f"+ New {escape(SINGULAR[resource])}</a></div>"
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
            f"{'Save changes' if record_id else 'Create ' + SINGULAR[resource]}</button>"
            "</form></section></div>" + route_html
        )

    @staticmethod
    def _resource(resource: str) -> None:
        if resource not in FIELDS:
            raise ValueError("Unknown inventory type")
