"""Proactive Telegram-to-contact chat linking & duplicate Telegram deal auto-merger."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import phone_match
from .amojo_client import AmoJoClient
from .analyzer import (
    LeadProfile,
    PairDecision,
    analyze_role_split_pair,
    contact_phones,
    count_call_notes,
    extract_phone_from_text,
    format_link_note,
    has_call_lead_marker,
    is_internal_team_member,
    is_internal_team_phone,
    is_telegram_talk_origin,
    lead_tags,
    normalize_uz_phone,
    pick_best_pair,
)
from .executor import (
    MERGED_SOURCE_TAG,
    MERGED_TARGET_TAG,
    REVIEW_CONFLICT_TAG,
    execute_pair_decision,
    note_text,
)
from .phone_enrichment import PhoneLinkHeld, enrich_contact_phone_from_context, username_phone
from .store import MessageStore
from ..privacy_exclusions import is_private_contact, is_private_merge

logger = logging.getLogger("TgAmoBridge.automerge")

__all__ = ["LinkOutcome", "MERGED_SOURCE_TAG", "MERGED_TARGET_TAG",
           "REVIEW_CONFLICT_TAG", "TelegramDealAutoMerger", "_note_text"]
_note_text = note_text


@dataclass
class LinkOutcome:
    status: str  # "cached" | "proactive_linked" | "merged" | "linked_only" | "conflict" | "not_resolved"
    phone: str = ""
    phone_source: str = ""
    amo_chat_id: Optional[str] = None
    target_contact_id: Optional[int] = None
    target_lead_id: Optional[int] = None
    merged_source_lead_id: Optional[int] = None
    reason: str = ""


class TelegramDealAutoMerger:
    """Links Telegram chats to existing phone contacts and auto-merges duplicate TG deals."""

    def __init__(
        self,
        crm: Any,
        amojo: Optional[AmoJoClient],
        store: MessageStore,
        *,
        db: Optional[Any] = None,
        dry_run: bool = False,
        loss_reason_id: Optional[int] = None,
    ):
        self.crm = crm
        self.amojo = amojo
        self.store = store
        self.db = db
        self.dry_run = dry_run
        self.loss_reason_id = loss_reason_id

    async def resolve_client_phone(
        self,
        *,
        peer_id: int,
        sender_phone: Optional[str] = None,
        message_text: str = "",
        username: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Resolve a verified client phone from profile, chat text, cache, DB, or CRM username."""
        for raw, source in (
            (sender_phone, "telegram_profile"),
            (extract_phone_from_text(message_text), "message_text"),
        ):
            norm = normalize_uz_phone(raw)
            if norm and not is_internal_team_phone(norm):
                return norm, source

        cached = await self.store.get_chat_link(peer_id)
        if cached and cached.get("phone"):
            norm = normalize_uz_phone(cached["phone"])
            if norm and not is_internal_team_phone(norm):
                return norm, "cached_link"

        if self.db and hasattr(self.db, "get_user"):
            try:
                user = await self.db.get_user(peer_id)
                norm = normalize_uz_phone((user or {}).get("phone"))
                if norm and not is_internal_team_phone(norm):
                    return norm, "oisha_db"
            except Exception as exc:
                logger.debug("[TG-MERGE] db.get_user failed: %s", type(exc).__name__)

        return await username_phone(self.crm, username)

    async def build_profiles_for_contact(
        self, contact: Dict[str, Any], *, chat_linked: Optional[bool] = None, allowed_lead_ids: Optional[set[int]] = None,
    ) -> List[LeadProfile]:
        """Build LeadProfile objects for all leads linked to a single contact."""
        cid, phones = int(contact["id"]), contact_phones(contact)
        lead_refs = (contact.get("_embedded") or {}).get("leads") or (
            await self.crm.get_contact_linked_leads(cid) if hasattr(self.crm, "get_contact_linked_leads") else []
        )
        if not lead_refs:
            return []
        call_count = await self.crm.get_contact_call_notes_count(cid) if hasattr(self.crm, "get_contact_call_notes_count") else 0
        raw_chats = await self.crm.get_contact_chats(contact_id=cid) if hasattr(self.crm, "get_contact_chats") else []
        tg_chats = [c for c in (raw_chats or []) if c.get("origin") is None or is_telegram_talk_origin(c.get("origin"))]
        has_chat = chat_linked if chat_linked is not None else bool(tg_chats)
        talk_lead_ids = {int(i["entity_id"]) for i in tg_chats if str(i.get("entity_type") or "").lower() == "lead" and i.get("entity_id")}
        profiles: List[LeadProfile] = []
        for ref in lead_refs:
            lid = int(ref.get("id") or 0)
            if lid <= 0 or (allowed_lead_ids and lid not in allowed_lead_ids):
                continue
            lead = await self.crm.get_lead(lid)
            if not lead:
                continue
            notes = await self.crm.get_lead_notes(lid) if hasattr(self.crm, "get_lead_notes") else []
            name, tags = str(lead.get("name") or ""), lead_tags(lead)
            total_calls = call_count + count_call_notes(notes)
            if total_calls == 0 and has_call_lead_marker(name, tags):
                total_calls = 1
            deal_talk_ok = lid in talk_lead_ids and total_calls == 0
            tg_prov = deal_talk_ok or (bool(has_chat) and len(lead_refs) == 1 and total_calls == 0)
            profiles.append(
                LeadProfile(
                    lead_id=lid, contact_id=cid, name=name, status_id=int(lead.get("status_id") or 0),
                    pipeline_id=int(lead.get("pipeline_id") or 0), price=int(lead.get("price") or 0),
                    created_at=int(lead.get("created_at") or 0), updated_at=int(lead.get("updated_at") or 0),
                    call_count=total_calls, has_chat=bool(has_chat), tg_provenance=tg_prov,
                    deal_talk_verified=deal_talk_ok, notes_count=len(notes), tags=tags, phones=phones,
                )
            )
        return profiles

    async def _ensure_amo_chat_id(
        self, *, peer_id: int, cached_chat_id: Optional[str], client_name: str,
        phone: str, username: Optional[str], source_external_id: Optional[str],
    ) -> Optional[str]:
        if cached_chat_id:
            return cached_chat_id
        if self.dry_run or not (self.amojo and hasattr(self.amojo, "create_chat")):
            return None
        profile_link = f"https://t.me/{username.lstrip('@')}" if username else None
        return await self.amojo.create_chat(
            conversation_id=str(peer_id), user_id=str(peer_id), user_name=client_name,
            phone=f"+{phone}", profile_link=profile_link, source_external_id=source_external_id,
        )

    async def _collect_tg_chat_profiles(
        self, current_cids: set[int], target_cid: int, phone_lids: set[int], bound_lead_ids: Optional[set[int]] = None,
    ) -> List[LeadProfile]:
        tg_profiles: List[LeadProfile] = []
        seen_lids = set(phone_lids)
        for existing_cid in current_cids:
            if existing_cid == target_cid:
                continue
            details = await self.crm.get_contact_details_async(existing_cid)
            if not details:
                continue
            built = await self.build_profiles_for_contact(details, chat_linked=True, allowed_lead_ids=bound_lead_ids or None)
            if not bound_lead_ids and len(built) > 1:
                continue
            for prof in built:
                if prof.lead_id not in seen_lids:
                    tg_profiles.append(prof)
                    seen_lids.add(prof.lead_id)
        return tg_profiles

    async def _reconcile_existing_chat_contacts(
        self, *, current_cids: set[int], target_cid: int, target_lid: Optional[int],
        phone_profiles: List[LeadProfile], phone: str, phone_source: str,
        amo_chat_id: Optional[str], peer_id: int, username: Optional[str],
        bound_lead_ids: Optional[set[int]] = None, held=None,
    ) -> LinkOutcome:
        tg_profiles = await self._collect_tg_chat_profiles(
            current_cids, target_cid, {p.lead_id for p in phone_profiles}, bound_lead_ids=bound_lead_ids
        )
        decision = (
            analyze_role_split_pair(phone_profiles, tg_profiles)
            if tg_profiles
            else pick_best_pair(phone_profiles)
        )
        if decision and decision.action in {"merge", "link_only", "conflict"}:
            status = await self._apply_pair(
                decision, phone=phone, amo_chat_id=amo_chat_id, tg_user_id=peer_id, username=username, held=held
            )
            bound_cid = decision.source_contact_id if status == "linked_only" else decision.target_contact_id
            bound_lid = decision.source_lead_id if status == "linked_only" else decision.target_lead_id
            return LinkOutcome(
                status, phone, phone_source, amo_chat_id,
                bound_cid, bound_lid,
                decision.source_lead_id if status == "merged" else None, decision.reason,
            )
        # Never blindly rebind a chat already owned by another contact when no safe pair exists.
        if target_cid not in current_cids:
            return LinkOutcome(
                "not_resolved", phone, phone_source, amo_chat_id,
                reason="chat_bound_to_other_contact",
            )
        return LinkOutcome("proactive_linked", phone, phone_source, amo_chat_id, target_cid, target_lid)

    async def _bind_new_chat(self, *, target_cid, target_lid, amo_chat_id, phone, phone_source, **_):
        if not self.dry_run:
            if not amo_chat_id or not await self.crm.link_chat_to_contact(target_cid, amo_chat_id):
                raise phone_match.claims.UnconfirmedWrite
            await phone_match.confirm_chat(self.crm, amo_chat_id, target_cid, target_lid)
        return LinkOutcome("proactive_linked", phone, phone_source, amo_chat_id, target_cid, target_lid)

    async def _publish(self, result, peer_id, username, cached, client_name, new_link):
        if result.status not in {"proactive_linked", "linked_only", "merged"}:
            return LinkOutcome("not_resolved", reason="phone_binding_review")
        if self.dry_run:
            return result
        if result.status == "merged":
            await phone_match.confirm_chat(self.crm, result.amo_chat_id, result.target_contact_id, result.target_lead_id)
        elif result.status == "linked_only":
            await phone_match._history(self, peer_id, result.phone, result.target_contact_id, result.target_lead_id)
        if not await self.store.publish_phone(
            peer_id, cached, result.phone, username, result.target_contact_id, result.target_lead_id,
            amo_chat_id=result.amo_chat_id,
        ):
            raise phone_match.claims.UnconfirmedWrite
        if new_link and result.target_lead_id:
            try:
                await self.crm.add_lead_note_async(
                    result.target_lead_id,
                    format_link_note(phone=result.phone, phone_source=result.phone_source,
                                     tg_user_id=peer_id, username=username, client_name=client_name),
                )
            except Exception as exc:
                logger.warning("[TG-AMO] Optional chat note skipped: %s", type(exc).__name__)
        return result

    @staticmethod
    def _cached_outcome(cached: Optional[dict], phone: str, phone_source: str, force_recheck: bool) -> Optional[LinkOutcome]:
        if (
            not force_recheck
            and cached
            and cached.get("linked_contact_id")
            and cached.get("phone") == phone
            and phone_source != "message_text"
        ):
            return LinkOutcome("cached", phone, phone_source, cached.get("amo_chat_id"),
                               cached["linked_contact_id"], cached.get("linked_lead_id"))
        return None

    async def _enrich(self, peer_id, phone, phone_source, cached, username, client_name):
        try:
            chat_id = (cached or {}).get("amo_chat_id")
            enriched, cid, lid = await enrich_contact_phone_from_context(
                self.crm, self.store, peer_id=peer_id, phone=phone, phone_source=phone_source,
                cached=cached, amo_chat_id=chat_id, username=username, client_name=client_name, dry_run=self.dry_run,
            )
        except Exception as exc:
            logger.warning("[TG-AMO] Phone link held: %s", type(exc).__name__)
            return LinkOutcome("not_resolved", reason="phone_binding_review")
        if enriched and cid:
            return LinkOutcome("phone_enriched", phone, phone_source, chat_id, cid, lid,
                               reason="contact_phone_added_from_context")
        return LinkOutcome("not_resolved", phone=phone, phone_source=phone_source, reason="no_crm_contact")

    async def ensure_chat_linked_before_send(
        self,
        *,
        peer_id: int,
        client_name: str,
        sender_phone: Optional[str] = None,
        message_text: str = "",
        username: Optional[str] = None,
        source_external_id: Optional[str] = None,
        force_recheck: bool = False,
    ) -> LinkOutcome:
        """Link chat to existing phone contact before send_event; merge if already split."""
        if is_private_contact(user_id=peer_id, phone=sender_phone, username=username):
            return LinkOutcome("not_resolved", reason="privacy_exclusion")
        if not self.crm:
            return LinkOutcome("not_resolved", reason="crm_unavailable")
        if is_internal_team_member(tg_user_id=peer_id):
            return LinkOutcome("not_resolved", reason="internal_staff")

        cached = await self.store.get_chat_link(peer_id)
        phone, phone_source = await self.resolve_client_phone(
            peer_id=peer_id, sender_phone=sender_phone, message_text=message_text, username=username
        )
        if is_private_contact(phone=phone, contact_id=(cached or {}).get("linked_contact_id"), lead_id=(cached or {}).get("linked_lead_id")):
            return LinkOutcome("not_resolved", reason="privacy_exclusion")
        if phone_source == "phone_binding_review":
            return LinkOutcome("not_resolved", reason=phone_source)
        if not phone:
            if not self.dry_run:
                await self.store.upsert_chat_link(peer_id, username=username)
            return LinkOutcome("not_resolved", reason="phone_not_found")

        try:
            fast = self._cached_outcome(cached, phone, phone_source, force_recheck)
            if fast is not None and fast.amo_chat_id:
                await phone_match.confirm_cached(self, cached, phone, peer_id, username)
                return fast
            contacts = await self.crm.find_contacts_by_phone_async(phone)
            if contacts == []:
                return await self._enrich(peer_id, phone, phone_source, cached, username, client_name)
            return await self._link_contacts(contacts, peer_id, phone, phone_source, cached, username,
                                             client_name, source_external_id)
        except Exception as exc:
            logger.warning("[TG-AMO] Phone match held: %s", type(exc).__name__)
            return LinkOutcome("not_resolved", reason="phone_binding_review")

    async def _link_contacts(self, contacts, peer_id, phone, phone_source, cached, username,
                             client_name, source_external_id):
        cid, lid, profiles = await phone_match.target(self, contacts, phone)
        prior = cached or {}
        if prior.get("linked_contact_id") not in (None, cid) or prior.get("linked_lead_id") not in (None, lid):
            await phone_match.confirm_cached(self, prior, phone, peer_id, username, history=(cid, lid))
            return LinkOutcome("cached", phone, phone_source, prior["amo_chat_id"],
                               prior["linked_contact_id"], prior["linked_lead_id"])
        if not self.dry_run and not prior.get("amo_chat_id") and not self.amojo:
            raise PhoneLinkHeld
        async with phone_match.lease(self, phone, {lid}, peer_id=peer_id, username=username, cached=cached) as held:
            await phone_match.confirm_target(self.crm, phone, contacts[0], cid, lid, profiles)
            if held and not prior.get("amo_chat_id"):
                await held.arm()
            chat_id = await self._ensure_amo_chat_id(
                peer_id=peer_id, cached_chat_id=prior.get("amo_chat_id"), client_name=client_name,
                phone=phone, username=username, source_external_id=source_external_id,
            )
            if not self.dry_run and not chat_id:
                raise phone_match.claims.UnconfirmedWrite
            current, linked = await phone_match.association(
                self.crm, chat_id, required=bool(prior.get("amo_chat_id")),
            )
            if current == cid and linked and linked != lid:
                raise PhoneLinkHeld
            if prior.get("linked_contact_id") and current and current != cid:
                raise PhoneLinkHeld
            if await self.store.get_chat_link(peer_id) != cached:
                raise PhoneLinkHeld
            common = dict(target_cid=cid, target_lid=lid, phone=phone, phone_source=phone_source,
                          amo_chat_id=chat_id, peer_id=peer_id, username=username)
            if current:
                result = await self._reconcile_existing_chat_contacts(
                    current_cids={current}, phone_profiles=profiles, bound_lead_ids={linked} if linked else set(),
                    held=held, **common,
                )
            else:
                result = await self._bind_new_chat(**common)
            if held and not held.posting and result.status == "proactive_linked":
                await held.arm()
            return await self._publish(result, peer_id, username, cached, client_name, not current)

    async def execute_decision(
        self,
        decision: PairDecision,
        *,
        phone: str,
        amo_chat_id: Optional[str] = None,
        tg_user_id: Optional[int] = None,
        username: Optional[str] = None,
    ) -> str:
        """Delegate decision execution to the idempotent executor module."""
        if is_private_merge(decision, user_id=tg_user_id, phone=phone, username=username):
            return "skipped"
        gate = phone_match.pair_lease(self, decision, phone, amo_chat_id, tg_user_id, username)
        try:
            return await self._apply_pair(decision, phone=phone, amo_chat_id=amo_chat_id,
                                          tg_user_id=tg_user_id, username=username, gate=gate)
        except (PhoneLinkHeld, phone_match.claims.LeaseLost, phone_match.claims.UnconfirmedWrite):
            return "skipped"

    async def _apply_pair(self, decision, *, phone, amo_chat_id, tg_user_id, username, gate=None, held=None):
        if is_private_merge(decision, user_id=tg_user_id, phone=phone, username=username):
            return "skipped"
        if gate is None and await phone_match.check_pair(self, decision, phone, tg_user_id):
            if held and not held.posting:
                await held.arm()
        return await execute_pair_decision(
            self.crm, self.store, decision, phone=phone, amo_chat_id=amo_chat_id, gate=gate,
            tg_user_id=tg_user_id, username=username, dry_run=self.dry_run, loss_reason_id=self.loss_reason_id,
        )
