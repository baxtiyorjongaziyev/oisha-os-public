import asyncio
from typing import Optional
import structlog
from telegram import Update
from telegram.ext import ContextTypes
from src import config
from src.services.core.telegram.telegram_ai_features import TelegramBotAPI10Client, build_text_article_result

logger = structlog.get_logger()

_LEAK_PATTERNS = (
    "[the tool failed",
    "[no tool call",
    "[tool loop warning",
    "same_tool_failure_warning",
    "never invent fake data",
    "review the latest error message",
    "reply \"skip\" to skip this question",
    "skill_manage has failed",
    "[lead_report:",
    "[contact_info:",
    "[save_info:",
    "interrupting current task",
)


def is_leaked_response(text: str) -> bool:
    """Tekshiruv: agentning xom xatoliklari yoki tizim xabarlari Telegramga chiqib ketmasligi kerak."""
    low = (text or "").lower()
    return any(p in low for p in _LEAK_PATTERNS)


async def process_message_logic(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    db,
    action_parser,
    msg_controller,
    is_business: bool = False,
    msg_business_connection_id: Optional[str] = None,
) -> None:
    """Core logic to process incoming messages (text, photo, voice)."""
    user = update.effective_user
    chat = update.effective_chat
    message = (
        update.message
        if not is_business
        else (update.business_message or update.message)
    )

    if not message:
        return

    user_id = user.id
    username = user.username or "yoq"
    first_name = user.first_name or "Nomaʼlum"

    # 1. Basic Rate Limiting / Security (Simplified for now)
    # TODO: Migrate rate limiting check here if needed

    # 2. Extract Message Content
    text_content = ""
    if message.text:
        text_content = message.text
    elif message.caption:
        text_content = message.caption

    from src.services.core.telegram.inbound_security import evaluate_message
    decision = evaluate_message(user_id, text_content, is_private=chat.type == "private",
                                owner_id=config.OWNER_ID)
    if not decision.allowed:
        return

    # 3. Handle Special Input (Photos / Voice)
    # (Simplified: In a full refactor, specific processors would be here)
    if message.photo:
        # Process photo...
        pass
    if message.voice:
        # Process voice...
        pass

    # 4. Get AI Response via Controller
    try:
        # Smart Response Logic for Groups
        chat_type = chat.type
        bot_username = "@jonairobot"
        should_respond = False

        # Detect team groups from settings
        try:
            from src.settings import settings as _s
            _team_chat_ids = {
                _s.TEAM_GROUP_ID, _s.CRM_GROUP_ID,
                _s.PROJECTS_GROUP_ID, _s.TASKS_GROUP_ID,
            } - {None, 0}
        except Exception:
            logger.error("Exception handled in %s", __name__, exc_info=True)
            _team_chat_ids = set()

        is_team_group = chat.id in _team_chat_ids

        if chat_type == "private":
            should_respond = True
        elif chat_type in ["group", "supergroup"]:
            # Guruhlarda (oddiy yoki jamoa guruhi boʻlishidan qatʼiy nazar)
            # bot faqat unga toʻgʻridan-toʻgʻri murojaat qilinganda (@mention yoki reply) javob beradi.
            # Boshqa paytda jim turadi va suhbatga aslo xalaqit bermaydi.
            clean_username = bot_username.replace("@", "").lower()
            is_mentioned = bot_username.lower() in text_content.lower() or f"@{clean_username}" in text_content.lower()
            reply_to = getattr(message, "reply_to_message", None)
            is_reply_to_bot = False
            if reply_to and getattr(reply_to, "from_user", None):
                target_user = reply_to.from_user
                is_reply_to_bot = (
                    getattr(target_user, "is_bot", False)
                    or (bool(target_user.username) and target_user.username.lower() == clean_username)
                )

            should_respond = is_mentioned or is_reply_to_bot

        if not should_respond:
            return

        # [API 10 / 10.3] Show draft status with optional Stop button while AI is thinking
        streaming_enabled = getattr(config, "TELEGRAM_AI_STREAMING_ENABLED", True)
        personal_channel_profile = None
        if chat_type == "private":
            try:
                api_client = TelegramBotAPI10Client(context.bot.token if context and context.bot else config.BOT_TOKEN)
                if streaming_enabled:
                    await api_client.send_message_draft(
                        chat_id=chat.id,
                        draft_id=message.message_id,
                        text="Oisha javob tayyorlamoqda...",
                        can_stop=True,
                        keep_on_stop=True,
                    )
                if not user.is_bot:
                    from src.services.core.telegram.telegram_ai_features import enrich_lead_from_personal_channel
                    personal_channel_profile = await enrich_lead_from_personal_channel(api_client, user_id, limit=5)
            except Exception:
                logger.debug("private_chat_ai_features_prehook_failed", exc_info=True)

        # Use MessageController for agentic flow
        # Strip bot mention from message so agents don't see "@jonairobot" prefix
        clean_message = text_content.replace(bot_username, "").strip()

        # Jamoa "menga eslat" desa — AI karta emas, haqiqiy eslatma qoʻyiladi.
        if chat_type == "private" and not is_business:
            from src.services.core import reminder_requests

            if reminder_requests.is_staff(user_id):
                req = reminder_requests.request_from_message(message, first_name, clean_message or text_content)
                reminder_reply = await reminder_requests.handle(req)
                if reminder_reply:
                    from src.utils.telegram_text import to_telegram_html

                    await message.reply_text(to_telegram_html(reminder_reply), parse_mode="HTML")
                    return

        ai_response = await msg_controller.get_response(
            user_id=user_id,
            user_name=first_name,
            message=clean_message or text_content,
            context={
                "username": username,
                "is_business": is_business,
                "chat_title": chat.title,
                "is_bot": user.is_bot,
                "is_team_group": is_team_group,
                "chat_id": chat.id,
                "personal_channel_profile": personal_channel_profile,
            },
        )

        # 5. Check if user pressed Stop on streamed draft (Bot API 10.3) before executing actions
        if chat_type == "private":
            from src.services.core.telegram.ai_features.workflows import consume_draft_stopped
            if consume_draft_stopped(chat.id, message.message_id):
                logger.info("message_generation_stopped_by_user", chat_id=chat.id, draft_id=message.message_id)
                return

        # 6. Execute Actions and Clean Response
        final_text = await action_parser.parse_and_execute(
            reply_text=ai_response,
            sender_id=user_id,
            sender_name=first_name,
            username=username,
            saved_phone=None,  # To be fetched from DB if needed
            context=context,
            is_business=is_business,
            msg_business_connection_id=msg_business_connection_id,
        )

        # 6. Send Reply
        if final_text:
            if is_leaked_response(final_text):
                logger.warning("system_leak_blocked", preview=final_text[:120], chat_id=chat.id)
                if chat_type != "private":
                    return
                final_text = "Kechirasiz, tizimda vaqtinchalik xatolik yuz berdi. Iltimos, qayta urinib koʻring."

            if is_business:
                await message.get_bot().send_message(
                    chat_id=chat.id,
                    text=final_text,
                    parse_mode="HTML",
                    business_connection_id=msg_business_connection_id,
                    reply_to_message_id=message.message_id,
                )
            else:
                # Bot-to-Bot check: if sender is a bot, add loop safeguard
                if user.is_bot:
                    final_text = f"🤖 [Bot-to-Bot] {final_text}"
                
                await message.reply_text(final_text, parse_mode="HTML")

    except Exception as e:
        logger.error(f"[MESSAGE_HANDLER] Error processing message: {e}")

