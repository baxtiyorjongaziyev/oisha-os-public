"""Name search for the smaller lists. Deals are searched in lead_search.py."""
from __future__ import annotations

import json
import re

_APOSTROPHE = re.compile("[\u02bb\u02bc\u2018\u2019'`]")
_NAME = "EXISTS (SELECT 1 FROM json_each(?) w WHERE COALESCE(json_extract(payload,'$.name'),'') LIKE w.value ESCAPE '\\')"


def _patterns(text):
    # SQLite folds case for ASCII only, so Cyrillic and ʻ/ʼ names need their usual spellings.
    words = {text, text.lower(), text.upper(), text.capitalize(), text.title()}
    escaped = (w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words)
    # Any apostrophe finds any other one: people type ' where the name holds ʻ or ʼ.
    return json.dumps(sorted("%" + _APOSTROPHE.sub("_", w) + "%" for w in escaped), ensure_ascii=False)


def clause(kind, query):
    """Fixed SQL and bound parameters."""
    text = query.strip()
    if not text:
        return "1", []
    if kind == "leads":
        raise ValueError("use_lead_search")
    return _NAME, [_patterns(text)]
