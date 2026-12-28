"""Canonical Team Roster static data model and verified staff registry."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional, Set, Tuple

from src.private_identity import private_int, private_list, private_phone, real_text

DEFAULT_DB_PATH = "data/crm_dialer.db"

# Explicitly excluded former staff and client names that must never be treated as active staff
EXCLUDED_NON_STAFF_SLUGS: Set[str] = {
    real_text("gammagul"),
    real_text("rhonur"),
    *private_list("excluded.non_staff_slugs"),
}


# Ishdan ketgan xodimlarning Telegram ID lari (2026-12-11). Ular jamoa roʻyxatida yoʻq;
# bu yerda faqat ularning chati mijoz deb CRM ga tushmasligi va davomatda
# nofaol qilinishi uchun turadi.
FORMER_STAFF_TG_IDS: Dict[int, str] = {
    private_int("former_staff.1.telegram_id"): real_text("Alfatoyiy Alfayor"),
    private_int("former_staff.2.telegram_id"): real_text("Betayor"),
}


@dataclass(frozen=True)
class StaffMember:
    slug: str
    name: str
    role: str  # admin, seller, specialist, finance, designer, marketing
    title: str
    tg_user_id: Optional[int] = None
    tg_username: str = ""
    phone: str = ""
    amocrm_user_id: Optional[int] = None
    moizvonki_emails: Tuple[str, ...] = field(default_factory=tuple)
    airtable_record_id: Optional[str] = None
    aliases: Tuple[str, ...] = field(default_factory=tuple)
    active: bool = True

    def tg_markdown_mention(self) -> str:
        """Return Markdown mention link `[Name](tg://user?id=...)` (+ @handle if present)."""
        base = f"[{self.name}](tg://user?id={self.tg_user_id})" if self.tg_user_id else self.name
        if self.tg_username:
            handle = self.tg_username if self.tg_username.startswith("@") else f"@{self.tg_username}"
            return f"{base} ({handle})"
        return base

    def tg_html_mention(self) -> str:
        """Return HTML mention link `<a href="tg://user?id=...">Name</a>`."""
        if self.tg_user_id:
            return f'<a href="tg://user?id={self.tg_user_id}">{self.name}</a>'
        if self.tg_username:
            return self.tg_username if self.tg_username.startswith("@") else f"@{self.tg_username}"
        return self.name


# Canonical Verified Staff Roster (2026-10-31)
CANONICAL_STAFF: Tuple[StaffMember, ...] = (
    StaffMember(
        slug="baxtiyorjon",
        name="Baxtiyorjon Gaziyev",
        role="admin",
        title="Rahbar (Owner & CEO)",
        tg_user_id=private_int("staff.baxtiyorjon.telegram_id"),
        tg_username="@baxtiyorjongaziyev",
        phone=private_phone("staff.baxtiyorjon.phone"),
        amocrm_user_id=private_int("staff.baxtiyorjon.amocrm_id"),
        moizvonki_emails=("jonbranding@agency.uz",),
        airtable_record_id="reccXjZIGIcRezKgB",
        aliases=("baxtiyorjon", "baxtiyor"),
    ),
    StaffMember(
        slug=real_text("tetamura"),
        name=real_text("Tetamura Tetaborova"),
        role="seller",
        title="Biznes assistent va sotuv menejeri",
        tg_user_id=private_int("staff.tetamura.telegram_id"),
        tg_username=real_text("@teta_yordamchi"),
        phone=private_phone("staff.tetamura.phone"),
        amocrm_user_id=private_int("staff.tetamura.amocrm_id"),
        moizvonki_emails=(real_text("tetamura@jonbranding.uz"),),
        airtable_record_id="rec8fmSHRpZi5Rx9N",
        aliases=(real_text("tetamura"), real_text("tetanura"), real_text("tetamura tetarullayevna")),
    ),
    StaffMember(
        slug=real_text("sigmona"),
        name=real_text("Sigmona Sigmayeva"),
        role="seller",
        title="Sotuv menejeri (Closer)",
        tg_user_id=private_int("staff.sigmona.telegram_id"),
        tg_username=real_text("@SigmonJonbranding"),
        phone=private_phone("staff.sigmona.phone"),
        amocrm_user_id=9000001,
        moizvonki_emails=(real_text("sigmona@jonbranding.uz"),),
        airtable_record_id="recDbMupPcviBctAd",
        aliases=(real_text("sigmona"), real_text("sigmon"), real_text("sigmoma"), real_text("sigmonjonbranding"), real_text("sigmonmenejer"), *private_list("staff.sigmona.extra_aliases")),
    ),
    StaffMember(
        slug=real_text("omeganzerin"),
        name=real_text("Omeganzerin Omegayodova"),
        role="seller",
        title="Sotuv menejeri (Closer)",
        tg_user_id=private_int("staff.omeganzerin.telegram_id"),
        tg_username=real_text("@OmeganzerinJonbranding"),
        phone=private_phone("staff.omeganzerin.phone"),
        amocrm_user_id=9000002,
        moizvonki_emails=(real_text("omeganzerin@jonbranding.uz"),),
        airtable_record_id="recndwD6R8Wk3CNtY",
        aliases=(real_text("omeganzerin"), real_text("omeganzerim"), real_text("omegan"), real_text("omeganzerinjonbranding")),
    ),
    StaffMember(
        slug=real_text("kappanboy"),
        name=real_text("Kappanboy Gaziyev"),
        role="specialist",
        title="Patent va brend himoyasi mutaxassisi",
        tg_user_id=private_int("staff.kappanboy.telegram_id"),
        tg_username=real_text("@kappan_kappayo"),
        phone=private_phone("staff.kappanboy.phone"),
        amocrm_user_id=9000003,
        airtable_record_id="recPi9SROzJNK8SX7",
        aliases=(real_text("kappanboy"), real_text("kappan"), real_text("kappan_kappayo")),
    ),
    StaffMember(
        slug=real_text("lambdina"),
        name=real_text("Lambdina"),
        role="specialist",
        title="Loyiha menejeri (PM)",
        tg_user_id=private_int("staff.lambdina.telegram_id"),
        phone=private_phone("staff.lambdina.phone"),
        aliases=(real_text("lambdina"),),
    ),
    StaffMember(
        slug=real_text("epsigul"),
        name=real_text("Epsigul"),
        role="finance",
        title="Moliyachi (Hisobchi)",
        tg_user_id=private_int("staff.epsigul.telegram_id"),
        tg_username=real_text("@jb_moliya"),
        phone=private_phone("staff.epsigul.phone"),
        aliases=(real_text("epsigul"), real_text("epsigul epsilovna"), real_text("jb_moliya")),
    ),
)

_BY_SLUG: Dict[str, StaffMember] = {m.slug: m for m in CANONICAL_STAFF}