async def handle_guest_query(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    db,
    msg_controller,
    bot_token: str,
) -> None:
    """Handle Guest Mode queries."""
    guest_message = update.guest_message
    if not guest_message:
        return

    query_id = guest_message.guest_query_id
    text = guest_message.text
    user = guest_message.from_user

    from src.services.core.telegram.inbound_security import evaluate_message
    if not evaluate_message(user.id, text or "", is_private=False,
                            owner_id=config.OWNER_ID).allowed:
        return

    logger.info(f"[GUEST] Received query from {user.first_name}: {text}")

    try:
        # Show 'thinking' draft if possible (API 10)
        api_client = TelegramBotAPI10Client(bot_token)
        
        # Get AI Response
        ai_response = await msg_controller.get_response(
            user_id=user.id,
            user_name=user.first_name,
            message=text,
            context={"is_guest": True, "username": user.username},
        )

        # Prepare result
        result = build_text_article_result(ai_response, title="Oisha (AI Assistant)")

        # Answer guest query
        await api_client.answer_guest_query(query_id, result)
        logger.info(f"[GUEST] Answered query {query_id}")

    except Exception as e:
        logger.error(f"[GUEST ERROR] {e}")

async def handle_managed_bot(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Handle updates when bot is used as a managed bot."""
    managed_bot = update.managed_bot
    if managed_bot:
        logger.info(f"👸 [MANAGED] Bot state update received: {managed_bot.to_dict()}")
        # Here we could update our local settings based on what the user allowed for the managed bot
        # e.g. checking managed_bot.can_reply, managed_bot.can_read_all_group_messages


async def handle_direct_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    db,
    action_parser,
    msg_controller,
) -> None:
    """Entry point for direct messages."""
    await process_message_logic(
        update, context, db, action_parser, msg_controller, is_business=False
    )


async def handle_business_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    db,
    action_parser,
    msg_controller,
) -> None:
    """Entry point for business messages (marks message as read via Bot API 9.0)."""
    bmsg = update.business_message
    conn_id = bmsg.business_connection_id if bmsg else None
    if bmsg and conn_id and getattr(bmsg, "chat", None) and getattr(bmsg, "message_id", None):
        try:
            token = context.bot.token if context and context.bot else config.BOT_TOKEN
            if token:
                await TelegramBotAPI10Client(token).read_business_message(
                    conn_id, bmsg.chat.id, bmsg.message_id
                )
        except Exception:
            logger.debug("read_business_message_failed", exc_info=True)
    await process_message_logic(
        update,
        context,
        db,
        action_parser,
        msg_controller,
        is_business=True,
        msg_business_connection_id=conn_id,
    )


async def handle_business_connection(
    update: Update, context: ContextTypes.DEFAULT_TYPE, business_connections: dict
) -> None:
    """Handle business account connection/disconnection."""
    conn = update.business_connection
    user = conn.user
    conn_id = conn.id

    if conn.is_enabled:
        can_reply_val = getattr(conn, "can_reply", getattr(conn, "can_reply_to", False))
        business_connections[conn_id] = {
            "user_id": user.id,
            "user_name": user.first_name,
            "can_reply": can_reply_val,
        }
        logger.info(f"[BUSINESS] New connection: {user.first_name} ({user.id})")
    else:
        business_connections.pop(conn_id, None)
        logger.info(f"[BUSINESS] Connection lost: {user.first_name} ({user.id})")


async def handle_edited_business_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE, db, learner
) -> None:
    """Learn from owner-edited messages."""
    msg = update.edited_business_message
    if not msg or not msg.from_user or msg.from_user.id != config.OWNER_ID:
        return

    text = msg.text or msg.caption or ""
    if text:
        client_chat_id = msg.chat.id
        logger.info(f"[LEARNING] Learning from edited message in {client_chat_id}")
        db.log_message(client_chat_id, text, is_ai=True)
        # Trigger learning analysis
        # (Assuming learner is available in context or passed)
        if learner:
            asyncio.create_task(
                learner.analyze_and_learn(
                    client_chat_id, db.get_recent_messages(client_chat_id, limit=6)
                )
            )
