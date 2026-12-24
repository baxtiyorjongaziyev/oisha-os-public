"""Owner-dispatched Direct history check. Only encrypted aggregate counters can reach CI."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from collections import Counter
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs7

_ALLOWED = frozenset("""
    meta_threads meta_limited meta_incoming meta_error meta_missing meta_error_code meta_configured
    meta_status meta_permission meta_invalid meta_timeout meta_unreachable meta_fallback meta_mismatch
    meta_details meta_verified talks_raw talks_ig_raw talks_pages talks_retries talks_overlap talks_end_204
    talks_fail_read talks_fail_page talks_fail_key talks_fail_repeat talks_fail_conflict talks_fail_parse
    raw_service_ig raw_facebook raw_other raw_external raw_bad_uid raw_no_uid raw_missing_lead
    raw_missing_contact raw_string_id raw_stopped raw_text raw_phone raw_chat_id raw_igsid raw_handle
    raw_from_handle raw_client_handle
    meta_unverified archive_incoming archive_error log_incoming log_error turso_incoming turso_error
    unsorted_chats ig_talks unsorted_scanned talks_scanned crm_with_handle crm_with_igsid crm_conflicts
    unsorted_error talks_error contact_error contact_unavailable unsorted_ig_origin talks_ig_origin
    senders senders_with_phone unsorted_phones ambiguous conflict lookup_error check_error excluded
    unlinked_present unlinked_missing eligible busy unverified already changed patch_error updated
    unconfirmed lookup_skipped name_error fatal completed apply matched unique_phones
""".split())  # noqa: SIM905


def receipt(cert, counts):
    """Public repository. Encrypt even anonymous totals to the requesting operator."""
    safe = {k: v for k, v in counts.items() if k in _ALLOWED and type(v) is int and 0 <= v < 2**31}
    envelope = (pkcs7.PKCS7EnvelopeBuilder().set_data(json.dumps(safe, sort_keys=True).encode())
                .add_recipient(cert).encrypt(serialization.Encoding.DER, [pkcs7.PKCS7Options.Binary]))
    return base64.b64encode(envelope).decode("ascii")


async def run(counts, apply):
    from src.database_pool import db_pool
    from src.services.core.instagram.direct_history import History
    from src.services.core.instagram.direct_intake import DirectCRM
    from src.services.core.instagram.graph_client import InstagramGraphClient
    from src.services.core.instagram.webhook_processor import _get_meta_credentials
    from src.services.core.leads.hunter import HunterWriter
    from src.settings import settings

    if not (settings.AMOCRM_SUBDOMAIN or "").strip():
        raise RuntimeError("Production CRM unavailable")
    graph = InstagramGraphClient()
    if not graph.configured:
        token, own = _get_meta_credentials()
        graph = InstagramGraphClient(SimpleNamespace(META_INSTAGRAM_USER_ID=own, META_PAGE_ACCESS_TOKEN=token))
    crm = DirectCRM(min_interval=0.55, max_retries=0)
    writer = HunterWriter(crm.amo, db_pool)
    await History(crm, writer, graph, counts).run(apply=apply)
    counts["completed"] = 1


def main():
    mode = os.getenv("HISTORY_MODE")
    if (os.getenv("GITHUB_REPOSITORY") != "baxtiyorjongaziyev/oisha-os"
            or os.getenv("GITHUB_ACTOR") != "baxtiyorjongaziyev"
            or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_RUN_ATTEMPT") != "1" or mode not in ("audit", "apply")):
        raise SystemExit(2)
    cert = x509.load_der_x509_certificate(base64.b64decode(os.environ["RECEIPT_CERT"], validate=True))
    if not isinstance(cert.public_key(), rsa.RSAPublicKey) or cert.public_key().key_size < 2048:
        raise SystemExit(2)
    counts = Counter(apply=int(mode == "apply"))
    with os.fdopen(3, "w", encoding="ascii") as out:
        receipt(cert, counts)  # Fail before any operations if encryption is unavailable.
        try:
            asyncio.run(run(counts, mode == "apply"))
        except Exception:  # noqa: BLE001 - avoid exception details, even in the receipt
            counts["fatal"] = 1
        print("IG_HISTORY_RECEIPT=" + receipt(cert, counts), file=out)
    if counts["fatal"] or counts["unconfirmed"] or (counts["unsorted_error"] and counts["talks_error"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
