"""Accept-Encoding regressions using synthetic JSON and raw response bytes only."""
import copy
import gzip
import json

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

from src.api.crm.delivery import packed_json


def request(*values):
    return Request({"type": "http", "headers": [
        (b"accept-encoding", value.encode("ascii")) for value in values
    ]})


@pytest.mark.parametrize("values,compressed", [
    ((), False),
    (("",), False),
    (("identity",), False),
    (("br, deflate",), False),
    (("gzip",), True),
    (("br, gzip, deflate",), True),
    ((" GZip ; Q = 0.5 ",), True),
    (("gzip;q=1",), True),
    (("gzip;q=1.000",), True),
    (("gzip;q=0.001",), True),
    (("gzip;q=0, identity",), False),
    (("gzip;q=0.000, br;q=1",), False),
    (("gzip;q=0.",), False),
    (("*",), True),
    (("br, *;q=0.5",), True),
    (("*;q=0",), False),
    (("gzip;q=0, *;q=1",), False),
    (("*;q=1, gzip;q=0",), False),
    (("gzip;q=0.5, *;q=0",), True),
    (("notgzip, gzip-custom",), False),
    (("gzip-custom, *;q=0",), False),
    ((", , gzip;q=0.5,",), True),
    (("gzip;q=0", "br"), False),
    (("br", "gzip;q=0.5"), True),
    (("*;q=1", "gzip;q=0"), False),
    (("gzip;q=0", "*;q=1"), False),
    # Conflicting duplicates are ambiguous: a refusal wins in either order.
    (("gzip;q=1, gzip;q=0",), False),
    (("gzip;q=0, gzip;q=1",), False),
    (("gzip", "gzip;q=0"), False),
    (("gzip;q=0", "gzip"), False),
])
def test_encoding_selection_preserves_raw_json_and_headers(values, compressed):
    content = {"synthetic": True, "text": "Sinov — Тест — 测试", "rows": [
        {"id": n, "nested": [None, False, 0, 1.25, "synthetic row"]} for n in range(200)
    ]}
    original = copy.deepcopy(content)
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    response = packed_json(request(*values), content, headers)
    raw = gzip.decompress(response.body) if compressed else response.body

    assert response.status_code == 200
    assert response.headers.get("content-encoding") == ("gzip" if compressed else None)
    assert int(response.headers["content-length"]) == len(response.body)
    assert response.headers["content-type"] == "application/json"
    assert response.headers["vary"] == "Accept-Encoding"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert raw == JSONResponse(content).body
    assert json.loads(raw) == content == original
    assert headers == {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if compressed:
        assert len(response.body) < len(raw)


@pytest.mark.parametrize("weight", [
    "", "bogus", "NaN", "Infinity", "-1", "2", "1.001", "0.0001", ".5", "+1", '"0.5"',
])
def test_invalid_quality_does_not_enable_gzip_or_fall_back_to_wildcard(weight):
    response = packed_json(request(f"gzip;q={weight}, *;q=1"), {"synthetic": True}, {})
    assert "content-encoding" not in response.headers
    assert json.loads(response.body) == {"synthetic": True}


@pytest.mark.parametrize("value", ["gzip;level=5", "gzip;q=1;q=0", "gzip;q=0;q=1"])
def test_invalid_parameters_do_not_enable_gzip(value):
    response = packed_json(request(value), {"synthetic": True}, {})
    assert "content-encoding" not in response.headers


def test_large_snapshot_roundtrip_preserves_every_byte():
    content = {"synthetic": True, "leads": [
        {"id": n, "name": "Synthetic lead " * 5, "status": "Тест — 测试", "price": n * 100}
        for n in range(12000)
    ]}
    plain = packed_json(request("identity"), content, {"Cache-Control": "no-store"})
    packed = packed_json(request("gzip;q=0.5"), content, {"Cache-Control": "no-store"})
    assert len(plain.body) > 1_200_000
    assert packed.headers["content-encoding"] == "gzip"
    assert len(packed.body) < len(plain.body)
    assert int(packed.headers["content-length"]) == len(packed.body)
    assert gzip.decompress(packed.body) == plain.body
    assert json.loads(gzip.decompress(packed.body)) == content
