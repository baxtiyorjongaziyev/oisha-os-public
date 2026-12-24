"""Oisha Channel Scout — Telegram business trainer channels analyzer."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import datetime

from telethon.errors import (
    ChannelPrivateError, FloodWaitError, ServerError, UsernameInvalidError, UsernameNotOccupiedError,
)

from src.services.core import channel_scout_retry

logger = logging.getLogger(__name__)

# Target business trainer & entrepreneur channels (Global & Regional B2B leads)
TARGET_CHANNELS = {
    # === UZBEKISTAN B2B & BUSINESS LEADERS ===
    "IbrahimGulyamov": {"category": "Business Coach", "region": "UZ", "priority": 1},
    "alisherisaev_blog": {"category": "Business Advisor", "region": "UZ", "priority": 1},
    "MFaktoruz": {"category": "Business Education", "region": "UZ", "priority": 1},
    "zafar_khashimov": {"category": "Retail & Business", "region": "UZ", "priority": 1},
    "murod_nazarov": {"category": "Real Estate & Business", "region": "UZ", "priority": 1},
    "sanjar_maksudov": {"category": "HoReCa & Business", "region": "UZ", "priority": 1},
    "boburmusa_official": {"category": "Business Coach", "region": "UZ", "priority": 1},
    "sarvar_sales_blog": {"category": "Sales Training", "region": "UZ", "priority": 1},
    "SherzodMustafaev": {"category": "Business Coach", "region": "UZ", "priority": 1},
    "SherzodTursunov": {"category": "Business Strategy", "region": "UZ", "priority": 1},
    "akmal_nasridinov_sales": {"category": "Sales Trainer", "region": "UZ", "priority": 1},
    "AlisherAvazov_blog": {"category": "Business Blog", "region": "UZ", "priority": 1},
    "biznesrivoj": {"category": "Business Growth", "region": "UZ", "priority": 1},
    "TopBrains_uz": {"category": "Startup Hub", "region": "UZ", "priority": 1},
    "KozimkhonTorayev": {"category": "Business Mentor", "region": "UZ", "priority": 1},
    "UmidjoniUZ": {"category": "Business Training", "region": "UZ", "priority": 1},
    "paiziev24": {"category": "Business Founder", "region": "UZ", "priority": 1},
    "MountainBranding": {"category": "Marketing Agency", "region": "UZ", "priority": 2},
    "MastersClubUZ": {"category": "Exclusive Club", "region": "UZ", "priority": 2},
    "biz_masofadan": {"category": "Remote Business", "region": "UZ", "priority": 2},

    # === UAE / DUBAI & MIDDLE EAST (HIGH-TICKET B2B LEADS) ===
    "dubai_business_club": {"category": "UAE Business", "region": "UAE", "priority": 1},
    "dubai_entrepreneurs": {"category": "UAE Startups", "region": "UAE", "priority": 1},
    "dubaibusiness": {"category": "UAE Investments", "region": "UAE", "priority": 1},
    "uae_startups": {"category": "Gulf Business", "region": "UAE", "priority": 1},
    "dubai_real_estate_business": {"category": "Real Estate UAE", "region": "UAE", "priority": 2},

    # === GLOBAL / US / UK & INTERNATIONAL TECH & STARTUPS ===
    "startups": {"category": "Global Startups", "region": "GLOBAL", "priority": 1},
    "producthunt": {"category": "Product Launch", "region": "GLOBAL", "priority": 1},
    "indiehackers": {"category": "Founders Hub", "region": "GLOBAL", "priority": 1},
    "techstartups": {"category": "Tech Ventures", "region": "GLOBAL", "priority": 1},
    "entrepreneurs_hub": {"category": "Global Entrepreneurs", "region": "GLOBAL", "priority": 1},
    "saasgrowth": {"category": "SaaS & Tech", "region": "GLOBAL", "priority": 2},
    "venturecapital": {"category": "VC & Funding", "region": "GLOBAL", "priority": 2},

    # === CIS & CENTRAL ASIA (KAZAKHSTAN, KYRGYZSTAN, CIS B2B) ===
    "astanahub": {"category": "Tech & Startup Hub", "region": "KZ", "priority": 1},
    "forbeskz": {"category": "Business Forbes", "region": "KZ", "priority": 1},
    "mosthub": {"category": "Venture Hub", "region": "KZ", "priority": 1},
    "thesteppe": {"category": "Business & Lifestyle", "region": "KZ", "priority": 2},
    "vcru": {"category": "Business & Tech Media", "region": "CIS", "priority": 1},
    "tabor_vc": {"category": "Venture & Startups", "region": "CIS", "priority": 1},
    "temno": {"category": "Marketing & Strategy", "region": "CIS", "priority": 1},
    "secretsfirm": {"category": "Business Secrets", "region": "CIS", "priority": 2},
    "forbes_russia": {"category": "Business Media", "region": "CIS", "priority": 2},
    "setters_me": {"category": "Creative Agency Hub", "region": "CIS", "priority": 2},

    # === TURKEY & EUROPE COMMERCE ===
    "turkey_business": {"category": "Import/Export", "region": "TR", "priority": 1},
    "istanbul_entrepreneurs": {"category": "Business Hub", "region": "TR", "priority": 2},
}

class ChannelScout:
    """Scan Telegram business trainer channels for leads."""

    def __init__(self, client=None):
        self.client = client
        self.channels = TARGET_CHANNELS
        self.leads = []
        self.scan_results = {}

        self.issues: Counter[str] = Counter()
        self._invalid: set[str] = set()

    @staticmethod
    def _matches_broadcast(entity, channel_name: str) -> bool:
        """Accept only the configured public handle or an active alias of that broadcast."""
        if not getattr(entity, "broadcast", False):
            return False
        aliases = {str(getattr(entity, "username", None) or "").casefold()}
        aliases.update(
            name.username.casefold() for name in getattr(entity, "usernames", None) or ()
            if getattr(name, "active", False) and getattr(name, "username", None)
        )
        return bool(channel_name) and channel_name.casefold() in aliases

    def _record_error(self, exc: Exception, handle: str = "") -> None:
        invalid = (UsernameInvalidError, UsernameNotOccupiedError)
        # Telethon get_entity can wrap UsernameNotOccupiedError in a ValueError.
        if handle and (isinstance(exc, invalid) or
                       (isinstance(exc, ValueError) and isinstance(exc.__cause__, invalid))):
            self._invalid.add(handle)
            self.issues["invalid"] += 1
        elif isinstance(exc, ChannelPrivateError):
            self.issues["restricted"] += 1
        elif isinstance(exc, (OSError, asyncio.TimeoutError, ServerError)):
            self.issues["network"] += 1
        else:
            self.issues["unresolved"] += 1

    async def analyze_channel(self, channel_name: str) -> dict:
        """Get public channel stats and activity. Do not log non-public identities."""
        if not self.client:
            logger.warning("[SCOUT] No Telethon client provided")
            return {}
        try:
            entity = await self.client.get_entity(channel_name)
        except FloodWaitError:
            raise
        except Exception as exc:
            self._record_error(exc, channel_name)
            return {}
        if not self._matches_broadcast(entity, channel_name):
            self.issues["restricted"] += 1
            return {}
        info = {
            "name": entity.title,
            "username": getattr(entity, "username", None) or channel_name,
            "members": getattr(entity, "participants_count", None),
            "description": getattr(entity, "about", ""),
            "verified": getattr(entity, "verified", False),
            "scanned_at": datetime.now().isoformat(),
        }
        try:
            messages = await self.client.get_messages(entity, limit=50)
            info["recent_posts"] = len(messages)
            info["avg_engagement"] = await self._calc_engagement(messages)
        except FloodWaitError:
            raise
        except Exception as exc:
            self._record_error(exc)
            info["recent_posts"] = None
        return info

    async def _calc_engagement(self, messages) -> float:
        """Calculate avg reactions/forwards."""
        if not messages:
            return 0.0
        total = 0
        for msg in messages:
            reactions = sum(item.count for item in msg.reactions.results) if msg.reactions else 0
            forwards = msg.forwards or 0
            total += reactions + (forwards // 10)  # Weight forwards less
        return round(total / len(messages), 2)

    async def extract_leads_from_channel(self, channel_name: str, limit: int = 20) -> list:
        """Extract engaged commenters as leads from channel posts."""
        if not self.client:
            return []

        leads = []
        try:
            entity = await self.client.get_entity(channel_name)
            messages = await self.client.get_messages(entity, limit=limit)

            for msg in messages:
                # Get replies/comments on this message
                try:
                    replies = await self.client.get_messages(entity, reply_to=msg.id, limit=5)

                    for reply in replies:
                        if reply.sender and reply.sender.username and not reply.sender.bot:
                            lead = {
                                "source_channel": channel_name,
                                "username": reply.sender.username,
                                "user_id": reply.sender.id,
                                "first_name": getattr(reply.sender, "first_name", ""),
                                "last_name": getattr(reply.sender, "last_name", ""),
                                "message_preview": (reply.text or "")[:100],
                                "engagement_type": "comment",
                                "post_date": msg.date.isoformat(),
                                "comment_date": reply.date.isoformat(),
                            }
                            leads.append(lead)
                except Exception as e:
                    logger.debug(f"[SCOUT] Could not get replies for {channel_name}: {e}")
                    continue

            logger.info(f"[SCOUT] Extracted {len(leads)} engaged commenters from {channel_name}")
            return leads
        except Exception as exc:
            logger.error(f"[SCOUT] Lead extraction from {channel_name} failed: {exc}")
            return []

    async def scan_all_channels(self, *, scheduled: bool = False) -> dict:
        """Scan and rank targets. Defer only confirmed invalid scheduled lookups."""
        results = {}
        self._invalid.clear()
        self.issues.clear()
        deferred = await asyncio.to_thread(channel_scout_retry.deferred) if scheduled else set()
        self.issues["deferred"] = len(self.channels.keys() & deferred)
        pending = [name for name in self.channels if name not in deferred]
        try:
            for index, channel in enumerate(pending):
                if index:
                    await asyncio.sleep(1)
                info = await self.analyze_channel(channel)
                if info:
                    info["priority"] = self.channels[channel]["priority"]
                    info["category"] = self.channels[channel]["category"]
                    results[channel] = info
        finally:
            if scheduled and self._invalid:
                await asyncio.to_thread(channel_scout_retry.defer, self._invalid.copy())

        # Sort by members (descending)
        ranked = dict(sorted(results.items(), key=lambda x: x[1].get("members") or 0, reverse=True))
        self.scan_results = ranked
        return ranked

    def get_top_channels(self, limit: int = 5) -> list:
        """Get top N channels by activity/members."""
        if not self.scan_results:
            return []

        channels = list(self.scan_results.items())[:limit]
        top = [
            {
                "name": name,
                "members": data.get("members"),
                "posts": data.get("recent_posts"),
                "engagement": data.get("avg_engagement"),
                "priority": data.get("priority"),
                "category": data.get("category"),
            }
            for name, data in channels
        ]
        return top

    def report(self) -> str:
        """Generate scan report."""
        if not self.scan_results:
            return "[SCOUT] No channels scanned yet"

        lines = ["=" * 60, "📊 CHANNEL SCOUT REPORT", "=" * 60, ""]

        for i, (name, data) in enumerate(self.scan_results.items(), 1):
            lines.append(f"{i}. @{name}")
            lines.append(f"   Members: {data.get('members', '?')}")
            lines.append(f"   Recent posts: {data.get('recent_posts', '?')}")
            lines.append(f"   Engagement: {data.get('avg_engagement', '?')}")
            lines.append(f"   Category: {data.get('category', '?')}")
            lines.append("")

        return "\n".join(lines)
