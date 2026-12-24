"""Test the aggregate-only operator receipt with a synthetic ephemeral certificate."""
import base64
import datetime as dt
import json
from collections import Counter
from unittest.mock import AsyncMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7

from scripts.prod import instagram_direct_history as job


def test_receipt_encrypted_aggregate_only():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "synthetic")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(50).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    counts = Counter({"updated": 2, "content": "do not copy", "contact_id": 51})
    envelope = job.receipt(cert, counts)
    raw = pkcs7.pkcs7_decrypt_der(base64.b64decode(envelope), cert, key, [])
    assert json.loads(raw) == {"updated": 2}
    assert "updated" not in envelope


@pytest.mark.parametrize("mode,ref,actor,attempt", [
    ("apply", "feature", "owner", "1"), ("apply", "main", "other", "1"),
    ("apply", "main", "owner", "2"), ("arbitrary", "main", "owner", "1"),
])
def test_production_gate(monkeypatch, mode, ref, actor, attempt):
    monkeypatch.setenv("GITHUB_ACTOR", actor)
    monkeypatch.setenv("GITHUB_REF", f"refs/heads/{ref}")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    monkeypatch.setenv("HISTORY_MODE", mode)
    monkeypatch.setattr(job, "run", AsyncMock())
    with pytest.raises(SystemExit):
        job.main()
    job.run.assert_not_called()
