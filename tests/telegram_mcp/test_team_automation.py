"""Jamoa ichki chatlariga matnli xabar tasdiqsiz, qolganlari tasdiq bilan."""
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).parents[2]))  # team_roster: from src.services...

from services.core.telegram_mcp.approval_ui import build_auto_notice
from services.core.telegram_mcp.gateway import GatewayService
from services.core.telegram_mcp.policy import (
    DEFAULT_TEAM_GROUPS,
    classify_call,
    parse_team_groups,
    team_member_chats,
)
from services.core.telegram_mcp.store import ApprovalStore

SALES = -1009000001001
FINANCE = -1009000001010
TEAM = frozenset(DEFAULT_TEAM_GROUPS | {7100000006, "@jb_moliya"})
CLIENT = -9000001020  # jamoadan tashqari guruh


@dataclass
class Tool:
    name: str
    annotations: dict


class FakeUpstream:
    def __init__(self):
        self.calls = []
        names = ("send_message", "reply_to_message", "send_file", "delete_message", "forward_message")
        self.tools = [Tool(n, {"destructiveHint": n.startswith("delete")}) for n in names]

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
        self.notices.append((name, ok))


class TeamPolicyTests(unittest.TestCase):
    def test_text_to_team_group_is_automatic(self):
        for chat in (SALES, str(SALES), FINANCE):
            d = classify_call("send_message", {}, {"chat_id": chat, "message": "x"}, team=TEAM)
            self.assertTrue(d.automatic and d.notify_owner)
            self.assertEqual(d.risk, "team")

    def test_staff_dm_by_id_or_username(self):
        self.assertTrue(classify_call("reply_to_message", {}, {"chat_id": 7100000006}, team=TEAM).automatic)
        self.assertTrue(classify_call("send_message", {}, {"chat_id": "@Jb_Moliya"}, team=TEAM).automatic)

    def test_client_and_unknown_chats_need_approval(self):
        for chat in (CLIENT, "7", "@someone", "me", None, True):
            d = classify_call("send_message", {}, {"chat_id": chat}, team=TEAM)
            self.assertFalse(d.automatic, chat)

    def test_files_and_destructive_never_automatic_even_in_team(self):
        for name in ("send_file", "send_voice", "send_album", "delete_message", "ban_user", "leave_chat"):
            d = classify_call(name, {}, {"chat_id": SALES}, team=TEAM)
            self.assertFalse(d.automatic, name)

    def test_forward_checks_destination(self):
        into_team = {"from_chat_id": CLIENT, "message_id": 5, "to_chat_id": SALES}
        out_of_team = {"from_chat_id": SALES, "message_id": 5, "to_chat_id": CLIENT}
        self.assertTrue(classify_call("forward_message", {}, into_team, team=TEAM).automatic)
        self.assertFalse(classify_call("forward_message", {}, out_of_team, team=TEAM).automatic)

    def test_team_groups_config(self):
        self.assertEqual(parse_team_groups(None), DEFAULT_TEAM_GROUPS)
        self.assertEqual(parse_team_groups(f"{SALES}, @Team_Chat, bad"), frozenset({SALES, "@team_chat"}))
        self.assertEqual(parse_team_groups(""), frozenset())

    def test_roster_staff_are_team_members(self):
        chats = team_member_chats()
        self.assertIn(7100000006, chats)  # Epsigul
        self.assertIn("@jb_moliya", chats)

    def test_former_staff_are_not_team(self):
        chats = team_member_chats()
        self.assertNotIn(7100000007, chats)  # Alfatoyiy
        self.assertNotIn(7100000008, chats)  # Betayor
        d = classify_call("send_message", {}, {"chat_id": 7100000008, "message": "x"}, team=chats)
        self.assertFalse(d.automatic)

    def test_team_notice_title(self):
        notice = build_auto_notice("send_message", {"chat_id": SALES, "message": "Salom"}, "claude-ai", True)
        self.assertIn("JAMOAGA XABAR", notice)
        self.assertIn("Salom", notice)


class TeamGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ApprovalStore(Path(self.tempdir.name) / "approvals.db")
        self.up = FakeUpstream()
        self.notifier = FakeNotifier()
        self.gw = GatewayService(self.up, self.store, self.notifier)
        await self.gw.start()

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def test_internal_assignment_scope(self):
        args = {"chat_id": 7100000010, "message": "/vazifa test | 2030-01-01 12:00 | Test | PDF"}
        await self.gw.call_tool("send_message", args, requester="codex")
        self.assertEqual(self.notifier.notices, [("send_message", True)])
        for patch, who, forced in [
            ({}, "codex", True), ({}, "chatgpt", False), ({"chat_id": CLIENT}, "codex", False),
            ({"message": "/v 1 qabul test"}, "codex", False),
            ({"message": "/vazifa\n/start"}, "codex", False),
            ({"parse_mode": "html"}, "codex", False),
        ]:
            result = await self.gw.call_tool("send_message", args | patch, requester=who, force_approval=forced)
            self.assertEqual(result["status"], "pending_approval")
        self.assertEqual(len(self.up.calls), 1)

    async def test_team_message_runs_with_notice(self):
        result = await self.gw.call_tool("send_message", {"chat_id": SALES, "message": "Salom jamoa"})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.up.calls[0][0], "send_message")
        self.assertEqual(self.notifier.operations, [])
        self.assertEqual(self.notifier.notices, [("send_message", True)])

    async def test_client_message_waits_for_approval(self):
        pending = await self.gw.call_tool("send_message", {"chat_id": CLIENT, "message": "Salom"})
        self.assertEqual(pending["status"], "pending_approval")
        self.assertEqual(self.up.calls, [])
        self.assertEqual(len(self.notifier.operations), 1)

    async def test_file_to_team_waits_for_approval(self):
        pending = await self.gw.call_tool("send_file", {"chat_id": SALES, "file_path": "/etc/passwd"})
        self.assertEqual(pending["status"], "pending_approval")
        self.assertEqual(self.up.calls, [])


if __name__ == "__main__":
    unittest.main()
