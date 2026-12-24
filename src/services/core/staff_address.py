"""Display names for staff-facing messages, without touching account handles."""
import re

from src.private_identity import real_text

_SIGMON_ADDRESS = re.compile(
    real_text(r"(?<![\w@/])(?:(?:sigmon|sigmom)a?[\s‐‑–—-]?" r"jon|сигмонжон)(?![\w@/])"),
    re.IGNORECASE,
)


def normalize_staff_address(text: str) -> str:
    """Keep the staff member's chosen short name in generated messages."""
    return _SIGMON_ADDRESS.sub(real_text("Sigmon"), text)
