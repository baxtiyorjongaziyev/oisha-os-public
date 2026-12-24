"""Phone Hunter package: context-aware phone extraction, amoCRM binding, and seller follow-up."""
from src.services.core.crm.phone_hunter.alert_store import (
    find_lead_by_prompt_msg,
    mark_phone_resolved,
    record_seller_prompt,
    should_remind_seller,
)
from src.services.core.crm.phone_hunter.amo_binder import (
    BindResult,
    apply_ownership_to_amocrm,
    bind_phone_to_lead,
    collect_recent_dm_turns,
    find_sender_open_deal,
    find_target_card_by_hint,
)
from src.services.core.crm.phone_hunter.context_extractor import (
    OWNER_DEAL_CONTACT,
    OWNER_IGNORE,
    OWNER_OTHER_CARD,
    OWNER_SELF,
    ChatTurn,
    PhoneOwnership,
    SharedContactMeta,
    classify_phones_in_context,
    extract_candidate_phones,
    extract_shared_contact,
    format_e164_uz,
    has_potential_phone_signal,
    scan_chat_history_for_phones,
)
from src.services.core.crm.phone_hunter.dm_hook import (
    process_dm_phone_event,
    recover_phone_from_dm_history,
)
from src.services.core.crm.phone_hunter.scanner import (
    PhoneHuntSummary,
    resolve_deal_seller,
    scan_and_enrich_missing_phones,
)
from src.services.core.crm.phone_hunter.seller_notify import (
    UNASSIGNED_SELLER_KEY,
    notify_assigned_seller,
    notify_unassigned_missing_phone,
)

__all__ = [
    "BindResult",
    "ChatTurn",
    "OWNER_DEAL_CONTACT",
    "OWNER_IGNORE",
    "OWNER_OTHER_CARD",
    "OWNER_SELF",
    "PhoneHuntSummary",
    "PhoneOwnership",
    "SharedContactMeta",
    "UNASSIGNED_SELLER_KEY",
    "apply_ownership_to_amocrm",
    "bind_phone_to_lead",
    "classify_phones_in_context",
    "collect_recent_dm_turns",
    "extract_candidate_phones",
    "extract_shared_contact",
    "find_lead_by_prompt_msg",
    "find_sender_open_deal",
    "find_target_card_by_hint",
    "format_e164_uz",
    "has_potential_phone_signal",
    "mark_phone_resolved",
    "notify_assigned_seller",
    "notify_unassigned_missing_phone",
    "process_dm_phone_event",
    "record_seller_prompt",
    "recover_phone_from_dm_history",
    "resolve_deal_seller",
    "scan_and_enrich_missing_phones",
    "scan_chat_history_for_phones",
    "should_remind_seller",
]
