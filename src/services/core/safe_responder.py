import asyncio
import random
import logging
import os
from collections import deque
from datetime import datetime, timedelta
from src.private_identity import private_int, real_text

logger = logging.getLogger(__name__)

# ─── Rate-limit constants (Phase 2.2) ────────────────────────────────────
# Har chat uchun minimal oraliq (soniya). Spam/flood'dan himoya.
PER_CHAT_LIMIT_SECS = int(os.environ.get("AUTO_REPLY_PER_CHAT_SECS", "30"))
# Soatiga global maksimal javob soni (Telegram FloodWait threshold'dan past).
GLOBAL_HOURLY_LIMIT = int(os.environ.get("AUTO_REPLY_GLOBAL_HOURLY", "30"))


# Asosiy jamoa roʻyxatida (team_roster) yoʻq, lekin egasi tasdiqlagan qoʻshimcha akkauntlar.
# Ishdan ketgan xodim bu yerga qoʻshilmaydi.
_EXTRA_TEAM_ACCOUNTS = (
    private_int("staff.owner_extra.telegram_id"),  # Baxtiyor aka (Owner)
    "@baxtiyorgaziyev",  # Baxtiyor aka (username)
    real_text("@KappayoNamer"),  # Kappan aka (Kappayo Namer)
    real_text("@jb_loyiha"),  # Lambdajon aka (JonBranding PM)
)


def build_team_whitelist() -> set:
    """Faol xodimlarning Telegram ID va @username lari (kichik harfda) + qoʻshimcha akkauntlar."""
    from src.services.core.crm.team_roster import get_active_staff

    allowed: set = set()
    for item in _EXTRA_TEAM_ACCOUNTS:
        allowed.add(item if isinstance(item, int) else item.lower())
    try:
        staff = get_active_staff(include_owner=True)
    except Exception as exc:  # noqa: BLE001 — roʻyxat oʻqilmasa faqat qoʻshimchalar qoladi
        logger.error("[SAFE] Jamoa roʻyxati oʻqilmadi: %s", exc)
        staff = []
    for m in staff:
        if m.tg_user_id:
            allowed.add(int(m.tg_user_id))
        if m.tg_username:
            allowed.add("@" + m.tg_username.lstrip("@").lower())
    return allowed


def _in_whitelist(allowed: set, user_id, username) -> bool:
    try:
        if user_id is not None and int(user_id) in allowed:
            return True
    except (TypeError, ValueError):
        pass
    if username:
        return "@" + str(username).lstrip("@").lower() in allowed
    return False


