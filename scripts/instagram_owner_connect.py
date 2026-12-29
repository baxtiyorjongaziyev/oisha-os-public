"""Single-worker, read-only Instagram connection check. Never replace bot credentials."""
import os
import secrets
import time
from html import escape
from threading import Lock
from urllib.parse import urlencode

import requests
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.services.core.instagram.graph_version import graph_api_version

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
ROOT = "/instagram-connect/"
ORIGIN = "https://oisha.jonbranding.uz"
CALLBACK = ORIGIN + ROOT + "callback"
COOKIE = "__Host-oisha-ig-state"
SCOPES = "instagram_basic,instagram_manage_messages,pages_show_list,pages_manage_metadata"
_pending = {}
_lock = Lock()


@app.middleware("http")
async def privacy(request: Request, call_next):
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex, nofollow",
    })
    return response


def page(title, detail, action="Connect with Facebook", status=200):
    return HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Oisha · Instagram</title>
<style>body{{margin:0;background:#f4f6f8;color:#172334;font:18px/1.55 system-ui}}
main{{max-width:550px;margin:9vh auto;background:white;border:1px solid #dae1eb;
border-radius:22px;padding:clamp(24px,5vw,64px)}}b{{color:#1452be}}h1{{line-height:1.15}}
a{{display:inline-block;padding:14px 22px;border-radius:10px;background:#1452be;
color:white;text-decoration:none;font-weight:600}}small{{display:block;margin-top:26px;color:#465668}}</style>
<main><b>Oisha &nbsp; / &nbsp; Jon Branding</b><h1>{escape(title)}</h1><p>{escape(detail)}</p>
<a href="{ROOT}start">{escape(action)}</a>
<small>For the Jon Branding account administrator. The check does not save login tokens,
display customer messages or change the live connection.</small></main></html>""", status_code=status)


@app.get(ROOT)
def index():
    return page("Instagram Direct", "Sign in to verify the connected professional account and check access to its inbox.")


@app.get(ROOT + "start")
def start():
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    now = time.monotonic()
    with _lock:
        for key in [key for key, (_, expiry) in _pending.items() if expiry <= now]:
            del _pending[key]
        if len(_pending) >= 200:
            return page("Try again later", "Too many sign-in attempts.", status=429)
        _pending[state] = (nonce, now + 600)
    params = {"client_id": os.environ["META_APP_ID"], "redirect_uri": CALLBACK,
              "state": state, "scope": SCOPES, "response_type": "code"}
    target = f"https://www.facebook.com/{graph_api_version()}/dialog/oauth?"
    response = RedirectResponse(target + urlencode(params), status_code=302)
    response.set_cookie(COOKIE, nonce, max_age=600, secure=True, httponly=True, samesite="lax")
    return response


def consume(state, nonce):
    if not state.isascii() or not nonce.isascii():
        return False
    with _lock:
        entry = _pending.get(state)
        if not entry or not secrets.compare_digest(entry[0], nonce):
            return False
        del _pending[state]
        return entry[1] > time.monotonic()


def graph(path, token, **params):
    res = requests.get(f"https://graph.facebook.com/{graph_api_version()}/{path}",
                       headers={"Authorization": "Bearer " + token}, params=params,
                       timeout=12, allow_redirects=False)
    if res.status_code != 200:
        return {}
    return res.json()


def verify(code):
    from src.settings import settings

    secret = settings.META_APP_SECRET.get_secret_value()
    account = str(settings.META_INSTAGRAM_USER_ID)
    if not account.isdecimal():
        return False
    res = requests.post(f"https://graph.facebook.com/{graph_api_version()}/oauth/access_token",
                        data={"client_id": os.environ["META_APP_ID"], "client_secret": secret,
                              "redirect_uri": CALLBACK, "code": code}, timeout=12, allow_redirects=False)
    if res.status_code != 200:
        return False
    user = res.json()["access_token"]
    rows = graph("me/accounts", user, fields="id,instagram_business_account,access_token", limit=100)
    for row in rows.get("data", []):
        if str((row.get("instagram_business_account") or {}).get("id")) != account:
            continue
        page_id = str(row.get("id", ""))
        if not page_id.isdecimal():
            return False
        result = graph(page_id + "/conversations", row["access_token"], platform="instagram", fields="id", limit=1)
        return isinstance(result.get("data"), list)
    return False


@app.get(ROOT + "callback")
def callback(request: Request):
    query = request.query_params
    valid = consume(query.get("state", ""), request.cookies.get(COOKIE, ""))
    ok = False
    if valid and query.get("code") and not query.get("error"):
        try:
            ok = verify(query["code"])
        except (requests.RequestException, KeyError, ValueError, TypeError, AttributeError):
            ok = False
    if ok:
        response = page("Direct access verified", "The Jon Branding professional account is connected. "
                        "Instagram returned its inbox successfully.", "Check again")
    else:
        response = page("Access not verified", "Use the account administrator login and select the linked Page.",
                        "Try again", 403)
    response.delete_cookie(COOKIE, secure=True, httponly=True)
    return response
