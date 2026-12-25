"""Obuna-darvoza: izohdagi kalit soʻz -> DM -> obuna tekshiruvi -> havola -> ixtiyoriy lid.

Meta qoidalari (developers.facebook.com, 2026-12-07 tekshirildi):
- Private Reply izohdan keyin 7 kun ichida, FAQAT bitta matnli xabar. Tugma yuborib boʻlmaydi.
- `is_user_follow_business` faqat foydalanuvchi DM yozgandan (rozilik) keyin oʻqiladi.
- Keyingi xabarlar foydalanuvchi yozgandan keyin 24 soat ichida; tugma = generic template.
Shu sababli: birinchi DM "obuna boʻling va «tayyor» deb yozing" deydi, javobdan keyin
tekshiramiz, obuna boʻlmasa [Obuna boʻldim] postback tugmasi yuboriladi.
Holat faqat xabar haqiqatan ketgandan keyin oldinga siljiydi: xato boʻlsa mijoz qayta yozadi.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, Optional

import requests
import structlog

from src.services.core.instagram import follow_gate_store as store
from src.services.core.instagram import uslub
from src.services.core.instagram.graph_version import graph_base

logger = structlog.get_logger("InstagramFollowGate")

PREFIX = "FG1"
CHECK_FAILED = "Hozir tekshira olmadim. Birozdan keyin tugmani qayta bosing."
NO_CONTACT_REPLY = "Mayli, tushunarli. Savol boʻlsa, shu yerga yozavering."
_LINK = re.compile(r"instagram\.com/(?:[\w.]+/)?(reel|reels|p)/([\w-]+)")
_LEAD_STATES = ("lead_name", "lead_niche", "lead_phone")
_OPEN_STATES = ("await_reply", "await_follow")


def _norm(text: str) -> str:
    text = (text or "").lower().replace("ʼ", "'").replace("‘", "'").replace("’", "'")
    return " ".join(re.sub(r"[^\w' ]+", " ", text).split())


def shortcode_of(permalink: Optional[str]) -> str:
    match = _LINK.search(permalink or "")
    return match.group(2) if match else ""


def _is_reel(permalink: Optional[str]) -> bool:
    match = _LINK.search(permalink or "")
    return bool(match) and match.group(1) in {"reel", "reels"}


def keyword_matches(flow: Dict[str, Any], comment_text: str) -> bool:
    """Izoh kalit soʻzning oʻzi yoki u bilan boshlanadi ("NOM", "nom Luna")."""
    text = _norm(comment_text)
    return any(text == kw or text.startswith(kw + " ") for kw in (_norm(k) for k in flow["keywords"]) if kw)


def match_flow(permalink: Optional[str], comment_text: str) -> Optional[Dict[str, Any]]:
    """Aniq reelga bogʻlangan oqim umumiy oqimdan ustun; umumiy oqim faqat reellarda."""
    code = shortcode_of(permalink)
    flows = [f for f in store.list_flows(active_only=True) if keyword_matches(f, comment_text)]
    exact = [f for f in flows if f.get("reel_shortcode") and f["reel_shortcode"] == code]
    general = [f for f in flows if not f.get("reel_shortcode")] if _is_reel(permalink) else []
    return (exact or general or [None])[0]


def any_keyword(comment_text: str) -> bool:
    """Webhook permalink soʻrashdan oldin arzon tekshiruv."""
    return uslub.matches(comment_text) or any(
        keyword_matches(f, comment_text) for f in store.list_flows(active_only=True)
    )


def _payload(action: str, flow_id: int) -> str:
    return f"{PREFIX}:{action}:{flow_id}"


def _post(recipient: Dict[str, str], message: Dict[str, Any], token: str, tag: str) -> bool:
    if not token:
        return False
    from src.services.core.instagram.api_helpers import mark_own

    mark_own(message.get("text") or message["attachment"]["payload"]["elements"][0]["title"])
    try:
        resp = requests.post(
            f"{graph_base()}/me/messages", params={"access_token": token},
            json={"recipient": recipient, "message": message}, timeout=15,
        )
    except requests.RequestException as exc:
        logger.error("[IG-FG] send failed", tag=tag, error=type(exc).__name__)
        return False
    if resp.status_code != 200:
        logger.error("[IG-FG] send rejected", tag=tag, status=resp.status_code, body=resp.text[:300])
    return resp.status_code == 200


def _button_card(title: str, button: str, payload: str) -> Dict[str, Any]:
    return {"attachment": {"type": "template", "payload": {
        "template_type": "generic",
        "elements": [{"title": title[:80], "buttons": [
            {"type": "postback", "title": button[:20], "payload": payload}]}],
    }}}


def _as_text(message: Dict[str, Any]) -> str:
    if "text" in message:
        return message["text"]
    element = message["attachment"]["payload"]["elements"][0]
    return f"{element['title']} [{element['buttons'][0]['title']}]"


def is_following(user_id: str, token: str) -> Optional[bool]:
    """None: Meta javob bermadi yoki rozilik yoʻq."""
    try:
        resp = requests.get(
            f"{graph_base()}/{user_id}",
            params={"fields": "is_user_follow_business", "access_token": token}, timeout=10,
        )
        if resp.status_code == 200:
            value = resp.json().get("is_user_follow_business")
            return value if isinstance(value, bool) else None
        logger.warning("[IG-FG] follow check rejected", status=resp.status_code, body=resp.text[:300])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("[IG-FG] follow check failed", error=type(exc).__name__)
    return None


async def _send(user_id: str, message: Dict[str, Any], token: str, tag: str) -> bool:
    sent = await asyncio.to_thread(_post, {"id": user_id}, message, token, tag)
    if sent:  # Chat Manager suhbat tarixida oqim javoblari ham koʻrinsin
        try:
            from src.services.core.chat_manager import store as chat_store
            await asyncio.to_thread(chat_store.record_message, "instagram", user_id, _as_text(message),
                                    direction="out", author="ai")
        except Exception as exc:  # noqa: BLE001
            logger.warning("[IG-FG] chat-manager record failed", error=type(exc).__name__)
    return sent


async def _notify(title: str, session: Dict[str, Any], text: str, outcome: str) -> None:
    from src.services.core.instagram_agent import notify_crm
    data = session.get("data") or {}
    await asyncio.to_thread(
        notify_crm, title, data.get("name") or "Foydalanuvchi", session["user_id"], text, outcome)


async def _set(session: Dict[str, Any], flow: Dict[str, Any], state: str, data: Dict[str, Any]) -> None:
    await asyncio.to_thread(store.set_session, session["user_id"], flow["id"], state, data)


async def _by_rule(comment_id: str, text: str, person: str, name: str, timestamp: Any) -> bool:
    """Kalit soʻz qoidasi. Vaqti nomaʼlum izoh yangi deb olinmaydi: webhook uni oʻzi yozib qoʻyadi."""
    from src.services.core.instagram import keyword_queue, keyword_store
    from src.services.core.instagram.comment_ai import parse_time

    written = parse_time(timestamp)
    if written is None:
        return await asyncio.to_thread(keyword_store.seen, keyword_store.COMMENT, comment_id)
    return await asyncio.to_thread(keyword_queue.comment, comment_id, text, person, name, written.timestamp())


async def try_comment(
    permalink: Optional[str], *, comment_id: str, comment_text: str, commenter_id: str,
    commenter_name: str, access_token: str, timestamp: Any = None,
) -> Optional[str]:
    """None: hech qaysi oqimga tegishli emas. "sent" / "failed" / "held" (ishlangan yoki eskirgan)."""
    if not commenter_id:
        return None
    if await _by_rule(comment_id, comment_text, commenter_id, commenter_name, timestamp):
        return "held"  # javobni navbat yuboradi
    if uslub.matches(comment_text):
        return await uslub.deliver(comment_id, commenter_id, timestamp, access_token, _post, is_following)
    flow = await asyncio.to_thread(match_flow, permalink, comment_text)
    if flow is None:
        return None
    if timestamp is not None:
        from src.services.core.instagram.comment_ai import is_recent
        if not is_recent(timestamp):  # Meta 7 kundan eski izohga DM bermaydi
            return "held"
    attempt = await asyncio.to_thread(store.claim_comment, comment_id, flow["id"])
    if not attempt:
        return "held"
    sent = await asyncio.to_thread(_post, {"comment_id": comment_id}, {"text": flow["dm_text"]},
                                   access_token, "private reply")
    await asyncio.to_thread(store.finish_comment, comment_id, sent)
    data = {"name": commenter_name, "video": flow.get("video_code") or shortcode_of(permalink),
            "comment": comment_text[:300]}
    session = {"user_id": commenter_id, "data": data}
    if sent:
        await asyncio.to_thread(store.set_session, commenter_id, flow["id"], "await_reply", data, restart=True)
        if flow.get("public_ack"):
            from src.services.core.instagram_agent import reply_to_comment
            await asyncio.to_thread(reply_to_comment, comment_id, flow["public_ack"], access_token)
    elif attempt >= store.MAX_ATTEMPTS:
        await _notify(f"Instagram oqim {flow['name']}", session, comment_text,
                      "DM YUBORILMADI. Izohga qoʻlda javob bering.")
    return "sent" if sent else "failed"


async def _check_and_deliver(session: Dict[str, Any], flow: Dict[str, Any], token: str) -> None:
    user_id, data = session["user_id"], session["data"]
    follows = await asyncio.to_thread(is_following, user_id, token)
    if follows is None:
        if session["state"] == "await_follow":
            return  # Tugma avval yuborilgan.
        await _send(user_id, _button_card(CHECK_FAILED, "Obuna boʻldim", _payload("CHECK", flow["id"])),
                    token, "check failed")
        return
    if not follows:
        if session["state"] == "await_follow":
            return
        if await _send(user_id, _button_card(flow["not_following_text"], "Obuna boʻldim",
                                             _payload("CHECK", flow["id"])), token, "not following"):
            await _set(session, flow, "await_follow", data)
        return
    text = f"{flow['material_text']}\n{flow['material_url']}".strip()
    if not await _send(user_id, {"text": text}, token, "material"):
        return  # holat oʻzgarmaydi: keyingi xabar yoki tugma qayta uradi
    await _set(session, flow, "done", data)
    if flow.get("lead_enabled"):
        await _send(user_id, _button_card(flow["lead_offer_text"], "Ha, tekshiraylik",
                                          _payload("LEAD", flow["id"])), token, "lead offer")


def _niches(flow: Dict[str, Any]) -> list[str]:
    return [n.strip()[:20] for n in re.split(r"[,\n]", flow.get("lead_niches") or "") if n.strip()][:13]


async def _lead_step(session: Dict[str, Any], flow: Dict[str, Any], text: str, token: str) -> None:
    user_id, data, state = session["user_id"], dict(session["data"]), session["state"]
    if state == "lead_name":
        data["brand"] = text.strip()[:80]
        message: Dict[str, Any] = {"text": flow["lead_niche_ask"]}
        if _niches(flow):
            message["quick_replies"] = [{"content_type": "text", "title": n,
                                         "payload": _payload("NICHE", flow["id"])} for n in _niches(flow)]
        if await _send(user_id, message, token, "niche ask"):
            await _set(session, flow, "lead_niche", data)
    elif state == "lead_niche":
        data["niche"] = text.strip()[:80]
        if await _send(user_id, {"text": flow["lead_phone_ask"]}, token, "phone ask"):
            await _set(session, flow, "lead_phone", data)
    elif state == "lead_phone":
        await _phone_step(session, flow, data, text, token)


async def _phone_step(session: Dict[str, Any], flow: Dict[str, Any], data: Dict[str, Any],
                      text: str, token: str) -> None:
    from src.services.core.instagram.lead_dialog import contact_phone, extract_phone
    user_id, phone = session["user_id"], contact_phone(text)
    if not phone and extract_phone(text):  # raqam bor, lekin «qoʻngʻiroq qilmang» degan
        if await _send(user_id, {"text": NO_CONTACT_REPLY}, token, "no contact"):
            await _set(session, flow, "lead_refused", data)
        return
    if not phone:
        return
    from .dm_phones import phones

    data["callbacks"] = list(phones(text))
    data["phone"] = phone
    await _set(session, flow, "lead_sync", data)  # jarayon toʻxtasa, retry_pending_leads yuboradi
    await _save_lead({**session, "data": data}, flow)
    await _send(user_id, {"text": flow["lead_thanks"]}, token, "lead thanks")


async def _save_lead(session: Dict[str, Any], flow: Dict[str, Any]) -> None:
    from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm
    from . import direct_events
    data, video = session["data"], session["data"].get("video") or flow["name"]
    details = (f"Manba: Instagram video {video}\nBrend nomi: {data.get('brand', '')}\n"
               f"Soha: {data.get('niche', '')}\nIzoh: {data.get('comment', '')}\nInstagram: {data.get('name', '')}")
    lead_id = None
    try:
        lead_id = await sync_lead_to_amocrm(
            data.get("name") or "Instagram", data["phone"], f"Instagram {video}: {data.get('brand', '')}",
            details, source=f"Instagram {video}", ig_user_id=session["user_id"],
            callbacks=tuple(data.get("callbacks", ())), direct=True)
    except Exception as exc:  # noqa: BLE001 - lid yoʻqolmasin, jamoa qoʻlda kiritadi
        logger.error("[IG-FG] amoCRM sync failed", error=type(exc).__name__)
    await asyncio.to_thread(store.set_session, session["user_id"], flow["id"], "lead_done", data)
    crm = direct_events.status(lead_id)
    await _notify(f"Instagram lid {video}", session, details, f"TELEFON: {data['phone']}. {crm}")


async def retry_pending_leads() -> int:
    """Telefon olingan, lekin jarayon CRMʼga yetmasdan toʻxtagan lidlar (backfill har aylanishda)."""
    pending = await asyncio.to_thread(store.sessions_in_state, "lead_sync")
    for session in pending:
        flow = await asyncio.to_thread(store.get_flow, session["flow_id"])
        if flow:
            await _save_lead(session, flow)
    return len(pending)


async def handle_message(user_id: str, text: str, token: str) -> bool:
    """True: xabar oqimga tegishli, oddiy AI javobi yozilmaydi."""
    if await uslub.confirm(user_id, text, token, is_following, _send):
        return True
    session = await asyncio.to_thread(store.get_session, user_id)
    if not session or session["state"] not in (*_OPEN_STATES, *_LEAD_STATES):
        return False
    flow = await asyncio.to_thread(store.get_flow, session["flow_id"])
    if not flow:
        return False
    if session["state"] == "await_follow":
        confirmation = re.sub(r"['‘’ʻʼ`]", "ʻ", text.strip().casefold()).rstrip("!. ")
        if confirmation not in {"tayyor", "obuna boʻldim", "obuna boldim"}:
            return False
    if session["state"] == "lead_phone":
        from src.services.core.instagram.lead_dialog import extract_phone

        if not extract_phone(text):
            return False  # Oddiy savolga javob berilsin; raqam yana soʻralmasin.
    if session["state"] in _OPEN_STATES:
        await _check_and_deliver(session, flow, token)
    else:
        await _lead_step(session, flow, text, token)
    return True


async def handle_postback(user_id: str, payload: str, token: str) -> bool:
    """[Obuna boʻldim] va [Ha, tekshiraylik]. True: bizning tugma (eskisi ham jim yutiladi)."""
    parts = (payload or "").split(":")
    if len(parts) != 3 or parts[0] != PREFIX or not parts[2].isdigit():
        return False
    flow = await asyncio.to_thread(store.get_flow, int(parts[2]))
    session = await asyncio.to_thread(store.get_session, user_id)
    if not flow or not session or session["flow_id"] != flow["id"]:
        return True  # eski oqim tugmasi joriy suhbatni buzmasin
    if parts[1] == "CHECK" and session["state"] in _OPEN_STATES:
        await _check_and_deliver(session, flow, token)
    elif parts[1] == "LEAD" and flow.get("lead_enabled") and session["state"] == "done":
        if await _send(user_id, {"text": flow["lead_name_ask"]}, token, "name ask"):
            await _set(session, flow, "lead_name", session["data"])
    return True