class SafeResponder:
    """
    Userbot xavfsizligini ta'minlovchi xizmat.
    - Tasodifiy kechikishlar qo'shadi.
    - Guruhlarni filtrlash qoidalarini boshqaradi.
    - Rate-limiting (xabarlar orasidagi masofa)ni nazorat qiladi.
      - Per-chat: `PER_CHAT_LIMIT_SECS` (default 30s)
      - Global: `GLOBAL_HOURLY_LIMIT` (default 30/hour)
    """

    def __init__(self, allowed_groups: list = None):
        # Faqat ruxsat berilgan guruh ID lari yoki Nomlari
        self.allowed_groups = allowed_groups or [
            "Jon Branding Team",
            "Loyihalar | Jon.Branding",
        ]
        self.last_response_time = {}  # {chat_id: timestamp}
        self.global_rate_limit = 2.0  # Har bir xabarlar orasidagi minimal vaqt (soniya)
        self.me_id = None
        # Global hourly limit uchun sliding window
        self._global_response_times: deque = deque(
            maxlen=max(GLOBAL_HOURLY_LIMIT * 2, 60)
        )
        # Jamoa aʼzolari (Whitelist) — asosiy jamoa roʻyxatidan (team_roster) quriladi.
        # Ishdan ketgan xodim roʻyxatdan chiqarilsa, Oisha bilan yozisha olmaydi.
        self.team_whitelist = build_team_whitelist()

    async def is_team_member(self, user_id: int, username: str = None) -> bool:
        """Foydalanuvchi jamoa a'zosi ekanligini tekshirish."""
        return _in_whitelist(self.team_whitelist, user_id, username)

    async def update_me_id(self, me_id: int):
        self.me_id = me_id

    async def should_respond(self, event, my_id: int = None) -> bool:
        """Xabarga javob berish kerakmi yoki yo'qligini tekshirish."""
        if my_id:
            await self.update_me_id(my_id)

        # 0. Botning o'z xabarlariga javob bermaslik (Sikl oldini olish)
        if event.out:
            # Slesh (/) bilan boshlanadigan admin buyruqlariga o'z-o'zidan javob berishga ruxsat beramiz
            msg_text = getattr(event, "raw_text", "") or getattr(getattr(event, "message", None), "text", "") or ""
            if msg_text.startswith("/"):
                return True
            return False

        # 1. Botning o'zi yoki Sender ma'lumotlarini olish
        sender = await event.get_sender()
        sender_id = event.sender_id
        sender_username = getattr(sender, "username", "")
        if sender_username:
            sender_username = f"@{sender_username}"

        # 2. Whitelist tekshiruvi (Jamoa a'zosi bo'lsa muloqot qilamiz)
        is_team_member = _in_whitelist(self.team_whitelist, sender_id, sender_username)

        if not is_team_member:
            # Mijoz yoki notanish odam bo'lsa, javob bermaymiz
            logger.debug(
                f"[SAFE] Blocking non-team member: {sender_id} ({sender_username})"
            )
            return False

        # 3. Personal DM is never auto-replied from the userbot account.
        # Admin commands should go through the bot-token head or Saved Messages.
        if event.is_private:
            logger.info("[SAFE] Blocking personal DM auto-reply chat=%s", event.chat_id)
            return False

        # 4. Guruh bo'lsa - faqat whitelist qilingan guruhlar ichida
        if event.is_group:
            chat = await event.get_chat()
            chat_id = event.chat_id
            chat_title = getattr(chat, "title", "")
            if chat_title in self.allowed_groups or str(chat_id) in self.allowed_groups:
                # Faqat mention bo'lganda (agar guruh bo'lsa)
                if event.mentioned or event.is_reply:
                    return True
                return False
            else:
                # Jamoa a'zosi bo'lsa ham, ruxsat berilmagan guruhda bo'lsa javob bermaymiz
                return False

        return False

    async def prepare_to_reply(self, event, client):
        """Javob berishdan oldin 'human-like' effektlarni bajarish."""
        # 1. Typing... holatini ko'rsatish
        async with client.action(event.chat_id, "typing"):
            # 2. Tasodifiy kechikish (3 dan 7 soniyagacha)
            delay = random.uniform(3, 7)
            logger.info(
                f"[SAFE] Delaying reply for {delay:.2f}s to chat {event.chat_id}"
            )
            await asyncio.sleep(delay)

    def update_rate_limit(self, chat_id):
        """Oxirgi javob vaqtini saqlash (per-chat + global sliding window)."""
        now = datetime.now()
        self.last_response_time[chat_id] = now
        self._global_response_times.append(now)

    def is_rate_limited(self, chat_id) -> tuple[bool, str]:
        """
        Rate-limit tekshiruvi. Return: (limited, reason).
        - Per-chat: oxirgi javobdan `PER_CHAT_LIMIT_SECS` soniya o'tmagan bo'lsa bloklaydi.
        - Global: oxirgi 1 soatda `GLOBAL_HOURLY_LIMIT` dan ko'p javob bo'lsa bloklaydi.

        Chaqiruvchi `event.respond` oldidan tekshirib ko'rishi mumkin.
        """
        now = datetime.now()

        # Per-chat check
        last = self.last_response_time.get(chat_id)
        if last is not None:
            delta = (now - last).total_seconds()
            if delta < PER_CHAT_LIMIT_SECS:
                return True, f"per_chat({delta:.1f}s<{PER_CHAT_LIMIT_SECS}s)"

        # Global hourly check (sliding 1-hour window)
        cutoff = now - timedelta(hours=1)
        # Eski yozuvlarni tozalash (amortized O(1))
        while self._global_response_times and self._global_response_times[0] < cutoff:
            self._global_response_times.popleft()
        if len(self._global_response_times) >= GLOBAL_HOURLY_LIMIT:
            return (
                True,
                f"global_hourly({len(self._global_response_times)}/{GLOBAL_HOURLY_LIMIT})",
            )

        return False, "ok"
