"""Use the mirror row key and the embedded, typed lead ID together."""
# JSON true compares equal to 1 in SQLite. Check the types before the values.
_STATUS = """
CASE
  WHEN typeof({p}id)!='integer' OR {p}id<=0 OR NOT json_valid({p}payload) THEN 'invalid'
  WHEN json_type({p}payload,'$.id') IS NOT 'integer'
       OR json_extract({p}payload,'$.id') IS NOT {p}id THEN 'invalid'
  WHEN json_type({p}payload,'$.is_deleted')='true' THEN 'deleted'
  WHEN json_type({p}payload,'$.is_deleted') IS NOT NULL
       AND json_type({p}payload,'$.is_deleted')!='false' THEN 'invalid'
  ELSE 'matched'
END"""

# Fixed SQL aliases only. No request input is interpolated.
LINK_STATUS = _STATUS.format(p="l.")
LIVE_ROW = "(" + _STATUS.format(p="") + ")='matched'"
LIVE_ENTITY = "(" + _STATUS.format(p="e.") + ")='matched'"


def current(lead, lead_id):
    return (isinstance(lead, dict) and type(lead.get("id")) is int and lead["id"] == lead_id
            and lead_id > 0 and lead.get("is_deleted", False) is False)
