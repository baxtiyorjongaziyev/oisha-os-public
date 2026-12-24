"""Kontakt qoʻshish tasdiqsiz ishlaydi, qolgan oʻzgarishlar tasdiq bilan qoladi."""
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / "src"))

from services.core.telegram_mcp.approval_ui import build_approval_card, build_auto_notice
from services.core.telegram_mcp.gateway import GatewayService
from services.core.telegram_mcp.policy import DEFAULT_AUTO_TOOLS, classify_tool, parse_auto_tools
from services.core.telegram_mcp.store import ApprovalStore

ALWAYS_APPROVAL = (
    "send_message", "send_file", "reply_to_message", "forward_message", "forward_messages",
    "edit_message", "delete_message", "delete_messages_bulk", "block_user", "ban_user",
    "leave_chat", "join_chat_by_link", "invite_to_group", "promote_admin", "edit_admin_rights",
    "set_privacy_settings", "update_profile", "create_group", "create_channel",
    "press_inline_button", "send_scheduled_message",
)


@dataclass
class Annotations:
    readOnlyHint: bool = False
    destructiveHint: bool = False


@dataclass
class Tool:
    name: str
    annotations: Annotations


class FakeUpstream:
    def __init__(self, error=False):
        self.calls = []
        self.error = error
        self.tools = [Tool("add_contact", Annotations(destructiveHint=True)),
                      Tool("import_contacts", Annotations(destructiveHint=True)),
                      Tool("send_message", Annotations(destructiveHint=True))]

    async def list_tools(self):
        return self.tools

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if self.error:
            raise RuntimeError("upstream down")
        return {"ok": True}


class FakeNotifier:
    def __init__(self):
        self.operations, self.notices = [], []

    async def notify(self, operation):
        self.operations.append(operation)

    async def notify_done(self, name, arguments, requester, ok):
        self.notices.append((name, ok))


class PolicyTests(unittest.TestCase):
    def test_contact_tools_auto_with_notice(self):
        for name in ("add_contact", "import_contacts"):
            d = classify_tool(name, {"destructiveHint": True})
            self.assertTrue(d.automatic)
            self.assertTrue(d.notify_owner)
            self.assertEqual(d.risk, "contact")

    def test_other_mutations_never_auto_even_if_configured(self):
        auto = parse_auto_tools(",".join(ALWAYS_APPROVAL) + ",add_contact")
        self.assertEqual(auto, frozenset({"add_contact"}))
        for name in ALWAYS_APPROVAL:
            with self.subTest(default=name):
                self.assertFalse(classify_tool(name, {}).automatic)
        for name in ALWAYS_APPROVAL:
            with self.subTest(name=name):
                self.assertFalse(classify_tool(name, {}, auto=auto).automatic)

    def test_config_can_turn_contact_automation_off(self):
        d = classify_tool("add_contact", {}, auto=parse_auto_tools(""))
        self.assertFalse(d.automatic)
        self.assertEqual(d.risk, "contact")

    def test_default_when_unset(self):
        self.assertEqual(parse_auto_tools(None), DEFAULT_AUTO_TOOLS)
        for name in ("save_draft", "mark_as_read", "mute_chat", "unmute_chat"):
            d = classify_tool(name, {})
            self.assertTrue(d.automatic and d.notify_owner)
            self.assertEqual(d.risk, "auto")

    def test_config_can_add_safe_tool_without_code(self):
        auto = parse_auto_tools("add_contact,clear_draft")
        self.assertTrue(classify_tool("clear_draft", {}, auto=auto).automatic)
        self.assertFalse(classify_tool("mark_as_read", {}, auto=auto).automatic)


class CardTests(unittest.TestCase):
    def test_contact_titles(self):
        notice = build_auto_notice("import_contacts", {"contacts": [{"phone": "1"}, {"phone": "2"}]}, "claude-ai", True)
        self.assertIn("KONTAKT QOʻSHISH", notice)
        self.assertIn("Yozuvlar soni:</b> 2", notice)
        self.assertIn("Vaqt:", notice)
        self.assertNotIn("BLOKLASH", notice)
        self.assertIn("AVTOMATIK AMAL", build_auto_notice("mark_as_read", {"chat_id": 1}, "x", True))


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ApprovalStore(Path(self.tempdir.name) / "approvals.db")

    async def asyncTearDown(self):
        self.tempdir.cleanup()

    async def _gateway(self, upstream):
        notifier = FakeNotifier()
        gw = GatewayService(upstream, self.store, notifier)
        await gw.start()
        return gw, notifier

    async def test_add_contact_runs_and_notifies_without_approval(self):
        up = FakeUpstream()
        gw, notifier = await self._gateway(up)
        result = await gw.call_tool("add_contact", {"phone": "+998900000000", "first_name": "Test"})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(up.calls[0][0], "add_contact")
        self.assertEqual(notifier.operations, [])
        self.assertEqual(notifier.notices, [("add_contact", True)])

    async def test_send_still_waits_for_approval(self):
        up = FakeUpstream()
        gw, notifier = await self._gateway(up)
        pending = await gw.call_tool("send_message", {"chat_id": "7", "message": "Salom"})
        self.assertEqual(pending["status"], "pending_approval")
        self.assertEqual(up.calls, [])
        self.assertEqual(len(notifier.operations), 1)

    async def test_failed_contact_add_reports_failure(self):
        up = FakeUpstream(error=True)
        gw, notifier = await self._gateway(up)
        with self.assertRaises(RuntimeError):
            await gw.call_tool("add_contact", {"phone": "1"})
        self.assertEqual(notifier.notices, [("add_contact", False)])


class ApprovalCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_contact_card_title_when_approval_needed(self):
        with tempfile.TemporaryDirectory() as d:
            store = ApprovalStore(Path(d) / "a.db")
            await store.initialize()
            op = await store.create("add_contact", {"phone": "1"}, "claude-ai", 900, risk="contact")
            text, _ = build_approval_card(op)
            self.assertIn("KONTAKT QOʻSHISH", text)
            self.assertNotIn("BLOKLASH", text)


if __name__ == "__main__":
    unittest.main()
