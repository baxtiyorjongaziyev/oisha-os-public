"""Bajarilmagan amal "Bajarildi" demaydi; bir nechta media bitta tasdiq bilan."""
import pytest
from mcp import types

from src.services.core.telegram_mcp.executor import ApprovalExecutor
from src.services.core.telegram_mcp.batch import BatchUpstream
from src.services.core.telegram_mcp.gateway import GatewayService
from src.services.core.telegram_mcp.remote import RemoteTelegram
from src.services.core.telegram_mcp.results import failure, receipt
from src.services.core.telegram_mcp.store import ApprovalStore

OWNER = 7000000001


def text(value, error=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=value)], isError=error)


class Upstream:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def list_tools(self):
        def tool(name, destructive=False):
            return types.Tool(name=name, inputSchema={"type": "object"},
                              annotations=types.ToolAnnotations(destructiveHint=destructive))
        return [tool("send_file"), tool("send_voice"), tool("delete_message", True), tool("send_message", True)]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.answers.pop(0)


class Notifier:
    def __init__(self):
        self.operations = []

    async def notify(self, operation):
        self.operations.append(operation)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Tasdiq yoʻli: media qoidasi oʻchirilgan holat (kalit, boshqa ulagich, story va hokazo shu yoʻldan yuradi)."""
    monkeypatch.setenv("TELEGRAM_MCP_OUTSIDE_MEDIA_AUTO", "0")

    def build(*answers):
        upstream, notifier = Upstream(*answers), Notifier()
        store = ApprovalStore(tmp_path / "a.db")
        remote = RemoteTelegram(GatewayService(upstream, store, notifier))
        return remote, upstream, notifier, ApprovalExecutor(store, BatchUpstream(upstream), OWNER)
    return build


@pytest.mark.parametrize("answer", [
    text("send_file is disabled because MCP Roots could not be verified safely. Check MCP client/server logs."),
    text("An error occurred (code: MEDIA-ERR-001). Check mcp_errors.log for details."),
    text("Voice file must be .ogg or .opus format."), text("File not found: a.mp4"),
    text("Error executing tool send_file: Bunday fayl serverda yoʻq.", error=True),
])
async def test_a_failed_send_is_never_reported_as_done(world, answer):
    remote, _, _, executor = world(answer)
    queued = await remote.call_tool("send_file", {"chat_id": 1, "file_path": "a.mp4"})
    outcome = await executor.approve(queued["operation_id"], OWNER)
    assert outcome.status == "failed" and "Bajarilmadi" in outcome.badge
    status = await remote.status(queued["operation_id"])
    assert status["status"] == "failed" and status["reason"]


async def test_a_real_send_reports_its_message_number(world):
    remote, _, _, executor = world(text('{"ok": true, "kind": "photo", "message_id": 5}'))
    queued = await remote.call_tool("send_file", {"chat_id": 1, "file_path": "tg:me/1"})
    assert (await executor.approve(queued["operation_id"], OWNER)).status == "succeeded"
    assert (await remote.status(queued["operation_id"]))["done"] == [{"kind": "photo", "message_id": 5}]


@pytest.mark.parametrize("ok", ["Message sent successfully.", "Message 5 deleted.", "Chat 1 muted.",
                                "Contact A B added successfully.", "Folders reordered: [1]", "User 5 blocked."])
def test_ordinary_success_texts_stay_successful(ok):
    assert failure(text(ok)) is None and receipt(text(ok)) == []


async def test_batch_is_one_approval_and_nothing_runs_before_it(world):
    remote, upstream, notifier, executor = world(
        text('{"ok": true, "kind": "photo", "message_id": 5}'), text("Fayl buzilgan", error=True))
    actions = [{"tool": "send_file", "arguments": {"chat_id": "me", "file_path": "tg:me/1", "caption": "a"}},
               {"tool": "send_voice", "arguments": {"chat_id": "me", "file_path": "tg:me/2"}}]
    queued = await remote.call_tool("send_batch", {"actions": actions})
    assert queued["status"] == "pending_approval" and upstream.calls == [] and len(notifier.operations) == 1
    outcome = await executor.approve(queued["operation_id"], OWNER)
    assert outcome.status == "failed" and "2-amal" in outcome.user_message
    status = await remote.status(queued["operation_id"])
    assert status["done"] == [{"kind": "photo", "message_id": 5}] and "2-amal" in status["reason"]


async def test_owner_media_batch_goes_at_once_and_stops_at_a_failure(world, monkeypatch):
    remote, upstream, notifier, _ = world(
        text('{"ok": true, "kind": "photo", "message_id": 5}'), text("Fayl buzilgan", error=True))
    monkeypatch.delenv("TELEGRAM_MCP_OUTSIDE_MEDIA_AUTO")
    action = {"tool": "send_file", "arguments": {"chat_id": "me", "file_path": "tg:me/1"}}
    result = await remote.call_tool("send_batch", {"actions": [action, action, action]})
    assert result["status"] == "failed" and result["not_sent"] == 1 and "2-amal" in result["reason"]
    assert result["done"] == [{"kind": "photo", "message_id": 5}]
    assert len(upstream.calls) == 2 and notifier.operations == []


async def test_mixed_batch_still_waits(world, monkeypatch):
    remote, upstream, notifier, _ = world()
    monkeypatch.delenv("TELEGRAM_MCP_OUTSIDE_MEDIA_AUTO")
    result = await remote.call_tool("send_batch", {"actions": [
        {"tool": "send_file", "arguments": {"chat_id": "me", "file_path": "tg:me/1"}},
        {"tool": "send_file", "arguments": {"chat_id": "me", "file_path": "tg:me/1",
                                            "schedule_date": "2030-01-01T10:00"}}]})
    assert result["status"] == "pending_approval" and upstream.calls == [] and len(notifier.operations) == 1


@pytest.mark.parametrize("bad", [
    {"tool": "delete_message", "arguments": {"chat_id": 1}}, {"tool": "send_message", "arguments": {"chat_id": 1}},
    {"tool": "send_file", "arguments": {"chat_id": 1, "caption": "x" * 201}}, {"tool": "send_file"},
])
async def test_batch_refuses_what_the_owner_could_not_judge(world, bad):
    remote, upstream, notifier, _ = world()
    good = {"tool": "send_file", "arguments": {"chat_id": "me", "file_path": "tg:me/1"}}
    with pytest.raises(ValueError):
        await remote.call_tool("send_batch", {"actions": [good, bad]})
    assert upstream.calls == [] and notifier.operations == []


def test_batch_card_shows_the_recipient_first():
    from src.services.core.telegram_mcp.approval_ui import batch_actions_preview

    line = batch_actions_preview({"actions": [
        {"tool": "send_file", "arguments": {"caption": "x" * 180, "chat_id": 55, "file_path": "tg:me/1"}}]})
    assert line.index("55") < line.index("tg:me/1") < line.index("xxx")


async def test_card_shows_the_result_even_when_the_button_answer_expired(monkeypatch):
    """Video tayyorlash uzoq choʻzilsa ham kartada natija va sabab qoladi."""
    from types import SimpleNamespace

    from src.services.core.admin_bot import handlers_callbacks
    from src.services.core.telegram_mcp import executor as executor_module
    from src.services.core.telegram_mcp.models import ExecutionOutcome

    class Executor:
        async def approve(self, _operation, _sender):
            return ExecutionOutcome("failed", "Bajarilmadi: <fayl>", "⚠️ Bajarilmadi", "op")

    class Event:
        sender_id, message, edits = OWNER, SimpleNamespace(message="karta", entities=[]), []

        async def answer(self, *_a, **_k):
            raise RuntimeError("QUERY_ID_INVALID")

        async def edit(self, body, **_k):
            self.edits.append(body)

    async def default():
        return Executor()

    monkeypatch.setattr(executor_module, "get_default_executor", default)
    event = Event()
    await handlers_callbacks._handle_mcp_callback(None, event, "mcp:approve:op")
    assert event.edits == ["karta\n\n⚠️ Bajarilmadi\nBajarilmadi: &lt;fayl&gt;"]
