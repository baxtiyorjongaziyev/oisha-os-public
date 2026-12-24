"""STT proper-noun prompt hints and deterministic spelling normalization.

Prevents STT (Gemini / Whisper) from garbling or translating key company,
founder, and manager names — especially Omeganzerin,
Jon Branding Agentligi, and Baxtiyorjon Gaziyev.
"""
from __future__ import annotations

import re
from src.private_identity import private_phone, real_text

_OMEGANZERIN_PHONE = private_phone("staff.omeganzerin.phone")
OMEGANZERIN_PHONE_DIGITS = _OMEGANZERIN_PHONE.lstrip("+")
_OMEGANZERIN_LOCAL_DIGITS = OMEGANZERIN_PHONE_DIGITS[-9:]

STT_PROPER_NOUNS_PROMPT = (
    real_text("- ATOQLI OTLAR VA BREND NOMLARI (TARJIMA QILMANG, BUZMANG):\n"
    "  * \"Omeganzerin\" (toʻliq ismi: Omeganzerin Omegayodova) — hech qachon "
    "\"Omegan zerim\", \"Omeganzerim\" yoki boshqa soʻzga buzmang.\n"
    "  * \"Jon Branding Agentligi\" — hech qachon \"John Branding Agency\", "
    "\"Djon Branding\" yoki ingliz/rus tiliga tarjima qilmang.\n"
    "  * \"Baxtiyorjon Gaziyev\" — hech qachon \"Baxtiyor Gaziev\", "
    "\"Bakhtiyor Gaziev\" yoki boshqa shaklda tarjima qilmang.")
)


def _digits_only(phone: str) -> str:
    return "".join(ch for ch in (phone or "") if ch.isdigit())


def is_omeganzerin_phone(phone: str) -> bool:
    """Return True if *phone* matches Omeganzerin's work line."""
    digits = _digits_only(phone)
    if not digits or not OMEGANZERIN_PHONE_DIGITS:
        return False
    return digits == OMEGANZERIN_PHONE_DIGITS or digits.endswith(_OMEGANZERIN_LOCAL_DIGITS)


def build_caller_stt_context(caller_phone: str = "", manager_name: str = "") -> str:
    """Return extra STT prompt guidance when the caller/manager is Omeganzerin."""
    is_omegan_manager = real_text("omegan") in (manager_name or "").lower()
    if not (is_omeganzerin_phone(caller_phone) or is_omegan_manager):
        return ""
    return (
        real_text("\n- QOʻNGʻIROQ MENEJERI KONTEKSTI: Bu qoʻngʻiroq "
        f"{_OMEGANZERIN_PHONE or 'menejer'} raqamidan "
        "(menejer: Omeganzerin Omegayodova) amalga oshirilgan. Menejer oʻzini "
        "tanishtirganda ismini aynan \"Omeganzerin\" deb yozing — hech qachon buzmang.")
    )


_UZ_SUFFIX = r"(?:'|ʼ|ʻ)?(ning|ga|da|dan|ni|si|miz|man|xon)?"

_NAME_NORMALIZATION_RULES: tuple[tuple[str, str], ...] = (
    # Owner standarti (2026-10-09): 'Sigmomajon' demasin, 'Sigmon' desin.
    (real_text(r"(?<!@)\bSigmomajon('?)(ning|ga|da|dan|ni|si|miz)?\b(?!@)"), real_text(r"Sigmon\1\2")),
    (real_text(r"(?<!@)\bSigmomaxon('?)(ning|ga|da|dan|ni|si|miz)?\b(?!@)"), real_text(r"Sigmon\1\2")),
    (real_text(r"(?<!@)\bSigmom('?)(ning|ga|da|dan|ni|si|miz)?\b(?!@)"), real_text(r"Sigmon\1\2")),
    (real_text(r"(?<!@)\bSigmoma('?)(ning|ga|da|dan|ni|si|miz)?\b(?!@)"), real_text(r"Sigmon\1\2")),
    (real_text(r"(?<!@)\bSigmona('?)(ning|ga|da|dan|ni|si|miz)?\b(?!@)"), real_text(r"Sigmon\1\2")),
    # Omeganzerin — STT buzilishlari (Omeganzerim, Omegan zerim, kirillcha va h.k.)
    (
        real_text(rf"(?<!@)\b(?:Omegan[\s\-]+(?:zerin|zerim)|Omeganzerim|Омеган[\s\-]*(?:зерин|зерим)){_UZ_SUFFIX}\b(?!@)"),
        real_text(r"Omeganzerin\1"),
    ),
    # Jon Branding Agentligi — inglizcha/ruscha tarjima yoki imlo buzilishlari
    (
        rf"(?<!@)\b(?:(?:John|Jon|Djon)\s+Brand(?:ing)?\s+(?:Agency|Agentligi)|"
        rf"(?:Jon|John|Djon)\s+brending\s+agentligi|"
        rf"(?:Джон|Жон)\s+Брендинг\s+(?:Агентлиги|Агентство)){_UZ_SUFFIX}\b(?!@)",
        r"Jon Branding Agentligi\1",
    ),
    # Baxtiyorjon Gaziyev — tarjima yoki qisqartirilgan/ruscha shakllar
    (
        rf"(?<!@)\b(?:(?:Baxtiyorjon|Baxtiyor|Bakhtiyorjon|Bakhtiyor|Bahtiyorjon|Bahtiyor)\s+"
        rf"(?:Gaziyev|Gaziev|Gʻoziyev|Goziyev|G\x27oziyev)|"
        rf"(?:Бахтиёржон|Бахтиёр)\s+(?:Газиев|Ғозиев)){_UZ_SUFFIX}\b(?!@)",
        r"Baxtiyorjon Gaziyev\1",
    ),
)


def normalize_name_spellings(text: str) -> str:
    """Normalize known team, founder, and agency proper-noun STT distortions."""
    if not text:
        return text
    for pattern, repl in _NAME_NORMALIZATION_RULES:
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    return text
