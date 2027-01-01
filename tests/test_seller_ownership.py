from datetime import datetime
from zoneinfo import ZoneInfo

from src.services.call_analytics import sales_control as sc
from src.services.call_analytics import seller_ownership as so

TZ = ZoneInfo("Asia/Tashkent")
END = datetime(2026, 12, 9, 15, 0, tzinfo=TZ)
T = int(END.timestamp())
DAY = so.DAY
SLUGS = {"sigmona@jonbranding.uz": "sigmona", "tetamura@jonbranding.uz": "tetamura"}
DISPLAY = {"sigmona": "Sigmon", "tetamura": "Tetamura"}
PHONE = "998901112233"


def call(phone, answered, ts, account="tetamura@jonbranding.uz"):
    return {"user_account": account, "client_number": phone, "answered": answered, "start_time": ts, "duration": 120}


def lead(lid, seller=None, created=T - 30 * DAY, status=sc.ST_NEW, pipeline=sc.PIPELINE_ID, contacts=(50,)):
    ld = {"id": lid, "name": f"L{lid}", "created_at": created, "status_id": status, "pipeline_id": pipeline,
          "_embedded": {"contacts": [{"id": c} for c in contacts]}}
    if seller:
        ld["custom_fields_values"] = [{"field_id": sc.SELLER_FIELD_ID, "values": [{"value": seller}]}]
    return ld


def contact(cid, phone, leads=()):
    return {"id": cid, "custom_fields_values": [{"field_code": "PHONE", "values": [{"value": f"+{phone}"}]}],
            "_embedded": {"leads": [{"id": x} for x in leads]}}


def touch(ts, kind="outgoing_call", by=1):
    return {"type": kind, "created_at": ts, "created_by": by}


class Resp:
    def __init__(self, code=200, payload=None):
        self.status_code, self._p = code, payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http")

    def json(self):
        return self._p


class FakeAmo:
    """URL boʻyicha javob beradigan soxta amoCRM."""

    def __init__(self, contacts=(), leads=(), lead_events=(), change_events=(), notes=(), patch_code=200):
        self.headers = {}
        self.contacts, self.leads = list(contacts), {ld["id"]: ld for ld in leads}
        self.lead_events, self.change_events, self.notes = list(lead_events), list(change_events), list(notes)
        self.patch_code = patch_code
        self.patches, self.posts, self.gets = [], [], []

    def get(self, url, params, timeout):
        p = dict(params)
        ids = [v for k, v in params if k == "filter[id][]"]
        self.gets.append((url, p))
        if url.endswith("/api/v4/contacts"):
            rows = [c for c in self.contacts if (ids and c["id"] in ids) or (not ids and p.get("query") in str(c))]
            return Resp(200, {"_embedded": {"contacts": rows}}) if rows else Resp(204)
        if url.endswith("/api/v4/leads"):
            rows = [self.leads[i] for i in ids if i in self.leads]
            return Resp(200, {"_embedded": {"leads": rows}}) if rows else Resp(204)
        if url.endswith("/api/v4/tasks"):
            return Resp(204)
        if url.endswith("/notes"):
            return Resp(200, {"_embedded": {"notes": self.notes}}) if self.notes else Resp(204)
        if url.endswith("/api/v4/events"):
            rows = self.change_events if p.get("filter[type][0]") == so.CHANGE_EVENT else self.lead_events
            lo, hi = p["filter[created_at][from]"], p["filter[created_at][to]"]
            rows = [e for e in rows if lo <= e["created_at"] <= hi]
            return Resp(200, {"_embedded": {"events": rows}}) if rows else Resp(204)
        raise AssertionError(url)

    def patch(self, url, json, timeout):
        self.patches.append((url, json))
        return Resp(self.patch_code)

    def post(self, url, json, timeout):
        self.posts.append((url, json))
        return Resp(200)


def run(amo, calls, mode="live"):
    return so.run_ownership(calls, SLUGS, T - 3600, T, display=DISPLAY, token="tok", session=amo, base="https://x", mode=mode)


