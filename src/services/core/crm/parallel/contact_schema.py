"""What a card may ask for on the deal's contacts, with one strict phone format."""
from __future__ import annotations

import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

MAX_ID = 2**53 - 1  # the browser reads IDs as numbers
MAX_PHONES = 20
BAD_PHONE = ("Raqamni toʻliq yozing. Oʻzbekiston raqami 9 xonali boʻladi, "
             "chet el raqami + va davlat kodi bilan boshlanadi.")


def clean_phone(value: str) -> str:
    """One full number as ``+digits``. Never guess the country of a foreign number."""
    # Late: the amocrm package itself loads this package's schema.
    from ..amocrm.phone_format import UZ_PHONE_PREFIXES, has_phone_syntax, normalize_amocrm_phone

    if not isinstance(value, str) or not has_phone_syntax(value):
        raise ValueError(BAD_PHONE)
    text = value.strip()
    # "+44 (0)20 ...": the bracketed trunk zero is not dialled from abroad.
    if text.lstrip("(").startswith(("+", "00")):
        text = re.sub(r"\(0\)", "", text)
    number = normalize_amocrm_phone(text)
    digits = re.sub(r"[^0-9]", "", number)
    if not number.lstrip("(").startswith("+"):
        if not digits.startswith("00"):
            raise ValueError(BAD_PHONE)
        digits = digits[2:]
    if digits.startswith("998"):
        valid = len(digits) == 12 and digits[3:5] in UZ_PHONE_PREFIXES
    elif digits.startswith("7"):
        valid = len(digits) == 11
    else:
        valid = 10 <= len(digits) <= 15 and digits[0] != "0"
    if not valid:
        raise ValueError(BAD_PHONE)
    return "+" + digits


Phone = Annotated[str, Field(min_length=1, max_length=40), AfterValidator(clean_phone)]
Name = Annotated[str, Field(min_length=1, max_length=255, pattern=r"\S"), AfterValidator(str.strip)]


class PhoneChange(BaseModel):
    """Replace one stored value, or add a number when ``old`` is null. Nothing is removed."""
    model_config = ConfigDict(extra="forbid", strict=True)
    old: str | None = Field(min_length=1, max_length=256)
    new: Phone


class ContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(gt=0, le=MAX_ID)
    seen_at: int = Field(ge=0, le=MAX_ID)  # the contact's updated_at on the author's screen
    name: Name | None = None
    phones: list[PhoneChange] | None = Field(default=None, min_length=1, max_length=MAX_PHONES)

    @model_validator(mode="after")
    def has_change(self):
        changes = self.model_fields_set - {"id", "seen_at"}
        if not changes or any(getattr(self, key) is None for key in changes):
            raise ValueError("At least one non-null contact change is required")
        return self


class ContactAdd(BaseModel):
    """``name`` creates a contact, ``contact_id`` attaches the one that has this number."""
    model_config = ConfigDict(extra="forbid", strict=True)
    phone: Phone
    name: Name | None = None
    contact_id: int | None = Field(default=None, gt=0, le=MAX_ID)

    @model_validator(mode="after")
    def one_source(self):
        chosen = self.model_fields_set - {"phone"}
        if len(chosen) != 1 or getattr(self, next(iter(chosen))) is None:
            raise ValueError("Send either a name or an existing contact")
        return self
