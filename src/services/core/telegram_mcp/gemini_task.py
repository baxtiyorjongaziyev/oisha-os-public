"""Narrow read access to the Jon Branding sales Task topic."""

import json
import re

from mcp.types import ToolAnnotations

from src.private_identity import real_id, real_text
from src.services.core.telegram_mcp.upstream import UpstreamClient

CHAT_ID = real_id(-1009000001001)
TOPIC_ID = 555
SCAN_LIMIT = 1000
UPSTREAM_URL = "http://127.0.0.1:8766/mcp"


def _result(response):
    if response.isError:
        raise RuntimeError("Telegram MCP read failed")
    payload = response.structuredContent
    if payload is None:
        payload = json.loads(response.content[0].text)
    if isinstance(payload.get("result"), str):
        payload = json.loads(payload["result"])
    if payload.get("error") or not isinstance(payload.get("results"), list):
        raise RuntimeError("Telegram MCP returned no verified result")
    return payload["results"]


def topic_messages(records):
    """Fail closed when the gateway omits a reply parent or its ancestry."""
    all_messages = {row["id"]: row for row in records if type(row.get("id")) is int}
    topic_ids = {TOPIC_ID}
    for message_id, row in sorted(all_messages.items()):
        parent = row.get("reply_to")
        if type(parent) is int and parent < message_id and parent in topic_ids:
            topic_ids.add(message_id)
    return [
        {"message_id": message_id, "date": row.get("date"), "text": row["text"],
         "url": real_text(f"https://t.me/c/9000001001/555/{message_id}")}
        for message_id, row in sorted(all_messages.items(), reverse=True)
        if message_id in topic_ids and isinstance(row.get("text"), str) and row["text"]
    ]


async def in_task_topic(upstream, message_id):
    """Ask Telegram for the real topic: reply ids alone also match cross-topic replies."""
    response = await upstream.call_tool("get_message_link", {
        "chat_id": CHAT_ID, "message_id": message_id, "thread": True,
    })
    if response.isError or not response.content:
        return False
    expected = real_text(rf"/c/9000001001/{TOPIC_ID}/{message_id}(?!\d)")
    return re.search(expected, response.content[0].text) is not None


def register_task_tools(server):
    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def read_sales_task() -> dict:
        """Read recent messages verified as belonging to the Jon Branding Task topic."""
        scope = {"chat_id": CHAT_ID}
        async with UpstreamClient(UPSTREAM_URL) as upstream:
            topic = _result(await upstream.call_tool("list_topics", {
                **scope, "search_query": "Task", "limit": 10,
            }))
            task = next((row for row in topic
                         if row.get("id") == TOPIC_ID and row.get("title") == "Task"), None)
            if task is None:
                raise RuntimeError("The configured Telegram topic could not be verified")
            root = _result(await upstream.call_tool("get_message_context", {
                **scope, "message_id": TOPIC_ID, "context_size": 1,
            }))
            # The group is busy and Task is quiet: scan back from Task's own last
            # activity, because the newest group messages may hold nothing from it.
            last_activity = task.get("last_activity")
            until = {"to_date": last_activity[:10]} if last_activity else {}
            recent = _result(await upstream.call_tool("list_messages", {
                **scope, **until, "limit": SCAN_LIMIT,
            }))
            messages = [row for row in topic_messages(root + recent)[:25]
                        if await in_task_topic(upstream, row["message_id"])]
        return {
            "topic": "Task",
            "last_activity": last_activity,
            "messages": messages,
            "coverage": (
                f"Partial. The topic root and replies whose ancestry is visible in the {SCAN_LIMIT} "
                "group messages up to the topic's last activity. Older Task messages may be missing."
            ),
        }
