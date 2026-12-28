"""Panel files are kept by the browser and the board travels compressed. Synthetic data only."""
import asyncio
import re

import pytest

from src.api.crm import delivery
from src.api.rbac import Principal, Role
from tests.test_parallel_crm import lead, store as store
from tests.test_parallel_crm_write_scope import HEADERS, ROOT, case as case


@pytest.fixture
def client(case):
    case.who[0] = Principal("manager", Role.OWNER, "session")
    return case.client


def test_page_is_never_stored_but_its_exact_files_are(client):
    page = client.get(ROOT + "/console")
    assert page.headers["cache-control"] == "no-store"
    files = re.findall(r'"(/api/crm/parallel/assets/[\w.]+)(\?v=\w+)?"', page.text)
    assert len(files) > 20 and all(version for _, version in files)
    for path, version in files:
        exact = client.get(path + version)
        assert exact.status_code == 200
        assert exact.headers["cache-control"] == "private, max-age=31536000, immutable"
    for address in (path, path + "?v=0123456789abcdef"):
        assert client.get(address).headers["cache-control"] == "no-store"
    assert client.get(ROOT + "/assets/parallel_crm.html?v=1").status_code == 404


def test_changed_file_gets_a_new_address(tmp_path, monkeypatch):
    monkeypatch.setattr(delivery, "_TEMPLATES", tmp_path)
    (tmp_path / "a.js").write_text("1", encoding="utf-8")
    page = '<script src="/api/crm/parallel/assets/a.js" defer></script>'
    before = delivery.versioned(page)
    old = before.split("?v=")[1].split('"')[0]
    assert "immutable" in delivery.asset_cache("a.js", old)["Cache-Control"]
    (tmp_path / "a.js").write_text("2", encoding="utf-8")
    assert delivery.versioned(page) != before
    assert delivery.asset_cache("a.js", old) == {}


def test_compressed_board_is_the_same_board(client):
    plain = client.get(ROOT + "/snapshot", headers={"Accept-Encoding": "identity"})
    packed = client.get(ROOT + "/snapshot", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in plain.headers
    assert packed.headers["content-encoding"] == "gzip"
    assert packed.headers["cache-control"] == plain.headers["cache-control"] == "no-store"
    assert packed.json()["leads"] == plain.json()["leads"] != []
    assert int(packed.headers["content-length"]) < len(plain.content)


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("encoding,compressed", [
    ("gzip;q=0, identity", False),
    ("gzip;q=0.000, *;q=1", False),
    ("gzip;q=0.5", True),
    ("*;q=0.5", True),
])
def test_snapshot_respects_encoding_quality(client, method, encoding, compressed):
    plain = client.request(method, ROOT + "/snapshot", headers={**HEADERS, "Accept-Encoding": "identity"})
    response = client.request(method, ROOT + "/snapshot", headers={**HEADERS, "Accept-Encoding": encoding})
    assert response.status_code == plain.status_code == 200
    assert response.headers.get("content-encoding") == ("gzip" if compressed else None)
    assert response.headers["cache-control"] == plain.headers["cache-control"] == "no-store"
    assert response.headers["vary"] == plain.headers["vary"] == "Accept-Encoding"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-type"] == "application/json"
    # TestClient decompresses HTTP responses automatically; raw bytes are tested separately.
    assert response.json()["leads"] == plain.json()["leads"] != []
    if compressed:
        assert int(response.headers["content-length"]) < len(response.content)
    else:
        assert int(response.headers["content-length"]) == len(response.content)


def test_total_is_exact_with_and_without_the_count_query(store):
    for number in range(1, 6):
        asyncio.run(store.upsert("leads", lead(number), 100))

    def page(**window):
        rows, total = asyncio.run(store.entities("leads", **window))
        return len(rows), total

    assert page(limit=10) == (5, 5)
    assert page(limit=5) == (5, 5)
    assert page(limit=2) == (2, 5)
    assert page(limit=2, offset=4) == (1, 5)
    assert page(limit=2, offset=9) == (0, 5)
