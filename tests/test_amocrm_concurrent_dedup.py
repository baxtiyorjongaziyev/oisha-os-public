import asyncio

from src.services.core.crm.enrichment.enricher import AmoCRMLeadEnricher


def test_concurrent_enrich_runs_once():
    calls = []

    async def fake(self, lead_id, lead_data, phone, force):
        calls.append(lead_id)
        await asyncio.sleep(0.05)
        return "done"

    enricher = AmoCRMLeadEnricher.__new__(AmoCRMLeadEnricher)
    enricher._enrich_lead = fake.__get__(enricher)

    async def run():
        return await asyncio.gather(
            enricher.enrich_lead(1, {}, "998901234567"),
            enricher.enrich_lead(1, {}, "998901234567"),
            enricher.enrich_lead(2, {}, "998901234567"),
        )

    results = asyncio.run(run())
    assert sorted(calls) == [1, 2]
    assert results[1].reason == "in_flight"


def test_concurrent_audit_runs_once():
    from src.services.core.crm.auditor.classifier import ClassifierMixin

    calls = []

    class A(ClassifierMixin):
        async def _audit_lead(self, lead, lead_id, force):
            calls.append(lead_id)
            await asyncio.sleep(0.05)
            return "Mijoz"

    a = A()

    async def run():
        return await asyncio.gather(
            a.audit_lead_by_data({"id": 5}), a.audit_lead_by_data({"id": 5}),
        )

    assert asyncio.run(run()) == ["Mijoz", "skipped"]
    assert calls == [5]
