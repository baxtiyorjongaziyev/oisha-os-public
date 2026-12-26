"""Board search: deal name, or the name and phone of a contact linked to the deal."""
from __future__ import annotations

import json
import re

MIN_PHONE_DIGITS = 5
_APOSTROPHE = re.compile("[\u02bb\u02bc\u2018\u2019'`]")
_NAME = "EXISTS (SELECT 1 FROM json_each(?) w WHERE COALESCE(json_extract({col},'$.name'),'') LIKE w.value ESCAPE '\\')"
_PHONE_VALUE = "json_extract(v.value,'$.value')"
for _mark in " -().+":
    _PHONE_VALUE = f"REPLACE({_PHONE_VALUE},'{_mark}','')"
_PHONE = f""" OR EXISTS (SELECT 1 FROM json_each(c.payload,'$.custom_fields_values') f,
        json_each(f.value,'$.values') v
        WHERE json_extract(f.value,'$.field_code')='PHONE' AND {_PHONE_VALUE} LIKE ?)"""  # nosec B608 - fixed SQL text, the searched value is bound
_CONTACT = """ OR id IN (SELECT l.id FROM parallel_crm_entities l CROSS JOIN
        json_each(l.payload,'$._embedded.contacts') link
        CROSS JOIN parallel_crm_entities c ON c.kind='contacts' AND c.id=json_extract(link.value,'$.id')
        WHERE l.kind='leads' AND COALESCE(json_extract(c.payload,'$.is_deleted'),0)=0
        AND ({match}))"""


def _patterns(text):
    # SQLite folds case for ASCII only, so Cyrillic and ʻ/ʼ names need their usual spellings.
    words = {text, text.lower(), text.upper(), text.capitalize(), text.title()}
    escaped = (w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") for w in words)
    # Any apostrophe finds any other one: people type ' where the name holds ʻ or ʼ.
    return json.dumps(sorted("%" + _APOSTROPHE.sub("_", w) + "%" for w in escaped), ensure_ascii=False)


def clause(kind, query):
    """Fixed SQL and bound parameters. The caller still applies the seller scope to the deal."""
    text = query.strip()
    if not text:
        return "1", []
    names = _patterns(text)
    if kind != "leads":
        return _NAME.format(col="payload"), [names]
    match, params = _NAME.format(col="c.payload"), [names, names]
    number = re.sub(r"[\s().+-]", "", text)
    if number.isascii() and number.isdigit() and len(number) >= MIN_PHONE_DIGITS:
        match += _PHONE
        params.append("%" + number + "%")
    return "(" + _NAME.format(col="payload") + _CONTACT.format(match=match) + ")", params
