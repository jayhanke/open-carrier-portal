from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from html import unescape

from fastapi.testclient import TestClient
from npdb_fixture import create_npdb
from test_admin import BASE, login

from open_carrier_portal.config import Settings
from open_carrier_portal.main import create_app
from open_carrier_portal.repository import Repository
from open_carrier_portal.source_database import SourceMapping


def test_local_circuit_pages_without_hosted_pairing(tmp_path):
    settings = Settings(
        tmp_path / "metadata.db", BASE, "test", "s" * 48,
    )
    connection_file = tmp_path / "no-pairing.json"
    app = create_app(settings, connection_file=connection_file)
    app.state.admin_app.state.admin_store.set_password("operator", "operator-password")
    database = tmp_path / "inventory.db"
    create_npdb(database)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(
            "UPDATE LitCircuit SET LitCircuitName=? WHERE LitCircuitID=927",
            ("Unshared <example>",),
        )
    repository = Repository(settings.database_path, settings.token_signing_key)
    mapping = SourceMapping.nettool_defaults().to_json()
    common = dict(
        driver="sqlite", database_name=str(database), host=None, port=None, username=None,
        password_env_var=None, tls_ca_path=None, timeout_seconds=10,
    )
    with TestClient(app, base_url=BASE) as browser:
        anonymous = browser.get("/admin/circuits", follow_redirects=False)
        assert anonymous.status_code == 303
        assert anonymous.headers["location"] == "/admin/login"
        login(browser)
        empty = browser.get("/admin/circuits")
        assert empty.status_code == 200 and "No enabled databases" in empty.text
        repository.put_source_database_profile(name="inventory", mapping_json=mapping, **common)
        alternate_mapping = json.loads(mapping)
        alternate_mapping["resources"] = {
            "circuits": alternate_mapping["resources"]["circuits"]
        }
        repository.put_source_database_profile(
            name="summary-only", mapping_json=json.dumps(alternate_mapping), **common,
        )
        repository.put_source_database_profile(
            name="disabled", mapping_json=mapping, enabled=False, **common,
        )
        profile = repository.get_source_database_profile("inventory")
        alternate = repository.get_source_database_profile("summary-only")
        disabled = repository.get_source_database_profile("disabled")
        assert profile and alternate and disabled
        params = {"source": profile.profile_id, "limit": 1, "order": "name_asc"}
        first = browser.get("/admin/circuits", params=params)
        assert first.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        assert "Our Circuits" in first.text and "Example circuit" in first.text
        assert "Unshared &lt;example&gt;" not in first.text
        next_page = unescape(re.search(r'rel="next" href="([^"]+)"', first.text)[1])
        assert "Unshared &lt;example&gt;" in browser.get(next_page).text
        href = unescape(re.search(
            r'href="([^"]+&amp;circuit=[^"]+)">Example circuit', first.text,
        )[1])
        detail = browser.get(href)
        assert detail.status_code == 200
        assert "Endpoint A" in detail.text and "Endpoint Z" in detail.text
        assert 'aria-label="Ordered circuit layout"' in detail.text
        assert 'href="/admin/assets/circuits.css"' in detail.text
        styles = browser.get("/admin/assets/circuits.css")
        assert styles.status_code == 200 and styles.headers["content-type"].startswith("text/css")
        circuit_id = href.split("&circuit=")[1]
        assert browser.get(
            "/admin/circuits", params={"source": alternate.profile_id, "circuit": circuit_id},
        ).status_code == 404
        search = browser.get("/admin/circuits", params={**params, "q": "927"})
        assert search.status_code == 200
        assert "Unshared &lt;example&gt;" in search.text
        assert "Example circuit</a>" not in search.text
        alternate_list = browser.get("/admin/circuits", params={"source": alternate.profile_id})
        alternate_href = unescape(re.search(
            r'href="([^"]+&amp;circuit=[^"]+)">Example circuit', alternate_list.text,
        )[1])
        partial = browser.get(alternate_href)
        assert partial.status_code == 200
        assert "Endpoint and layout details need additional source mappings" in partial.text
        assert browser.get(
            "/admin/circuits", params={"source": disabled.profile_id},
        ).status_code == 404
        assert browser.get("/admin/circuits", params={"limit": 101}).status_code == 400
    assert not connection_file.exists()
