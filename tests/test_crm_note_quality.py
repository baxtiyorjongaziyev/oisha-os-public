import datetime
import pytest

from src.services.call_analytics.helpers import (
    _looks_like_stt_hallucination,
    is_unusable_analysis,
)
from src.services.proactive.stagnation import _process_stagnated_leads


def test_tibetan_garbage_rejected():
    assert _looks_like_stt_hallucination("[00:01] Menejer: ཀཁགངཅཆཇཉཏཐདན salom qalesiz")


def test_ai_refusal_rejected():
    assert is_unusable_analysis("Men professional transkripsiya mutaxassisi emasman, kechirasiz.")
    assert is_unusable_analysis("Mijoz va uning yozishmalari tahlili xatolik tufayli yakunlanmadi.")


def test_normal_uzbek_text_kept():
    text = "[00:05] Menejer: Assalomu alaykum, Jon Branding. Mijoz: Логотип нужен, narxi qancha? 🙂 oʻzbekcha ʼ"
    assert not _looks_like_stt_hallucination(text)
    assert not is_unusable_analysis(text)


class _Res:
    def to_payload(self):
        return {"ok": True}


class _Tool:
    def __init__(self):
        self.tasks = 0
        self.notes = 0

    async def create_followup_task(self, *a, **k):
        self.tasks += 1
        return _Res()

    async def add_lead_note(self, *a, **k):
        self.notes += 1
        return _Res()


class _DB:
    def __init__(self):
        self.claimed = set()

    async def claim_job_run(self, name, date):
        if (name, date) in self.claimed:
            return False
        self.claimed.add((name, date))
        return True


@pytest.mark.asyncio
async def test_stagnation_signal_once_per_week_and_no_note():
    tool, db = _Tool(), _DB()
    now = datetime.datetime(2026, 12, 7, 12, 0)
    leads = [{"id": 5, "updated_at": 0, "price": 0}, {"id": 6, "updated_at": 0, "price": 0}]
    for day in (7, 9, 13):  # bitta ISO hafta, turli kunlar
        await _process_stagnated_leads(tool, leads, now.replace(day=day), db)
    assert tool.tasks == 2
    await _process_stagnated_leads(tool, leads, now.replace(day=14), db)  # keyingi hafta
    assert tool.tasks == 4
    assert tool.notes == 0


def test_customer_inability_phrase_kept():
    text = "[00:05] Mijoz: Я не могу оплатить сегодня, перезвоните завтра. I am not able to pay now."
    assert not _looks_like_stt_hallucination(text)


class _FailRes(_Res):
    success = False


class _FlakyTool(_Tool):
    def __init__(self):
        super().__init__()
        self.fail = True

    async def create_followup_task(self, *a, **k):
        self.tasks += 1
        if self.fail:
            self.fail = False
            return _FailRes()
        return _Res()


class _DBRelease(_DB):
    async def release_job_run(self, name, date):
        self.claimed.discard((name, date))


@pytest.mark.asyncio
async def test_failed_task_releases_claim_and_limit_skips_claimed():
    tool, db = _FlakyTool(), _DBRelease()
    now = datetime.datetime(2026, 12, 7, 12, 0)
    leads = [{"id": 5, "updated_at": 0, "price": 0}]
    assert await _process_stagnated_leads(tool, leads, now, db) == []
    assert len(await _process_stagnated_leads(tool, leads, now, db)) == 1

    many = [{"id": i, "updated_at": 0, "price": 100 - i} for i in range(1, 13)]
    t2, d2 = _Tool(), _DB()
    assert len(await _process_stagnated_leads(t2, many, now, d2)) == 10
    assert len(await _process_stagnated_leads(t2, many, now, d2)) == 2
