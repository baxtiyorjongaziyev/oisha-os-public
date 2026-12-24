"""Fixed site operations for the authenticated JonBranding backend only."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime

from src import local_storage


def _text(value, limit=512):
    return isinstance(value, str) and 0 < len(value) <= limit and "\x00" not in value


def _optional(value):
    return value is None or value == "" or _text(value, 4096)


def _positive(value):
    return type(value) is int and 0 < value <= 2**53 - 1


def _nullable_id(value):
    return value is None or _positive(value)


def _timestamp(value):
    if not _text(value, 40):
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def _document(value):
    if not _text(value, 65_536):
        return False
    try:
        return isinstance(json.loads(value), dict)
    except (RecursionError, ValueError):
        return False


def _payload(value):
    return _text(value, 16_384)


# Keep these amounts aligned with jonbranding-web/src/lib/affiliate/payouts.ts.
_AMOUNTS = {
    "naming": 500_000, "logo": 500_000, "patent": 500_000,
    "packaging": 800_000, "full_branding": 1_200_000,
}

_OPERATIONS = {
    "health.ping": (
        """SELECT 1 AS ok, count(*) AS pending, max(created_at) AS newest FROM failed_leads
           WHERE status='pending' AND integration='amocrm' AND amocrm_lead_id IS NULL
           HAVING 6=(SELECT count(*) FROM sqlite_schema WHERE type='table' AND name IN
           ('affiliates','referrals','payouts','failed_leads','rate_limits','oauth_tokens'))""",
        (),
    ),
    "affiliate.byPromo": (
        "SELECT * FROM affiliates WHERE promo_code=? LIMIT 1", (_text,),
    ),
    "affiliate.byToken": (
        "SELECT * FROM affiliates WHERE access_token=? LIMIT 1", (_text,),
    ),
    "affiliate.byPhone": (
        "SELECT * FROM affiliates WHERE phone=? LIMIT 1", (_text,),
    ),
    "affiliate.promoExists": (
        "SELECT id FROM affiliates WHERE promo_code=? LIMIT 1", (_text,),
    ),
    "affiliate.create": (
        """INSERT INTO affiliates
           (id,full_name,phone,telegram_username,promo_code,access_token,created_at)
           VALUES (?,?,?,?,?,?,?)""",
        (_text, _text, _text, _optional, _text, _text, _timestamp),
    ),
    "referral.create": (
        """INSERT INTO referrals
           (id,affiliate_id,amocrm_lead_id,lead_name,lead_phone,service_hint,status,created_at)
           VALUES (?,?,?,?,?,?,'new',?)""",
        (_text, _text, _nullable_id, _text, lambda x: x == "" or _text(x), _optional, _timestamp),
    ),
    "referral.byLead": (
        "SELECT * FROM referrals WHERE amocrm_lead_id=? LIMIT 1", (_positive,),
    ),
    "referral.won": (
        "UPDATE referrals SET status='won', won_at=? WHERE id=? AND status!='won'",
        (_timestamp, _text),
    ),
    "referral.lost": (
        "UPDATE referrals SET status='lost' WHERE id=?", (_text,),
    ),
    "referral.byAffiliate": (
        "SELECT * FROM referrals WHERE affiliate_id=? ORDER BY created_at DESC", (_text,),
    ),
    "payout.byReferral": (
        "SELECT * FROM payouts WHERE referral_id=? LIMIT 1", (_text,),
    ),
    "payout.create": (
        """INSERT INTO payouts (id,referral_id,affiliate_id,service,amount,paid,created_at)
           SELECT :p1,id,affiliate_id,:p4,:p5,0,:p6 FROM referrals
           WHERE id=:p2 AND affiliate_id=:p3 AND status IN ('new','won')""",
        (_text, _text, _text, _text, _positive, _timestamp),
    ),
    "payout.byAffiliate": (
        "SELECT * FROM payouts WHERE affiliate_id=?", (_text,),
    ),
    "payout.list": (
        """SELECT p.id,p.referral_id,p.affiliate_id,p.service,p.amount,p.paid,p.paid_at,p.created_at,
           a.promo_code AS affiliate_promo_code,a.full_name AS affiliate_name,r.lead_name
           FROM payouts p LEFT JOIN affiliates a ON p.affiliate_id=a.id
           LEFT JOIN referrals r ON p.referral_id=r.id
           WHERE :p1='all' OR p.paid=(:p1='paid') ORDER BY p.created_at DESC""",
        (lambda x: x in ("all", "paid", "unpaid"),),
    ),
    "payout.markPaid": (
        "UPDATE payouts SET paid=1,paid_at=? WHERE id=? AND paid=0", (_timestamp, _text),
    ),
    "admin.affiliates": (
        "SELECT id,full_name,phone,promo_code,created_at FROM affiliates ORDER BY created_at DESC", (),
    ),
    "admin.referrals": ("SELECT affiliate_id FROM referrals", ()),
    "admin.payouts": ("SELECT affiliate_id,amount FROM payouts", ()),
    "failed.enqueue": (
        """INSERT INTO failed_leads
           (event_id,lead_data,status,integration,error_message,error_status,error_detail,
            error_type,created_at,updated_at)
           VALUES (?,?,'pending','amocrm',?,?,?,?,?,?)
           ON CONFLICT(event_id) DO UPDATE SET
             error_message=excluded.error_message,error_status=excluded.error_status,
             error_detail=excluded.error_detail,error_type=excluded.error_type,
             updated_at=excluded.updated_at
           WHERE status='pending' AND integration='amocrm' AND amocrm_lead_id IS NULL""",
        (_text, _document, _payload, _nullable_id,
         lambda x: x is None or _payload(x), _optional, _timestamp, _timestamp),
    ),
    # One statement claims the batch. A lost reply needs reconciliation, never blind redelivery.
    "failed.pending": (
        """UPDATE failed_leads SET status='processing',updated_at=CURRENT_TIMESTAMP
           WHERE event_id IN (
             SELECT event_id FROM failed_leads
             WHERE status='pending' AND integration='amocrm' AND amocrm_lead_id IS NULL
             ORDER BY created_at,event_id LIMIT ?
           ) AND status='pending' RETURNING event_id,lead_data,retry_count""",
        (lambda x: _positive(x) and x <= 25,),
    ),
    "failed.sent": (
        """UPDATE failed_leads SET status='sent',amocrm_lead_id=?,retried_at=?,updated_at=?
           WHERE event_id=? AND status='processing' AND integration='amocrm'""",
        (_nullable_id, _timestamp, _timestamp, _text),
    ),
    "failed.retry": (
        """UPDATE failed_leads SET status='pending',retry_count=:p1,error_message=:p2,updated_at=:p3
           WHERE event_id=:p4 AND status='processing' AND integration='amocrm'
             AND amocrm_lead_id IS NULL AND COALESCE(retry_count,0)+1=:p1""",
        (_positive, _payload, _timestamp, _text),
    ),
    "rate.hit": (
        """INSERT INTO rate_limits (key,count,reset_at,updated_at) VALUES (?,1,?,CURRENT_TIMESTAMP)
           ON CONFLICT(key) DO UPDATE SET
             count=CASE WHEN ?>=reset_at THEN 1 ELSE count+1 END,
             reset_at=CASE WHEN ?>=reset_at THEN ? ELSE reset_at END,
             updated_at=CURRENT_TIMESTAMP RETURNING count,reset_at""",
        (_text, _positive, _positive, _positive, _positive),
    ),
    "oauth.websiteRead": (
        """SELECT access_token,refresh_token,expires_at FROM oauth_tokens
           WHERE service_name='website_tokens' LIMIT 1""", (),
    ),
    "oauth.websiteWrite": (
        """INSERT INTO oauth_tokens
           (service_name,access_token,refresh_token,expires_at,updated_at,extra_data)
           VALUES ('website_tokens',:p2,:p3,:p4,:p5,:p6)
           ON CONFLICT(service_name) DO UPDATE SET access_token=excluded.access_token,
             refresh_token=excluded.refresh_token,expires_at=excluded.expires_at,
             updated_at=excluded.updated_at,extra_data=excluded.extra_data
           WHERE julianday(excluded.updated_at)>=COALESCE(julianday(updated_at),0)""",
        (lambda x: x == "website_tokens", _payload, lambda x: x == "" or _payload(x),
         _timestamp, _timestamp, _document),
    ),
    "oauth.instagramRead": (
        """SELECT access_token,expires_at FROM oauth_tokens
           WHERE service_name='instagram' LIMIT 1""", (),
    ),
    "oauth.instagramWrite": (
        """INSERT INTO oauth_tokens
           (service_name,access_token,refresh_token,expires_at,updated_at,extra_data)
           VALUES ('instagram',?,'',?,?,?)
           ON CONFLICT(service_name) DO UPDATE SET access_token=excluded.access_token,
             expires_at=excluded.expires_at,updated_at=excluded.updated_at,extra_data=excluded.extra_data
           WHERE julianday(excluded.updated_at)>=COALESCE(julianday(updated_at),0)""",
        (_payload, _timestamp, _timestamp, _document),
    ),
}


def _statement(action, args):
    if not isinstance(action, str) or action not in _OPERATIONS or not isinstance(args, list):
        raise ValueError("Invalid website operation")
    sql, validators = _OPERATIONS[action]
    if len(args) != len(validators) or not all(check(v) for check, v in zip(validators, args)):
        raise ValueError("Invalid website arguments")
    if action == "rate.hit":
        key, reset_at, now, same_now, same_reset = args
        if (not re.fullmatch("[a-f0-9]{64}", key) or now != same_now
                or reset_at != same_reset or not 0 < reset_at - now <= 86_400_000):
            raise ValueError("Invalid website rate window")
    if action == "payout.create" and _AMOUNTS.get(args[3]) != args[4]:
        raise ValueError("Invalid website payout")
    return sql


def run(action: str, args: list) -> dict:
    """Only accept named site actions. Never create a database or fall back to Turso."""
    sql = _statement(action, args)
    try:
        path = local_storage.shared_path()
        if path is None:
            raise RuntimeError("Website storage unavailable")
        with closing(local_storage.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=3000")
            conn.execute("PRAGMA foreign_keys=ON")
            if action == "payout.create":
                conn.execute("BEGIN IMMEDIATE")
            params = {f"p{i}": v for i, v in enumerate(args, 1)} if ":p" in sql else args
            with closing(conn.execute(sql, params)) as cursor:
                rows = [dict(row) for row in cursor.fetchall()]
                affected = max(0, cursor.rowcount)
            if action == "payout.create":
                if affected != 1:
                    raise sqlite3.IntegrityError("Invalid payout reference")
                conn.execute(_OPERATIONS["referral.won"][0], (args[5], args[1]))
                conn.commit()
        if action == "health.ping" and not rows:
            raise RuntimeError("Incomplete website storage")
        return {"rows": rows, "rowsAffected": affected}
    except sqlite3.IntegrityError:
        raise ValueError("Website data conflict") from None
    except (OSError, sqlite3.Error, ValueError):
        raise RuntimeError("Website storage unavailable") from None
