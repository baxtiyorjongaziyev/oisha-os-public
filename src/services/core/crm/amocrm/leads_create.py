"""
Lead creation operations for AmoCRM.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import requests
import structlog
from .phone_lookup import PhoneLookupError, guard_write
from ..parallel.manual import created_id
from src.services.core.crm.amocrm.auth import retry_with_backoff
from src.services.core.crm.amocrm.phone_format import normalize_amocrm_phone
from src.services.core.crm.amocrm_pipeline_config import SALES_NEW_STATUS_ID, SALES_PIPELINE_ID

logger = structlog.get_logger()


def _retry_rejected_fields(url, headers, lead_data):
    """Only called after an explicit 400. Keep Meta attribution if other fields fail."""
    from src.services.core.instagram.leadgen_custom_fields import FIELD_META_LEAD_ID

    fields = lead_data["custom_fields_values"]
    source = [f for f in fields if isinstance(f, dict) and f.get("field_id") == FIELD_META_LEAD_ID]
    fallback = dict(lead_data)
    if len(source) == 1 and len(fields) > 1:
        fallback["custom_fields_values"] = source
        response = requests.post(url, headers=headers, json=[fallback], timeout=30)
        if response.status_code != 400:
            return response
    minimal = {key: value for key, value in lead_data.items() if key != "custom_fields_values"}
    return requests.post(url, headers=headers, json=[minimal], timeout=30)


class AmoCRMLeadsCreateMixin:
    """Methods for creating and ensuring leads in AmoCRM."""

    @retry_with_backoff(max_retries=3, initial_delay=1)
    def create_lead_for_contact(
        self,
        contact_id: int,
        lead_name: str,
        price: int = 0,
        pipeline_id: Optional[int] = None,
        status_id: Optional[int] = None,
        custom_fields: Optional[List[Dict[str, Any]]] = None,
        *,
        allow_field_fallback: bool = True,
        strict_receipt: bool = False,
    ) -> Optional[int]:
        """Kontaktga biriktirilgan yangi bitim yaratish."""
        self._load_token()
        url = f"{self.base_url}/api/v4/leads"

        lead_data: Dict[str, Any] = {
            "name": lead_name,
            "price": price,
            "_embedded": {"contacts": [{"id": contact_id}]},
        }

        if pipeline_id:
            lead_data["pipeline_id"] = pipeline_id
        if status_id:
            lead_data["status_id"] = status_id
        if custom_fields:
            lead_data["custom_fields_values"] = custom_fields

        options = {"allow_redirects": False} if strict_receipt else {}
        try:
            response = requests.post(
                url, headers=self._get_headers(), json=[lead_data], timeout=30, **options
            )
            if response.status_code == 401 and self.refresh_token():
                response = requests.post(
                    url, headers=self._get_headers(), json=[lead_data], timeout=30, **options
                )
            if response.status_code in [200, 201]:
                lead_id = created_id(response.json(), "leads", strict=strict_receipt)
                logger.info(
                    f"[AMOCRM LEAD CREATED] ID: {lead_id} for contact {contact_id}"
                )
                return lead_id
            if allow_field_fallback and response.status_code == 400 and "custom_fields_values" in lead_data:
                logger.warning("[AMOCRM LEAD RETRY] HTTP 400, reducing custom fields")
                retry_resp = _retry_rejected_fields(url, self._get_headers(), lead_data)
                if retry_resp.status_code in [200, 201]:
                    lead_id = (
                        retry_resp.json()
                        .get("_embedded", {})
                        .get("leads", [{}])[0]
                        .get("id")
                    )
                    logger.info(
                        f"[AMOCRM LEAD CREATED FALLBACK] ID: {lead_id} with reduced custom fields for contact {contact_id}"
                    )
                    return lead_id
                response = retry_resp
            from ..parallel.intake import rejected
            rejected(response.status_code)
            logger.error(
                f"[AMOCRM LEAD CREATE FAILED] Status: {response.status_code}, Body: {response.text}"
            )
            return None
        except Exception as e:
            logger.error(f"[AMOCRM LEAD CREATE ERROR] {e}")
            return None

    @guard_write
    async def create_lead(
        self,
        name: str,
        phone: str,
        price: int = 0,
        pipeline_id: Optional[int] = None,
        status_id: Optional[int] = None,
        custom_fields: Optional[List[Dict[str, Any]]] = None,
        *,
        separate_contact: bool = False,
        allow_replay: bool = True,
    ) -> Optional[int]:
        """Telefon raqam orqali kontaktni qidiradi (yoki yaratadi) va unga bitim ochadi."""
        from src.services.core.crm.phone_blacklist import is_excluded_phone

        if is_excluded_phone(phone):
            logger.info("[AMOCRM] Skipping lead creation for blacklisted phone: %s", phone)
            return None

        formatted_phone = normalize_amocrm_phone(phone)
        from ..parallel.intake import accept
        payload = dict(name=name, phone=formatted_phone, price=price, pipeline_id=pipeline_id,
                       status_id=status_id, custom_fields=custom_fields)
        # Keep the reservation fingerprint stable across the rollout.
        return await accept(self, payload, lambda: self._publish_phone_lead(
            **payload, separate_contact=separate_contact), manual=separate_contact, allow_replay=allow_replay)

    async def _publish_phone_lead(self, name, phone, price, pipeline_id, status_id, custom_fields,
                                  *, separate_contact=False):
        formatted_phone = phone
        from ..parallel.intake import ContactLookupUnavailable, mark_lookup_failed, separate_contact_created
        contact = None
        if not separate_contact:
            try:
                contact = await asyncio.to_thread(self.get_contact_by_phone, formatted_phone)
            except PhoneLookupError:
                mark_lookup_failed()
                raise
            except ContactLookupUnavailable:
                return None

        if not contact:
            contact_id = await asyncio.to_thread(
                self.create_contact, name, formatted_phone, **({"strict_receipt": True} if separate_contact else {})
            )
            if type(contact_id) is not int or contact_id <= 0:
                logger.error(f"[AMOCRM] Kontakt yaratib boʻlmadi: {formatted_phone}")
                return None
            # A refused deal after a successful contact POST is not safe to repeat.
            separate_contact_created(contact_id)
        else:
            contact_id = contact.get("id")

        return await asyncio.to_thread(
            self.create_lead_for_contact,
            contact_id=contact_id,
            lead_name=f"{name} ({formatted_phone})",
            price=price,
            pipeline_id=pipeline_id,
            status_id=status_id,
            custom_fields=custom_fields,
            **({"allow_field_fallback": False, "strict_receipt": True} if separate_contact else {}),
        )

    async def create_standalone_lead(
        self,
        name: str,
        price: int = 0,
        pipeline_id: Optional[int] = None,
        status_id: Optional[int] = None,
        custom_fields: Optional[List[Dict[str, Any]]] = None,
        tags: Optional[List[str]] = None,
        note: Optional[str] = None,
    ) -> Optional[int]:
        """Kontaktsiz to'g'ridan-to'g'ri mustaqil bitim (lead) ochadi."""
        from ..parallel.intake import accept
        payload = dict(name=name, price=price, pipeline_id=pipeline_id, status_id=status_id,
                       custom_fields=custom_fields, tags=tags, note=note)
        return await accept(self, payload, lambda: self._publish_standalone(**payload))

    async def _publish_standalone(self, name, price, pipeline_id, status_id, custom_fields, tags, note):
        self._load_token()
        url = f"{self.base_url}/api/v4/leads"

        lead_data: Dict[str, Any] = {
            "name": name,
            "price": price,
        }

        if pipeline_id:
            lead_data["pipeline_id"] = pipeline_id
        if status_id:
            lead_data["status_id"] = status_id
        if custom_fields:
            lead_data["custom_fields_values"] = custom_fields
        if tags:
            lead_data["_embedded"] = {"tags": [{"name": t} for t in tags]}

        try:
            response = await asyncio.to_thread(
                requests.post,
                url,
                headers=self._get_headers(),
                json=[lead_data],
                timeout=30,
            )
            if response.status_code in [200, 201]:
                lead_id = (
                    response.json()
                    .get("_embedded", {})
                    .get("leads", [{}])[0]
                    .get("id")
                )
                logger.info(
                    f"[AMOCRM STANDALONE LEAD CREATED] ID: {lead_id} Name: {name}"
                )
                if note and lead_id:
                    await asyncio.to_thread(
                        self.add_lead_note, int(lead_id), str(note)
                    )
                return lead_id
            if response.status_code == 400 and "custom_fields_values" in lead_data:
                logger.warning("[AMOCRM STANDALONE RETRY] HTTP 400, reducing custom fields")
                retry_resp = await asyncio.to_thread(
                    _retry_rejected_fields, url, self._get_headers(), lead_data
                )
                if retry_resp.status_code in [200, 201]:
                    lead_id = (
                        retry_resp.json()
                        .get("_embedded", {})
                        .get("leads", [{}])[0]
                        .get("id")
                    )
                    logger.info(
                        f"[AMOCRM STANDALONE LEAD CREATED FALLBACK] ID: {lead_id} with reduced custom fields"
                    )
                    if note and lead_id:
                        await asyncio.to_thread(
                            self.add_lead_note, int(lead_id), str(note)
                        )
                    return lead_id
                response = retry_resp
            from ..parallel.intake import rejected
            rejected(response.status_code)
            logger.error(
                f"[AMOCRM STANDALONE LEAD FAILED] Status: {response.status_code}, Body: {response.text}"
            )
            return None
        except Exception as e:
            logger.error(f"[AMOCRM STANDALONE LEAD ERROR] {e}")
            return None

    @guard_write
    async def ensure_lead(
        self,
        name: str,
        phone: str,
        note: Optional[str] = None,
        pipeline_id: Optional[int] = None,
        status_id: Optional[int] = None,
        custom_fields: Optional[List[Dict[str, Any]]] = None,
        reuse_pipeline_id: Optional[int] = None,
    ) -> Optional[int]:
        """Mavjud aktiv bitimni qidiradi, boʻlmasa yangisini ochadi.

        `reuse_pipeline_id` berilsa, faqat shu voronkadagi aktiv bitim qayta ishlatiladi.
        """
        formatted_phone = normalize_amocrm_phone(phone)
        if reuse_pipeline_id is None:
            existing_lead = await asyncio.to_thread(
                self.find_active_lead_by_phone, formatted_phone
            )
        else:
            existing_lead = await asyncio.to_thread(
                self.find_active_lead_by_phone, formatted_phone, reuse_pipeline_id
            )
        if existing_lead:
            lead_id = existing_lead.get("id")
            logger.info(
                f"[AMOCRM ENSURE LEAD] Mavjud aktiv bitim topildi: {lead_id}"
            )
            if note:
                await asyncio.to_thread(self.add_lead_note, lead_id, note)
            return lead_id

        lead_id = await self.create_lead(
            name=name,
            phone=formatted_phone,
            pipeline_id=pipeline_id or SALES_PIPELINE_ID,
            status_id=status_id or SALES_NEW_STATUS_ID,
            custom_fields=custom_fields,
            # A past receipt cannot override the fresh negative active-deal lookup.
            allow_replay=False,
        )
        if lead_id and note:
            await asyncio.to_thread(self.add_lead_note, lead_id, note)

        return lead_id
