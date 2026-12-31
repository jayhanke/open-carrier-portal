"""Opt-in editing for an OCP-owned SQLite inventory database."""

from __future__ import annotations

import json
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
        ("active", "Status", None),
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
DETAIL_RESOURCES = {"locations", "racks", "devices", "ports"}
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
                db.execute(
                    "CREATE TABLE IF NOT EXISTS circuit_port_links ("
                    "circuit_id TEXT NOT NULL REFERENCES circuits(source_id) ON DELETE CASCADE, "
                    "port_id TEXT NOT NULL REFERENCES ports(source_id), "
                    "link_type TEXT NOT NULL "
                    "CHECK (link_type IN ('endpoint','route_port','patch','pseudowire')), "
                    "PRIMARY KEY (circuit_id,port_id,link_type))"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_circuit_port_links_port "
                    "ON circuit_port_links(port_id)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS circuit_patch_links ("
                    "circuit_id TEXT NOT NULL REFERENCES circuits(source_id) ON DELETE CASCADE, "
                    "port_id TEXT NOT NULL REFERENCES ports(source_id), "
                    "patch_id TEXT NOT NULL, patch_type TEXT, remote_ports TEXT, "
                    "PRIMARY KEY (circuit_id,port_id,patch_id))"
                )
                db.execute(
                    "CREATE INDEX IF NOT EXISTS idx_circuit_patch_links_port "
                    "ON circuit_patch_links(port_id)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS route_drafts ("
                    "circuit_id TEXT PRIMARY KEY REFERENCES circuits(source_id) ON DELETE CASCADE,"
                    "items TEXT NOT NULL)"
                )
                db.execute("""CREATE TABLE IF NOT EXISTS route_connections (
    layout_id TEXT NOT NULL REFERENCES circuit_layouts(source_id) ON DELETE CASCADE,
    position INTEGER NOT NULL, source_id TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('Patch','PW')),
    a TEXT NOT NULL REFERENCES ports(source_id), b TEXT NOT NULL REFERENCES ports(source_id),
    pwid TEXT NOT NULL, PRIMARY KEY(layout_id,position)
);""")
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
                if "active" not in circuit_columns:
                    db.execute(
                        "ALTER TABLE circuits ADD COLUMN active INTEGER NOT NULL DEFAULT 1 "
                        "CHECK (active IN (0, 1))"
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
                    "ORDER BY so.order_number DESC"
                ).fetchall()
            if resource == "ports":
                return db.execute(
                    "SELECT p.source_id, d.name || ' / ' || p.name AS name "
                    "FROM ports p JOIN devices d ON d.source_id=p.device_id "
                    "ORDER BY d.name, p.name"
                ).fetchall()
            if resource == "devices":
                return db.execute(
                    "SELECT d.source_id, l.address1 || ' / ' || d.name AS name "
                    "FROM devices d JOIN racks r ON r.source_id=d.rack_id "
                    "JOIN locations l ON l.source_id=r.location_id "
                    "ORDER BY l.address1, d.name"
                ).fetchall()
            if resource == "locations":
                return db.execute(
                    "SELECT source_id, address1 AS name FROM locations ORDER BY address1"
                ).fetchall()
            return db.execute(f"SELECT source_id, name FROM {resource} ORDER BY name").fetchall()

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
                    cleaned["active"] = cleaned["active"] or "1"
                    if cleaned["active"] not in {"0", "1"}:
                        raise ValueError("Choose a valid circuit status")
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
                        if (cleaned["port_a_id"], cleaned["port_z_id"]) != (old["port_a_id"], old["port_z_id"]) and (
                            db.execute("SELECT 1 FROM route_drafts WHERE circuit_id=?", (record_id,)).fetchone()
                            or db.execute("SELECT 1 FROM route_connections WHERE layout_id=?", (old["circuit_layout_id"],)).fetchone()
                        ):
                            raise ValueError("Change endpoints in the builder draft")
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

    def _path(self, db, circuit, draft=None):
        data = json.loads(draft[0]) if draft else None
        if isinstance(data, dict):
            return data["queue"]
        layout = circuit["circuit_layout_id"]
        middle = data if data is not None else [dict(r) for r in db.execute(
            "SELECT source_id,item_source_id FROM circuit_layout_items "
            "WHERE circuit_layout_id=? ORDER BY position", (layout,)
        )]
        for side, index in (("a", 0), ("z", len(middle) + 1)):
            port = circuit[f"port_{side}_id"]
            if port:
                middle.insert(index, {"source_id": side, "item_source_id": port})
        for row in db.execute("SELECT * FROM route_connections WHERE layout_id=? ORDER BY position",
                              (layout,)):
            middle.insert(row["position"], dict(row))
        return middle

    def route_action(self, circuit_id, action, port_id="", item_id="", other="", pwid="", order=""):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            circuit = self.record("circuits", circuit_id)
            layout = circuit["circuit_layout_id"]
            draft = db.execute("SELECT items FROM route_drafts WHERE circuit_id=?",
                               (circuit_id,)).fetchone()
            if not draft and action != "start":
                raise ValueError("Start a draft before editing the path")
            items = self._path(db, circuit, draft)
            ids = [r["source_id"] for r in items]

            def port(value):
                if not db.execute("SELECT 1 FROM ports WHERE source_id=?", (value,)).fetchone():
                    raise ValueError("Choose an existing port")
                return {"source_id": str(uuid.uuid4()), "item_source_id": value}

            if action == "commit":
                values = [r.get("item_source_id") for r in items]
                if len(values) < 2 or not values[0] or not values[-1]:
                    raise ValueError("Start and end the queue with two distinct ports")
                for i, row in enumerate(items):
                    if row.get("kind"):
                        if values[i-1] != row["a"] or values[i+1] != row["b"]:
                            raise ValueError("Place each connection immediately between its A and B ports")
                    else:
                        port(values[i])
                db.execute("DELETE FROM route_connections WHERE layout_id=?", (layout,))
                db.execute("DELETE FROM circuit_layout_items WHERE circuit_layout_id=?", (layout,))
                db.execute("UPDATE circuit_layouts SET port_a_id=?,port_z_id=? WHERE source_id=?",
                           (values[0], values[-1], layout))
                for i, row in enumerate(items[1:-1], 1):
                    if row.get("kind"):
                        db.execute("INSERT INTO route_connections VALUES (?,?,?,?,?,?,?)",
                                   (layout, i, row["source_id"], row["kind"], row["a"], row["b"], row["pwid"]))
                    else:
                        db.execute("INSERT INTO circuit_layout_items VALUES (?,?,?,'Port',?)",
                                   (str(uuid.uuid4()) if row["source_id"] in {"a", "z"} else row["source_id"], layout, i, values[i]))
                db.execute("DELETE FROM circuit_port_links WHERE circuit_id=? AND link_type='endpoint'",
                           (circuit_id,))
            if action in {"commit", "discard"}:
                db.execute("DELETE FROM route_drafts WHERE circuit_id=?", (circuit_id,))
                return
            if action == "start":
                pass
            elif action == "reorder":
                keys = order.split(",")
                if sorted(keys) != sorted(ids):
                    raise ValueError("Queue changed. Reload the draft")
                by_id = dict(zip(ids, items))
                items = [by_id[k] for k in keys]
            elif action == "add":
                items.insert(-1 if len(items) >= 2 else len(items), port(port_id))
            elif action == "ends":
                first, last = port(port_id), port(other)
                if items and (items[0].get("kind") or items[-1].get("kind")):
                    raise ValueError("Move connections between ports first")
                items = [first, *items[1:-1], last]
                for i, row in enumerate(items):
                    if row.get("kind") and i == 1:
                        row["a"] = port_id
                    if row.get("kind") and i == len(items)-2:
                        row["b"] = other
            elif action in {"Patch", "PW", "replace"}:
                left, right = port(port_id), port(other)
                if port_id == other:
                    raise ValueError("Choose distinct connection ports")
                if action == "replace":
                    if item_id not in ids or not items[ids.index(item_id)].get("kind"):
                        raise ValueError("Choose a connection")
                    i = ids.index(item_id)
                    action = items[i]["kind"]
                    if i == 0 or i+1 >= len(items) or any(items[j].get("kind") for j in (i-1,i+1)):
                        raise ValueError("Restore adjacent ports before replacing this connection")
                    items[i-1:i+2] = [left, right]
                    if i >= 2 and items[i-2].get("kind"):
                        items[i-2]["b"] = port_id
                    if i+1 < len(items) and items[i+1].get("kind"):
                        items[i+1]["a"] = other
                if action == "PW" and (not pwid or len(pwid)>120):
                    raise ValueError("Enter a pseudowire ID of up to 120 characters")
                values = [r.get("item_source_id") for r in items]
                if port_id not in values:
                    if other in values:
                        items.insert(values.index(other), left)
                    else:
                        items.append(left)
                i = next(i for i,r in enumerate(items) if r.get("item_source_id")==port_id)
                if other not in values:
                    items.insert(i+1, right)
                if i+1 >= len(items) or items[i+1].get("item_source_id") != other:
                    raise ValueError("Choose consecutive ports in queue order")
                items.insert(i+1, dict(source_id=str(uuid.uuid4()),kind=action,a=port_id,b=other,
                                       pwid=pwid if action=="PW" else ""))
            elif item_id in ids:
                index = ids.index(item_id)
                if action == "remove":
                    items.pop(index)
                elif action in {"up", "down"}:
                    target = index + (1 if action == "down" else -1)
                    if 0 <= target < len(items):
                        items[index], items[target] = items[target], items[index]
                else:
                    raise ValueError("Unknown route action")
            else:
                raise ValueError("Route step not found")
            ports = [r["item_source_id"] for r in items if not r.get("kind")]
            if len(ports) != len(set(ports)):
                raise ValueError("This port is already in the route")
            db.execute("INSERT OR REPLACE INTO route_drafts VALUES (?,?)",
                       (circuit_id, json.dumps({"queue": items})))

    @staticmethod
    def detail_url(resource: str, record_id: str) -> str:
        return "/admin/manage?" + urlencode(
            {"resource": resource, "id": record_id, "view": "detail"}
        )

    def related_circuits(self, device_id: str) -> dict[str, list[dict[str, str]]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT DISTINCT refs.port_id,c.source_id AS circuit_id,"
                "c.name AS circuit_name,c.description,c.active,co.name AS billing_company "
                "FROM (SELECT p.source_id AS port_id,c.source_id AS circuit_id "
                "FROM ports p JOIN circuit_layouts l "
                "ON l.port_a_id=p.source_id OR l.port_z_id=p.source_id "
                "JOIN circuits c ON c.circuit_layout_id=l.source_id WHERE p.device_id=? "
                "UNION SELECT p.source_id,c.source_id FROM ports p "
                "JOIN circuit_layout_items i ON i.item_source_id=p.source_id "
                "JOIN circuits c ON c.circuit_layout_id=i.circuit_layout_id "
                "WHERE p.device_id=? UNION SELECT p.source_id,l.circuit_id "
                "FROM ports p JOIN circuit_port_links l ON l.port_id=p.source_id "
                "WHERE p.device_id=?) AS refs "
                "JOIN circuits c ON c.source_id=refs.circuit_id "
                "LEFT JOIN companies co ON co.source_id=c.billing_company_id "
                "ORDER BY refs.port_id,c.name",
                (device_id, device_id, device_id),
            ).fetchall()
        result: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            result.setdefault(row["port_id"], []).append(dict(row))
        return result

    def related_patches(self, device_id: str) -> dict[tuple[str, str], list[dict[str, str]]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT l.port_id,l.circuit_id,l.patch_id,l.patch_type,l.remote_ports "
                "FROM circuit_patch_links l JOIN ports p ON p.source_id=l.port_id "
                "WHERE p.device_id=? ORDER BY l.patch_id", (device_id,)
            ).fetchall()
        result: dict[tuple[str, str], list[dict[str, str]]] = {}
        for row in rows:
            result.setdefault((row["port_id"], row["circuit_id"]), []).append(dict(row))
        return result

    def detail_page(self, resource: str, record_id: str) -> str:
        if resource not in DETAIL_RESOURCES:
            raise ValueError("No detail page for this inventory type")
        current = self.record(resource, record_id)

        def link(kind: str, identifier: str, label: str) -> str:
            return f'<a href="{escape(self.detail_url(kind, identifier))}">{escape(label)}</a>'

        def row(*cells: str) -> str:
            return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"

        def section(title: str, columns: tuple[str, ...], rows: list[str], action: str = "") -> str:
            heading = "".join(f"<th>{escape(column)}</th>" for column in columns)
            body = "".join(rows) or (
                f'<tr><td colspan="{len(columns)}">No {escape(title.lower())} yet.</td></tr>'
            )
            return (
                '<section class="managed-detail-section">'
                f'<div class="managed-detail-section-head"><h3>{escape(title)}</h3>{action}</div>'
                f'<div class="scroll"><table><thead><tr>{heading}</tr></thead>'
                f"<tbody>{body}</tbody></table></div></section>"
            )

        def add_link(kind: str, parent: str, label: str) -> str:
            return (
                '<a class="managed-create-link" href="/admin/manage?'
                + escape(urlencode({"resource": kind, "parent_id": parent}))
                + f'">+ {escape(label)}</a>'
            )

        with self.connect() as db:
            if resource == "locations":
                site = current
                rack_rows = db.execute(
                    "SELECT r.source_id,r.name,r.site_code,c.name AS owner,"
                    "COUNT(d.source_id) AS device_count FROM racks r "
                    "LEFT JOIN companies c ON c.source_id=r.company_id "
                    "LEFT JOIN devices d ON d.rack_id=r.source_id "
                    "WHERE r.location_id=? GROUP BY r.source_id ORDER BY r.name",
                    (record_id,),
                ).fetchall()
                children = section(
                    "Racks",
                    ("Rack", "Owner", "Site code", "Devices"),
                    [
                        row(
                            link("racks", rack["source_id"], rack["name"]),
                            escape(rack["owner"] or "—"),
                            escape(rack["site_code"] or "—"),
                            str(rack["device_count"]),
                        )
                        for rack in rack_rows
                    ],
                    add_link("racks", record_id, "Add rack"),
                )
                title = site["address1"] or "Site"
                subtitle = ", ".join(filter(None, (site["city"], site["state"])))
                crumbs = '<a href="/admin/manage?resource=locations">Sites</a> / ' + escape(title)
                facts = [
                    ("Address", " ".join(filter(None, (site["address1"], site["address2"])))),
                    ("City", site["city"]),
                    ("State", site["state"]),
                    ("Postal code", site["postal_code"]),
                    ("Floor", site["floor"]),
                    ("Suite", site["suite"]),
                    ("Racks", str(len(rack_rows))),
                ]
            else:
                rack_id = (
                    record_id
                    if resource == "racks"
                    else (current["rack_id"] if resource == "devices" else "")
                )
                if resource == "ports":
                    device = self.record("devices", current["device_id"])
                    rack_id = device["rack_id"]
                rack = self.record("racks", rack_id)
                site = self.record("locations", rack["location_id"])
                site_link = link("locations", rack["location_id"], site["address1"] or "Site")
                rack_link = link("racks", rack_id, rack["name"])
                crumbs = (
                    '<a href="/admin/manage?resource=locations">Sites</a> / '
                    + site_link
                    + " / "
                    + rack_link
                )
                if resource == "racks":
                    devices = db.execute(
                        "SELECT d.source_id,d.name,d.type,c.name AS owner,"
                        "COUNT(p.source_id) AS port_count FROM devices d "
                        "LEFT JOIN companies c ON c.source_id=d.company_id "
                        "LEFT JOIN ports p ON p.device_id=d.source_id "
                        "WHERE d.rack_id=? GROUP BY d.source_id ORDER BY d.name",
                        (record_id,),
                    ).fetchall()
                    children = section(
                        "Devices",
                        ("Device", "Type", "Owner", "Ports"),
                        [
                            row(
                                link("devices", device["source_id"], device["name"]),
                                escape(device["type"] or "—"),
                                escape(device["owner"] or "—"),
                                str(device["port_count"]),
                            )
                            for device in devices
                        ],
                        add_link("devices", record_id, "Add device"),
                    )
                    owner = db.execute(
                        "SELECT name FROM companies WHERE source_id=?", (rack["company_id"],)
                    ).fetchone()
                    title, subtitle = rack["name"], site["address1"]
                    crumbs += " / " + escape(title)
                    facts = [
                        ("Site", site["address1"]),
                        ("Owner", owner[0] if owner else ""),
                        ("Site code", rack["site_code"]),
                        ("Devices", str(len(devices))),
                    ]
                else:
                    device_id = record_id if resource == "devices" else current["device_id"]
                    device = self.record("devices", device_id)
                    device_link = link("devices", device_id, device["name"])
                    circuits = self.related_circuits(device_id)
                    patches = self.related_patches(device_id)
                    ports = db.execute(
                        "SELECT source_id,name,connector_type,vlan FROM ports "
                        "WHERE device_id=? ORDER BY name",
                        (device_id,),
                    ).fetchall()

                    def patch_info(port_id: str, circuit_id: str) -> str:
                        matches = patches.get((port_id, circuit_id), [])
                        return "<br>".join(
                            escape("Patch " + item["patch_id"])
                            + (" · " + escape(item["remote_ports"])
                               if item["remote_ports"] else "")
                            for item in matches
                        ) or "—"

                    def circuit_row(item: dict[str, str]) -> str:
                        url = "/admin/manage?" + urlencode(
                            {"resource": "circuits", "id": item["circuit_id"]}
                        )
                        return row(
                            f'<a href="{escape(url)}">{escape(item["circuit_name"])}</a>',
                            escape(item["billing_company"] or "—"),
                            "Active" if item["active"] else "Inactive",
                        )

                    if resource == "devices":
                        children = section(
                            "Ports",
                            ("Port", "Circuit", "Description", "Patch"),
                            [
                                row(
                                    link("ports", port["source_id"], port["name"]),
                                    (f'<a href="/admin/manage?{escape(urlencode({"resource": "circuits", "id": item["circuit_id"]}))}">'
                                     + escape(item["circuit_name"]) + "</a>"
                                     if item else "—"),
                                    escape(item["description"] or "—") if item else "—",
                                    patch_info(port["source_id"], item["circuit_id"])
                                    if item else "—",
                                )
                                for port in ports
                                for item in (circuits.get(port["source_id"]) or [None])
                            ],
                            add_link("ports", device_id, "Add port"),
                        )
                        distinct = {
                            item["circuit_id"]: item
                            for matches in circuits.values()
                            for item in matches
                        }
                        children += section(
                            "Circuits",
                            ("Circuit", "Customer", "Status"),
                            [
                                circuit_row(item)
                                for item in sorted(
                                    distinct.values(), key=lambda item: item["circuit_name"]
                                )
                            ],
                        )
                        owner = db.execute(
                            "SELECT name FROM companies WHERE source_id=?",
                            (device["company_id"],),
                        ).fetchone()
                        title, subtitle = device["name"], rack["name"] + " / " + site["address1"]
                        crumbs += " / " + escape(title)
                        facts = [
                            ("Type", device["type"]),
                            ("Owner", owner[0] if owner else ""),
                            ("Management IP", device["management_ip"]),
                            ("Rack", rack["name"]),
                            ("Site", site["address1"]),
                            ("Ports", str(len(ports))),
                            ("Circuits", str(len(distinct))),
                        ]
                    else:
                        title, subtitle = current["name"], device["name"]
                        crumbs += " / " + device_link + " / " + escape(title)
                        children = section(
                            "Circuits",
                            ("Circuit", "Customer", "Status"),
                            [circuit_row(item) for item in circuits.get(record_id, [])],
                        )
                        facts = [
                            ("Device", device["name"]),
                            ("Connector", current["connector_type"]),
                            ("VLAN", current["vlan"]),
                        ]
        summary = "".join(
            f"<div><dt>{escape(label)}</dt><dd>{escape(value or '—')}</dd></div>"
            for label, value in facts
        )
        return (
            '<nav class="managed-breadcrumbs" aria-label="Inventory path">'
            + crumbs
            + '</nav><div class="managed-detail-header"><div>'
            f'<p class="managed-eyebrow">{escape(SINGULAR[resource])} detail</p>'
            f"<h2>{escape(title)}</h2><p>{escape(subtitle)}</p></div>"
            '<a class="managed-create-link" href="/admin/manage?'
            + escape(urlencode({"resource": resource, "id": record_id}))
            + '">Edit details</a></div>'
            f'<dl class="managed-detail-facts">{summary}</dl>' + children
        )

    def page(
        self,
        resource: str,
        csrf: str,
        record_id: str = "",
        order_id: str = "",
        view: str = "",
        parent_id: str = "",
    ) -> str:
        self._resource(resource)
        if record_id and view == "detail":
            return self.detail_page(resource, record_id)
        current = self.record(resource, record_id) if record_id else {}
        if resource == "circuits" and not record_id and order_id:
            order = self.record("service_orders", order_id)
            current = {
                "service_order_id": order_id,
                "service_id": order["service_id"],
            }
        if not record_id and parent_id and resource in {"racks", "devices", "ports"}:
            parent_kind = {"racks": "locations", "devices": "racks", "ports": "devices"}[resource]
            self.record(parent_kind, parent_id)
            field = {"racks": "location_id", "devices": "rack_id", "ports": "device_id"}[resource]
            current[field] = parent_id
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
                        else {
                            "resource": resource,
                            "id": row["source_id"],
                            **({"view": "detail"} if resource in DETAIL_RESOURCES else {}),
                        }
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
                elif resource == "circuits" and name == "active":
                    selected = current.get("active", "1")
                    options = "".join(
                        f'<option value="{value}"'
                        + (" selected" if selected == value else "")
                        + f">{text}</option>"
                        for value, text in (("1", "Active"), ("0", "Inactive"))
                    )
                    inputs += (
                        '<label class="managed-field">Status'
                        f'<select name="active">{options}</select></label>'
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
            with self.connect() as db:
                draft = db.execute("SELECT items FROM route_drafts WHERE circuit_id=?",
                                   (record_id,)).fetchone()
                info = db.execute(
                    "SELECT co.name,so.order_number,s.name FROM circuits c "
                    "LEFT JOIN companies co ON co.source_id=c.billing_company_id "
                    "LEFT JOIN service_orders so ON so.source_id=c.service_order_id "
                    "LEFT JOIN services s ON s.source_id=c.service_id WHERE c.source_id=?",
                    (record_id,),
                ).fetchone()
                patches = db.execute(
                    "SELECT p.name,d.name,l.patch_id,l.remote_ports FROM circuit_patch_links l "
                    "JOIN ports p ON p.source_id=l.port_id JOIN devices d ON d.source_id=p.device_id "
                    "WHERE l.circuit_id=? ORDER BY d.name,p.name", (record_id,)
                ).fetchall()
                steps = self._path(db, current, draft) if draft else []
                live = self._path(db, current)
            ports = {r["source_id"]: r["name"] for r in self.rows("ports")}

            def picker(name, label, value=""):
                options = "".join(
                    f'<option value="{escape(k)}"{" selected" if k == value else ""}>{escape(v)}</option>'
                    for k,v in ports.items()
                )
                return (f'<label>{label}<select required name="{name}">'
                        f'<option value="">Choose port</option>{options}</select></label>')

            def step(label, detail, controls="", key=""):
                drag = f' draggable="true" data-key="{escape(key)}"' if key else ""
                return (
                    f'<li class="route-step"{drag}><span class="route-dot"></span>'
                    f"<div><strong>{escape(label)}</strong><span>{escape(detail)}</span></div>"
                    f'<div class="route-controls">{controls}</div></li>'
                )

            def action_form(action: str, label: str, fields: str = "") -> str:
                return (
                    '<form class="route-add" method="post" action="/admin/platform-route">'
                    f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
                    f'<input type="hidden" name="circuit_id" value="{escape(record_id)}">'
                    f'<input type="hidden" name="action" value="{action}">'
                    f'{fields}<button type="submit">{label}</button></form>'
                )

            def render_path(rows, editable=False):
                result = ""
                for i, item in enumerate(rows):
                    key = item["source_id"]
                    kind = item.get("kind")
                    controls = ""
                    if editable:
                        hidden = f'<input type="hidden" name="item_id" value="{escape(key)}">'
                        if i:
                            controls += action_form("up", "Move up", hidden)
                        if i+1 < len(rows):
                            controls += action_form("down", "Move down", hidden)
                        controls += action_form("remove", "Remove", hidden)
                        if kind:
                            controls += "<details><summary>Replace</summary>" + action_form(
                                "replace", "Replace in draft", hidden
                                + picker("port_id", "Port A", item["a"])
                                + picker("other", "Port B", item["b"])
                                + (f'<label>PW ID<input required name="pwid" value="{escape(item["pwid"])}"></label>'
                                   if kind == "PW" else "")
                            ) + "</details>"
                    if kind:
                        label = "Patch" if kind == "Patch" else "Pseudowire " + item["pwid"]
                        detail = ports.get(item["a"], "?") + " → " + ports.get(item["b"], "?")
                    else:
                        label = "Port A" if i == 0 and (editable or current["port_a_id"]) else "Port Z" if i == len(rows)-1 and (editable or current["port_z_id"]) else "Port"
                        detail = ports.get(item["item_source_id"], "Missing port")
                    result += step(label, detail, controls, key if editable else "")
                return result

            path = render_path(live)
            if not current["port_a_id"]:
                path = step("Port A", "To be assigned") + path
            if not current["port_z_id"]:
                path += step("Port Z", "To be assigned")
            patch_rows = "".join(
                step(f"Patch {pid}", f"{device} / {port} - {remote or 'Unknown destination'}")
                for port, device, pid, remote in patches
            )
            queue = action_form("start", "Start Draft")
            if draft:
                first = steps[0].get("item_source_id") if steps else ""
                last = steps[-1].get("item_source_id") if len(steps)>1 else ""
                pair = picker("port_id", "Port A") + picker("other", "Port B")
                queue = (
                    action_form("ends", "Set endpoints", picker("port_id", "Port A", first)
                                + picker("other", "Port Z", last))
                    + '<details><summary>Add port</summary>' + action_form("add", "Add Item", picker("port_id", "Port")) + '</details>'
                    + '<details><summary>Add patch</summary>' + action_form("Patch", "Create patch", pair) + '</details>'
                    + '<details><summary>Add pseudowire</summary>'
                    + action_form("PW", "Create pseudowire", pair + '<label>PW ID<input name="pwid" required maxlength="120"></label>') + '</details>'
                    + '<ol class="route-list" id="builder-queue">' + render_path(steps, True) + '</ol>'
                    + '<div hidden>' + action_form("reorder", "Reorder", '<input type="hidden" name="order" id="route-order">') + '</div>'
                    + '<div class="route-controls">' + action_form("commit", "Commit Draft")
                    + action_form("discard", "Discard Draft") + '</div>'
                )
            route_html = (
                '<section class="managed-route"><p class="managed-eyebrow">Circuit Builder</p>'
                f'<h2>{escape(current["name"])}</h2>'
                f'<p>{escape(info[0] or "")} &middot; SO {info[1] or "Unassigned"} &middot; '
                f'{escape(current["description"])}</p><div class="managed-grid builder-columns">'
                '<section><p class="managed-eyebrow">Draft Layout</p><h3>Builder Queue</h3>'
                '<p>Drag rows or use Move up and Move down. The first and last ports set A and Z.</p>'
                + queue + '</section><section><p class="managed-eyebrow">Committed Layout</p>'
                + f'<h3>Committed Path</h3><p>{escape(info[2] or "Service unassigned")} &middot; '
                + f'{len(live)} items</p><ol class="route-list">{path}</ol>'
                + ('<h3>Linked patches</h3><ul class="route-list">' + patch_rows + '</ul>' if patches else "")
                + '</section></div></section>'
            )
        return (
            '<div class="managed-intro"><p class="managed-eyebrow">Main platform / Inventory</p>'
            f"<h2>{escape(LABELS[resource])}</h2><p>{escape(guidance)}</p></div>"
            + tabs
            + (route_html if resource == "circuits" else "")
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
            "</form></section></div>" + (route_html if resource != "circuits" else "")
        )

    @staticmethod
    def _resource(resource: str) -> None:
        if resource not in FIELDS:
            raise ValueError("Unknown inventory type")