def test_silent_15_days_reassigns_to_caller_and_writes_note():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon")], [touch(T - 20 * DAY)])
    items = run(amo, [call(PHONE, 1, T - 600)])
    assert [(i.kind, i.previous, i.seller, i.days, i.applied) for i in items] == [("reassigned", "sigmona", "tetamura", None, True)]
    url, body = amo.patches[0]
    assert url == "https://x/api/v4/leads/7"
    assert body["_embedded"]["tags"] == [{"name": "Tetamura"}]
    assert body["custom_fields_values"][0] == {"field_id": sc.SELLER_FIELD_ID, "values": [{"enum_id": 1390509}]}
    assert amo.posts[0][1][0]["params"]["text"].startswith(so.NOTE_PREFIX)
    assert amo.headers["Authorization"] == "Bearer tok"


def test_recent_contact_keeps_owner():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon")], [touch(T - 3 * DAY)])
    items = run(amo, [call(PHONE, 1, T - 600)])
    assert [(i.kind, i.days, i.applied) for i in items] == [("kept", 2, False)]
    assert amo.patches == []


def test_young_lead_counts_creation_as_contact():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon", created=T - 5 * DAY)])
    assert run(amo, [call(PHONE, 1, T - 600)])[0].kind == "kept"


def test_callers_own_earlier_attempt_today_not_counted():
    first = T - 4 * 3600  # Tetamura ertalab qoʻngʻiroq qilgan, amoCRMda event bor
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon")], [touch(first), touch(T - 20 * DAY)])
    items = run(amo, [call(PHONE, 0, first), call(PHONE, 1, T - 600)])
    assert items[0].kind == "reassigned"


def test_empty_field_assigned_and_bot_message_not_contact():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, None)], [touch(T - DAY, "outgoing_chat_message", by=sc.BOT_USER_ID)])
    items = run(amo, [call(PHONE, 1, T - 600)])
    assert items[0].kind == "assigned" and items[0].applied
    assert so.last_contact_ts([touch(T - DAY, "outgoing_chat_message", by=0)], 5, T) == 5


def test_report_mode_does_not_write_and_own_lead_skipped():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon")])
    items = run(amo, [call(PHONE, 1, T - 600)], mode="report")
    assert items[0].kind == "reassigned" and not items[0].applied and amo.patches == []
    mine = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Tetamura")])
    assert run(mine, [call(PHONE, 1, T - 600)]) == []


def test_ambiguous_cases_skipped():
    # Ikki ochiq lid
    two = FakeAmo([contact(50, PHONE, [7, 8])], [lead(7, "Sigmon"), lead(8, "Sigmon")])
    assert run(two, [call(PHONE, 1, T - 600)]) == []
    # Yopilgan lid hisobga olinmaydi, boshqa voronka ham
    closed = FakeAmo([contact(50, PHONE, [7, 8])], [lead(7, "Sigmon", status=143), lead(8, "Sigmon", pipeline=1)])
    assert run(closed, [call(PHONE, 1, T - 600)]) == []
    # Ikki sotuvchi bir soatda gaplashgan
    both = [call(PHONE, 1, T - 600), call(PHONE, 1, T - 300, account="sigmona@jonbranding.uz")]
    assert so.hour_conversations(both[::-1], SLUGS, T - 3600, T) == {sc.norm_phone(PHONE): ("tetamura", T - 600)}
    # Javobsiz yoki oraliqdan tashqari qoʻngʻiroq
    assert so.hour_conversations([call(PHONE, 0, T - 600), call(PHONE, 1, T - 7200)], SLUGS, T - 3600, T) == {}


def test_patch_failure_marked_failed():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, None)], patch_code=400)
    items = run(amo, [call(PHONE, 1, T - 600)])
    assert items[0].failed and not items[0].applied


def change_ev(lid, before, after, ts):
    def val(enum):
        return [{"custom_field_value": {"field_id": sc.SELLER_FIELD_ID, "enum_id": enum}}] if enum else []
    return {"type": so.CHANGE_EVENT, "entity_id": lid, "created_at": ts, "value_before": val(before), "value_after": val(after)}


