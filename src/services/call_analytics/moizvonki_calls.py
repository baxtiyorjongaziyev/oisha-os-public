"""Read paginated Moizvonki call history."""
import time
from typing import List, Optional

import requests

PAGE_SIZE = 100


def _api_url(domain: str) -> str:
    domain = (domain or "jonbrandingagency.moizvonki.ru").replace("https://", "").strip("/")
    if "." not in domain:
        domain += ".moizvonki.ru"
    return f"https://{domain}/api/v1"


def fetch_calls(
    email: str, api_key: str, from_ts: int, to_ts: int, domain: str = "",
    deadline: Optional[float] = None, *, single_page: bool = False,
) -> List[dict]:
    """Admin nomidan barcha xodimlar qoʻngʻiroqlarini sahifalab oladi."""
    url = _api_url(domain)
    calls: List[dict] = []
    offset = 0
    while True:
        payload = {
            "user_name": email,
            "api_key": api_key,
            "action": "calls.list",
            "from_date": from_ts,
            "to_date": to_ts,
            "max_results": PAGE_SIZE,
            "from_offset": offset,
            "supervised": 1,
        }
        timeout = 60.0
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout <= 0:
                raise TimeoutError("Moizvonki calls.list umumiy muddati tugadi")
        resp = requests.post(url, json=payload, timeout=timeout, allow_redirects=not single_page)
        if resp.status_code != 200:
            raise RuntimeError(f"Moizvonki calls.list http={resp.status_code}")
        data = resp.json()
        batch = data.get("results") or []
        if single_page:
            # A partial window cannot establish a unique recording match.
            if data.get("results_remains") not in (None, False, 0, "0") or not isinstance(batch, list):
                return []
            return batch
        calls.extend(batch)
        next_offset = data.get("results_next_offset") or 0
        if not batch or not data.get("results_remains") or next_offset <= offset:
            break
        offset = next_offset
    return calls
