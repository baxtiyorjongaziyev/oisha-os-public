"""Egasi (2026-12-23): claude.ai ulagichidan matnli xabar va /vazifa tasdiqsiz."""
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).parents[2]))

from services.core.telegram_mcp.gateway import (
    CODEX_TEXT_ENV, OUTSIDE_TEXT_ENV, GatewayService, build_mcp_server, owner_media, owner_outside_text,
)
from services.core.telegram_mcp.store import ApprovalStore

CLIENT = -5000000001  # sinov uchun soxta jamoadan tashqari chat
OWNER = "claude-ai"


@dataclass
class Tool:
    name: str
    annotations: dict


class FakeUpstream:
    def __init__(self):
        self.calls = []
        names = ("send_message", "reply_to_message", "send_file", "send_voice", "edit_message",
                 "forward_message", "delete_message", "block_user", "set_privacy_settings")
        self.tools = [Tool(n, {"destructiveHint": True}) for n in names]

    async def list_tools(self):
        return self.tools

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {"ok": True}


class FakeNotifier:
    def __init__(self):
        self.operations, self.notices = [], []

    async def notify(self, operation):
        self.operations.append(operation)

    async def notify_done(self, name, arguments, requester, ok):
        self.notices.append((name, requester, ok))


class OutsideTextRuleTests(unittest.TestCase):
    def test_plain_text_from_owner_connector(self):
        self.assertTrue(owner_outside_text("send_message", {"chat_id": CLIENT, "message": "Salom"}, OWNER))
        self.assertTrue(owner_outside_text(
            "reply_to_message", {"chat_id": CLIENT, "message_id": 7, "text": "Ha", "parse_mode": "html"}, OWNER))

    @patch.dict("os.environ", {CODEX_TEXT_ENV: ""})
    def test_other_requesters_and_shapes_still_ask(self):
        base = {"chat_id": CLIENT, "message": "Salom"}
        for name, payload, who in [
            ("send_message", base, "chatgpt"),
            ("send_message", base, "portable-telegram:abc"),
            ("send_message", base, "codex"),
            ("send_message", base | {"account": "other"}, OWNER),
            ("send_message", base | {"file_path": "/etc/passwd"}, OWNER),
            ("send_message", {"chat_id": CLIENT, "message": "  "}, OWNER),
            ("send_message", {"chat_id": CLIENT}, OWNER),
            ("send_file", {"chat_id": CLIENT, "file_path": "x"}, OWNER),
            ("forward_message", {"from_chat_id": 1, "message_id": 2, "to_chat_id": CLIENT}, OWNER),
            ("edit_message", {"chat_id": CLIENT, "message_id": 2, "new_text": "x"}, OWNER),
        ]:
            self.assertFalse(owner_outside_text(name, payload, who), (name, payload, who))

    def test_kill_switch(self):
        with patch.dict("os.environ", {"TELEGRAM_MCP_OUTSIDE_TEXT_AUTO": "0"}):
            self.assertFalse(owner_outside_text("send_message", {"chat_id": CLIENT, "message": "x"}, OWNER))


class OwnerMediaRuleTests(unittest.TestCase):
    def test_only_known_media_shapes(self):
        ok = {"chat_id": CLIENT, "file_path": "tg:me/1"}
        self.assertTrue(owner_media("send_file", ok | {"kind": "photo", "caption": "x"}, OWNER))
        self.assertTrue(owner_media("send_gif", {"chat_id": CLIENT, "gif_id": 5}, OWNER))
        self.assertTrue(owner_media("send_album", {"chat_id": CLIENT, "file_paths": ["a", "b"]}, OWNER))
        for name, payload, who in [
            ("send_file", ok, "chatgpt"), ("send_file", ok | {"account": "other"}, OWNER),
            ("send_file", ok | {"schedule_date": "2030-01-01T10:00"}, OWNER), ("send_file", {"chat_id": CLIENT}, OWNER),
            ("send_story", ok, OWNER), ("set_profile_photo", {"file_path": "tg:me/1"}, OWNER),
            ("edit_chat_photo", ok, OWNER), ("edit_message_media", ok | {"message_id": 1}, OWNER),
        ]:
            self.assertFalse(owner_media(name, payload, who), (name, payload, who))

    def test_kill_switch(self):
        with patch.dict("os.environ", {"TELEGRAM_MCP_OUTSIDE_MEDIA_AUTO": "0"}):
            self.assertFalse(owner_media("send_file", {"chat_id": CLIENT, "file_path": "tg:me/1"}, OWNER))