def test_manual_change_within_15_days_flagged():
    ts = T - 1200
    amo = FakeAmo([contact(50, PHONE)], [lead(7, "Tetamura")], [touch(T - 4 * DAY)], [change_ev(7, 1390507, 1390509, ts)])
    items = run(amo, [])
    assert [(i.kind, i.previous, i.seller, i.days) for i in items] == [("early_change", "sigmona", "tetamura", 3)]


def test_manual_change_ignores_new_sellers_own_call_and_oisha_change():
    ts = T - 1200
    own = T - 1500  # Tetamura gaplashib, keyin maydonni oʻziga oʻzgartirgan
    amo = FakeAmo([contact(50, PHONE)], [lead(7, "Tetamura")], [touch(own), touch(T - 20 * DAY)], [change_ev(7, 1390507, 1390509, ts)])
    assert run(amo, [call(PHONE, 1, own)]) == []
    oisha = FakeAmo([contact(50, PHONE)], [lead(7, "Tetamura")], [touch(T - DAY)], [change_ev(7, 1390507, 1390509, ts)],
                    notes=[{"params": {"text": f"{so.NOTE_PREFIX}: test"}}])
    assert run(oisha, []) == []
    first_fill = FakeAmo([contact(50, PHONE)], [lead(7, "Tetamura")], [touch(T - DAY)], [change_ev(7, None, 1390509, ts)])
    assert run(first_fill, []) == []


def test_token_missing_or_off():
    assert so.run_ownership([], SLUGS, 0, T, mode="off") == []
    assert so.run_ownership([], SLUGS, 0, T, token="", session=None, mode="live") in (None, [])


def test_window_and_render():
    from scripts.hourly_sales_control import ownership_lines, ownership_window_start, render

    assert ownership_window_start(END.replace(hour=14)).hour == 12
    assert ownership_window_start(END.replace(hour=10)).hour == 9
    assert ownership_window_start(END).hour == 14
    items = [
        so.OwnershipItem("reassigned", 7, "Mijoz <A>", "tetamura", "sigmona", applied=True),
        so.OwnershipItem("kept", 8, "L8", "tetamura", "sigmona", days=3),
        so.OwnershipItem("early_change", 9, "L9", "tetamura", "sigmona", days=4),
        so.OwnershipItem("assigned", 10, "L10", "tetamura", sc.UNASSIGNED, failed=True),
    ]
    text = "\n".join(ownership_lines(items, DISPLAY))
    assert "✅" in text and "Mijoz &lt;A&gt;" in text and "Sigmon edi, 15 kundan ortiq aloqa yoʻq" in text
    assert "ℹ️" in text and "⚠️" in text and "❗" in text and "leads/detail/9" in text
    assert "tekshirilmagan" in "\n".join(ownership_lines(None, DISPLAY))
    assert ownership_lines([], DISPLAY) == []
    full = render([], {"tetamura@jonbranding.uz": "Tetamura"}, END, None, {}, items)
    assert "Lid egaligi (15 kun qoidasi)" in full


def out_call(phone, ts, account="tetamura@jonbranding.uz", answered=0):
    return {**call(phone, answered, ts, account), "direction": 1}


def test_unanswered_call_does_not_assign_empty_lead():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, None)])
    items = run(amo, [out_call(PHONE, T - 600)])
    assert items == [] and not amo.patches


def test_unanswered_call_never_moves_owned_lead():
    amo = FakeAmo([contact(50, PHONE, [7])], [lead(7, "Sigmon")], [touch(T - 20 * DAY)])
    assert run(amo, [out_call(PHONE, T - 600)]) == []
    assert amo.patches == []


def test_owner_number_never_claims_even_under_seller_login():
    owner = dict(call(PHONE, 1, T - 600), src_number="+998330001002")
    assert not so.hour_conversations([owner], SLUGS, T - 3600, T)
    assert not so.hour_conversations([dict(owner, src_number="", duration=0)], SLUGS, T - 3600, T)
