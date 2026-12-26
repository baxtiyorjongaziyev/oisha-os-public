"""Client chats of sellers' own Telegram accounts, received through the Telegram Business bot.

Read only: nothing in this package can send a message from a seller's account.
Text is stored only for a chat tied to one deal. For any other chat (it may be personal) only a
name and a time are kept, in memory, shown to that seller alone so they can tie it by hand.
"""
import os

KEEP_DAYS = 90


def enabled() -> bool:
    return os.getenv("OISHA_SELLER_CHATS", "0").strip() == "1"
