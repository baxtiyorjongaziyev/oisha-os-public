"""Synthetic-only authorization races; history never reaches an external service."""
import asyncio
import json

import httpx

import pytest

from src.services.core.crm.parallel.remote import RemoteUnavailable
from tests.test_parallel_crm import seller
from tests.test_parallel_crm_chats import (
    Amojo, PATH, Remote, card, chat_id, no_private_policy, own_message, talk,
)


@pytest.mark.parametrize("older", [False, True])
@pytest.mark.parametrize("change", ["seller", "deleted", "contact", "talk", "privacy", "unavailable", "mapping"])
def test_revalidate_binding_after_history(card, no_private_policy, monkeypatch, older, change):
    remote = Remote([talk(1)])

    class DuringRead(Amojo):
        async def history(self, chat, **kwargs):
            result = await super().history(chat, **kwargs)
            if change == "seller":
                remote.item["custom_fields_values"] = seller(6)
            elif change == "deleted":
                remote.item["is_deleted"] = True
            elif change == "contact":
                remote.item["_embedded"]["contacts"] = []
            elif change == "talk":
                remote.talks = [talk(1, entity=202)]
            elif change == "privacy":
                no_private_policy.write_text(json.dumps({"lead_ids": ["101"]}), encoding="utf-8")
            elif change == "mapping":
                monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller-a":6,"seller-b":7}')
            else:
                async def unavailable(_):
                    raise RemoteUnavailable("synthetic_timeout")
                remote.lead = unavailable
            return result

    path = f"{PATH}/{chat_id(1)}?page=1" if older else PATH
    response = card(remote, DuringRead([own_message(1)])).get(path)
    assert response.status_code == (503 if change == "unavailable" else 404)
    assert "SYNTHETIC" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_two_requests_straddling_reassignment_both_deny_history(card):
    async def scene():
        entered, release = asyncio.Event(), asyncio.Event()
        remote = Remote([talk(1)])

        class Pending(Amojo):
            async def history(self, chat, **kwargs):
                entered.set()
                await release.wait()
                return await super().history(chat, **kwargs)

        app = card(remote, Pending([own_message(1)])).app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic") as client:
            first = asyncio.create_task(client.get(PATH))
            await entered.wait()
            remote.item["custom_fields_values"] = seller(6)
            second = await client.get(PATH)
            release.set()
            first = await first
            for response in (first, second):
                assert response.status_code == 404
                assert "SYNTHETIC" not in response.text
    asyncio.run(asyncio.wait_for(scene(), timeout=10))


@pytest.mark.parametrize("older", [False, True])
def test_reassignment_during_final_link_lookup_is_also_denied(card, older):
    class ChangingLinks(Remote):
        async def request(self, method, path, **kwargs):
            answer = await super().request(method, path, **kwargs)
            if self.paths.count("/api/v4/talks") == 2:
                self.item["custom_fields_values"] = seller(6)
            return answer

    path = f"{PATH}/{chat_id(1)}?page=1" if older else PATH
    response = card(ChangingLinks([talk(1)]), Amojo([own_message(1)])).get(path)
    assert response.status_code == 404
    assert "SYNTHETIC" not in response.text