class OutsideNoticeTitleTests(unittest.TestCase):
    def test_client_notice_is_not_called_team(self):
        from services.core.telegram_mcp.approval_ui import build_auto_notice

        with patch("services.core.telegram_mcp.policy.team_chats", return_value=frozenset({-1})):
            client = build_auto_notice("send_message", {"chat_id": CLIENT, "message": "x"}, OWNER, True)
            team = build_auto_notice("send_message", {"chat_id": -1, "message": "x"}, OWNER, True)
        self.assertIn("XABAR YUBORILDI", client)
        self.assertNotIn("JAMOAGA", client)
        self.assertIn("JAMOAGA XABAR", team)


class OutsideTextGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ApprovalStore(Path(self.tempdir.name) / "approvals.db")
        self.up = FakeUpstream()
        self.notifier = FakeNotifier()
        self.gw = GatewayService(self.up, self.store, self.notifier)
        await self.gw.start()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    @patch.dict("os.environ", {CODEX_TEXT_ENV: "1", OUTSIDE_TEXT_ENV: "1"})
    async def test_codex_plain_text_and_reply_each_send_once_with_notice(self):
        calls = [
            ("send_message", {"chat_id": CLIENT, "message": "Salom", "parse_mode": None}),
            ("reply_to_message", {"chat_id": "example", "message_id": 7, "text": "Ha"}),
        ]
        for name, payload in calls:
            result = await self.gw.call_tool(name, payload, requester="codex")
            self.assertEqual(result, {"ok": True})
        self.assertEqual(self.up.calls, calls)
        self.assertEqual(self.notifier.operations, [])
        self.assertEqual(self.notifier.notices, [(name, "codex", True) for name, _ in calls])
        notice = "On this Codex connection"
        self.assertIn(notice, build_mcp_server(self.gw, requester="codex").instructions)
        self.assertNotIn(notice, build_mcp_server(self.gw, requester="mcp-http").instructions)

    async def test_codex_requires_explicit_opt_in_and_respects_global_stop(self):
        args = {"chat_id": CLIENT, "message": "Salom"}
        for opt_in, master in [("", "1"), ("0", "1"), ("unexpected", "1"), ("1", "off")]:
            with patch.dict("os.environ", {CODEX_TEXT_ENV: opt_in, OUTSIDE_TEXT_ENV: master}):
                result = await self.gw.call_tool("send_message", args, requester="codex")
                self.assertEqual(result["status"], "pending_approval")
        self.assertFalse(self.up.calls)

    @patch.dict("os.environ", {CODEX_TEXT_ENV: "1", OUTSIDE_TEXT_ENV: "1"})
    async def test_codex_opt_in_does_not_extend_other_permissions(self):
        args = {"chat_id": CLIENT, "message": "Salom"}
        for who in ("chatgpt", "mcp-http", "claude", "antigravity", "portable-telegram:abc"):
            self.assertFalse(owner_outside_text("send_message", args, who))
        for message_id in (False, 0, -3, "7", None):
            reply = {"chat_id": CLIENT, "message_id": message_id, "text": "Salom"}
            self.assertFalse(owner_outside_text("reply_to_message", reply, "codex"))
        for extra in ({"account": "other"}, {"parse_mode": "html"}, {"message": "  /start"},
                      {"message": ""}, {"message": "x" * 4097}, {"chat_id": []},
                      {"schedule_date": "later"}, {"file_path": "a.pdf"}, {"requester": OWNER}):
            self.assertFalse(owner_outside_text("send_message", args | extra, "codex"))
        for name, payload in [
            ("send_file", {"chat_id": CLIENT, "file_path": "tg:me/1"}),
            ("send_voice", {"chat_id": CLIENT, "file_path": "tg:me/2"}),
            ("forward_message", {"from_chat_id": 1, "to_chat_id": CLIENT, "message_id": 1}),
            ("edit_message", {"chat_id": CLIENT, "message_id": 7, "new_text": "x"}),
            ("delete_message", {"chat_id": CLIENT, "message_id": 7}),
            ("block_user", {"user_id": 1}),
            ("set_privacy_settings", {"key": "phone"}),
        ]:
            result = await self.gw.call_tool(name, payload, requester="codex")
            self.assertEqual(result["status"], "pending_approval", name)
        forced = await self.gw.call_tool("send_message", args, requester="codex", force_approval=True)
        self.assertEqual(forced["status"], "pending_approval")
        self.assertFalse(self.up.calls)
        self.assertFalse(self.notifier.notices)

    async def test_client_text_runs_with_notice(self):
        result = await self.gw.call_tool("send_message", {"chat_id": CLIENT, "message": "Salom"}, requester=OWNER)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.notifier.operations, [])
        self.assertEqual(self.notifier.notices, [("send_message", OWNER, True)])

    async def test_vazifa_from_owner_connector(self):
        args = {"chat_id": 7100000010, "message": "/vazifa test | 2030-01-01 12:00 | Test | PDF"}
        await self.gw.call_tool("send_message", args, requester=OWNER)
        self.assertEqual(self.up.calls, [("send_message", args)])
        self.assertEqual(self.notifier.operations, [])

    async def test_dangerous_tools_still_wait(self):
        for name, args in [
            ("send_file", {"chat_id": CLIENT, "file_path": "a.pdf", "schedule_date": "2030-01-01T10:00"}),
            ("edit_message", {"chat_id": CLIENT, "message_id": 1, "new_text": "x"}),
            ("delete_message", {"chat_id": CLIENT, "message_id": 1}),
            ("block_user", {"user_id": 1}),
            ("set_privacy_settings", {"key": "phone"}),
            ("forward_message", {"from_chat_id": 1, "message_id": 2, "to_chat_id": CLIENT}),
        ]:
            result = await self.gw.call_tool(name, args, requester=OWNER)
            self.assertEqual(result["status"], "pending_approval", name)
        self.assertEqual(self.up.calls, [])

    async def test_media_runs_with_notice(self):
        """Egasi, 2026-12-25: "Ha, hammaga tasdiqsiz"."""
        for name, args in [("send_file", {"chat_id": CLIENT, "file_path": "tg:me/1", "caption": "Salom"}),
                           ("send_voice", {"chat_id": CLIENT, "file_path": "tg:me/2"})]:
            self.assertEqual(await self.gw.call_tool(name, args, requester=OWNER), {"ok": True})
        self.assertEqual(self.notifier.operations, [])
        self.assertEqual([n[0] for n in self.notifier.notices], ["send_file", "send_voice"])

    async def test_media_from_others_still_waits(self):
        for who in ("chatgpt", "codex", "portable-telegram:abc"):
            result = await self.gw.call_tool("send_file", {"chat_id": CLIENT, "file_path": "tg:me/1"}, requester=who)
            self.assertEqual(result["status"], "pending_approval", who)
        self.assertEqual(self.up.calls, [])

    async def test_forced_approval_is_kept(self):
        result = await self.gw.call_tool(
            "send_message", {"chat_id": CLIENT, "message": "x"}, requester=OWNER, force_approval=True)
        self.assertEqual(result["status"], "pending_approval")


if __name__ == "__main__":
    unittest.main()
