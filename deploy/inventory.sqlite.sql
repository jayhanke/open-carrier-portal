PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS ocp_managed_inventory (
    schema_version INTEGER PRIMARY KEY CHECK (schema_version = 1)
);
INSERT OR IGNORE INTO ocp_managed_inventory (schema_version) VALUES (1);

CREATE TABLE IF NOT EXISTS companies (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS locations (
    source_id TEXT PRIMARY KEY,
    address1 TEXT,
    address2 TEXT,
    city TEXT,
    state TEXT,
    postal_code TEXT,
    latitude REAL,
    longitude REAL,
    floor TEXT,
    suite TEXT
);

CREATE TABLE IF NOT EXISTS racks (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    location_id TEXT NOT NULL REFERENCES locations(source_id),
    company_id TEXT REFERENCES companies(source_id),
    site_code TEXT
);

CREATE TABLE IF NOT EXISTS devices (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    rack_id TEXT NOT NULL REFERENCES racks(source_id),
    company_id TEXT REFERENCES companies(source_id),
    type TEXT,
    observium_id TEXT,
    management_ip TEXT
);

CREATE TABLE IF NOT EXISTS ports (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    device_id TEXT NOT NULL REFERENCES devices(source_id),
    owner_company_id TEXT REFERENCES companies(source_id),
    connector_type TEXT,
    observium_id TEXT,
    nni INTEGER,
    parent_port_id TEXT REFERENCES ports(source_id),
    vlan TEXT,
    card_type_id TEXT,
    ip_address TEXT
);

CREATE TABLE IF NOT EXISTS circuit_layouts (
    source_id TEXT PRIMARY KEY,
    port_a_id TEXT REFERENCES ports(source_id),
    port_z_id TEXT REFERENCES ports(source_id),
    name TEXT
);

CREATE TABLE IF NOT EXISTS services (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    bandwidth TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_orders (
    source_id TEXT PRIMARY KEY,
    order_number INTEGER NOT NULL UNIQUE,
    company_id TEXT NOT NULL REFERENCES companies(source_id),
    service_id TEXT REFERENCES services(source_id),
    description TEXT,
    note TEXT,
    open_date TEXT NOT NULL,
    projected_delivery TEXT,
    status TEXT NOT NULL DEFAULT 'Open'
        CHECK (status IN ('Open', 'Delivered', 'Closed', 'Cancelled'))
);

CREATE TABLE IF NOT EXISTS circuits (
    source_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    circuit_layout_id TEXT NOT NULL REFERENCES circuit_layouts(source_id),
    billing_company_id TEXT REFERENCES companies(source_id),
    service_id TEXT REFERENCES services(source_id),
    service_order_id TEXT REFERENCES service_orders(source_id),
    description TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS circuit_layout_items (
    source_id TEXT PRIMARY KEY,
    circuit_layout_id TEXT NOT NULL REFERENCES circuit_layouts(source_id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('Port')),
    item_source_id TEXT NOT NULL REFERENCES ports(source_id),
    UNIQUE (circuit_layout_id, position)
);

CREATE TABLE IF NOT EXISTS circuit_port_links (
    circuit_id TEXT NOT NULL REFERENCES circuits(source_id) ON DELETE CASCADE,
    port_id TEXT NOT NULL REFERENCES ports(source_id),
    link_type TEXT NOT NULL CHECK (link_type IN ('endpoint', 'route_port', 'patch', 'pseudowire')),
    PRIMARY KEY (circuit_id, port_id, link_type)
);

CREATE INDEX IF NOT EXISTS idx_circuit_port_links_port ON circuit_port_links(port_id);

CREATE TABLE IF NOT EXISTS circuit_patch_links (
    circuit_id TEXT NOT NULL REFERENCES circuits(source_id) ON DELETE CASCADE,
    port_id TEXT NOT NULL REFERENCES ports(source_id),
    patch_id TEXT NOT NULL,
    patch_type TEXT,
    remote_ports TEXT,
    PRIMARY KEY (circuit_id, port_id, patch_id)
);

CREATE INDEX IF NOT EXISTS idx_circuit_patch_links_port ON circuit_patch_links(port_id);

CREATE TABLE IF NOT EXISTS route_drafts (
    circuit_id TEXT PRIMARY KEY REFERENCES circuits(source_id) ON DELETE CASCADE,
    items TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_layout_items_layout
    ON circuit_layout_items(circuit_layout_id, position);

CREATE INDEX IF NOT EXISTS idx_racks_location ON racks(location_id);
CREATE INDEX IF NOT EXISTS idx_devices_rack ON devices(rack_id);
CREATE INDEX IF NOT EXISTS idx_ports_device ON ports(device_id);
CREATE INDEX IF NOT EXISTS idx_circuits_layout ON circuits(circuit_layout_id);

CREATE TABLE IF NOT EXISTS route_connections (
    layout_id TEXT NOT NULL REFERENCES circuit_layouts(source_id) ON DELETE CASCADE,
    position INTEGER NOT NULL, source_id TEXT UNIQUE NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('Patch','PW')),
    a TEXT NOT NULL REFERENCES ports(source_id), b TEXT NOT NULL REFERENCES ports(source_id),
    pwid TEXT NOT NULL, PRIMARY KEY(layout_id,position)
);
