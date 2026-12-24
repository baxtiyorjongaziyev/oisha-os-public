"""Xodim ismi: Telegram ismidan olinadi, xodim soʻragan ism ustun turadi."""
import asyncio
from types import SimpleNamespace

from src.services.core.crm import staff_address, staff_tg_names as names
from src.services.core.dispatcher import handlers_address

TETAMURA_ID = 7100000001
SIGMONA_ID = 7100000002


def test_clean_first_name():
    assert names.clean_first_name("Tetamura Business Asisstant Jon Work") == "Tetamura"
    assert names.clean_first_name("🌸 SIGMONA 🌸") == "Sigmona"
    assert names.clean_first_name("  Oʻgʻiloy ✨") == "Oʻgʻiloy"
    assert names.clean_first_name("Jon Branding Finansist") == ""  # ish akkaunti nomi
    assert names.clean_first_name("Sh.") == ""
    assert names.clean_first_name("💼") == ""


def test_parse_call_me():
    assert names.parse_call_me("Oisha, menga Aziza opa deb murojaat qiling") == "Aziza opa"
    assert names.parse_call_me('Meni "Sigmon" deb chaqiring!') == "Sigmon"
    assert names.parse_call_me("Зови меня Тетамура!") == "Тетамура"
    assert names.parse_call_me("oisha call me Epsigul please") == "Epsigul"
    assert names.parse_call_me("menga ham yordam bering") == ""


def test_record_and_read(tmp_path):
    db = str(tmp_path / "crm.db")
    assert names.read_names(db) == {}
    assert names.record_names([(SIGMONA_ID, "🌸 Sigmona 🌸"), (5, "💼"), (None, "Ali")], db) == 1
    assert names.read_names(db) == {SIGMONA_ID: "Sigmona"}
    names.record_names([(SIGMONA_ID, "Sigmon")], db)
    assert names.read_names(db) == {SIGMONA_ID: "Sigmon"}
    assert names.record_preferred(SIGMONA_ID, "Sigmonoy", db, said_text="menga Sigmonoy deb ayting")
    assert names.read_preferred(db) == {SIGMONA_ID: "Sigmonoy"}


def test_address_order(tmp_path, monkeypatch):
    db = str(tmp_path / "crm.db")
    monkeypatch.setattr(staff_address, "_db_path", lambda: db)
    sigmona = SimpleNamespace(slug="sigmona", name="Sigmona Sigmayeva", tg_user_id=SIGMONA_ID)
    tetamura = SimpleNamespace(slug="tetamura", name="Tetamura Tetaborova", tg_user_id=TETAMURA_ID)

    assert staff_address.address_name_of(sigmona) == "Sigmon"  # saqlangan ism
    names.record_names([(SIGMONA_ID, "Sigmon 🌷"), (TETAMURA_ID, "Tetamura Business")], db)
    assert staff_address.address_name_of(sigmona) == "Sigmon"  # Telegram ismi
    assert staff_address.address_name_of(tetamura) == "Tetamurabonu"  # saqlangan ism ustun
    names.record_preferred(SIGMONA_ID, "Sigmonoy", db)
    assert staff_address.address_name_of(sigmona) == "Sigmonoy"  # xodim soʻragani eng ustun
    names.record_preferred(TETAMURA_ID, "Tetamura opa", db)
    assert staff_address.address_name_of(tetamura) == "Tetamura opa"
    assert staff_address.address_name_of({"key": "sigmona", "name": "Sigmona", "user_id": SIGMONA_ID}) == "Sigmonoy"


def test_refresh_from_client(tmp_path):
    db = str(tmp_path / "crm.db")

    class Client:
        async def get_entity(self, uid):
            if uid == SIGMONA_ID:
                return SimpleNamespace(first_name="SIGMONA ✨")
            raise ValueError("topilmadi")

    assert asyncio.run(names.refresh_from_client(Client(), db_path=db)) == 1
    assert names.read_names(db) == {SIGMONA_ID: "Sigmona"}


def test_remember_staff_names_skips_clients(tmp_path):
    db = str(tmp_path / "crm.db")
    assert names.remember_staff_names([(SIGMONA_ID, "Sigmon"), (123456, "Mijoz Ali")], db) == 1
    assert names.read_names(db) == {SIGMONA_ID: "Sigmon"}


class _Msg:
    def __init__(self, text, user_id, chat_type="private", reply_to_bot=False):
        self.text = text
        self.from_user = SimpleNamespace(id=user_id, is_bot=False)
        self.chat = SimpleNamespace(type=chat_type)
        self.reply_to_message = SimpleNamespace(from_user=SimpleNamespace(is_bot=True)) if reply_to_bot else None
        self.answers = []

    async def answer(self, text, **kw):
        self.answers.append(text)


def test_call_me_handler_saves_for_staff_only(tmp_path):
    db = str(tmp_path / "crm.db")
    staff = _Msg("Menga Sigmonoy deb murojaat qiling", SIGMONA_ID)
    assert asyncio.run(handlers_address.handle_call_me(staff, db_path=db)) is True
    assert names.read_preferred(db) == {SIGMONA_ID: "Sigmonoy"}
    assert "Sigmonoy" in staff.answers[0]

    stranger = _Msg("Menga Ali aka deb murojaat qiling", 123456)
    assert asyncio.run(handlers_address.handle_call_me(stranger, db_path=db)) is False
    group_not_for_bot = _Msg("menga Sigmon deb ayting", SIGMONA_ID, chat_type="supergroup")
    assert handlers_address.wants_call_me(group_not_for_bot) is False
    group_reply = _Msg("menga Sigmon deb ayting", SIGMONA_ID, chat_type="supergroup", reply_to_bot=True)
    assert handlers_address.wants_call_me(group_reply) is True


def test_omeganzerin_full_name_wins_over_telegram(tmp_path, monkeypatch):
    db = str(tmp_path / "crm.db")
    monkeypatch.setattr(staff_address, "_db_path", lambda: db)
    omegan_id = 7100000003
    names.record_names([(omegan_id, "Omeganaxon 🌸")], db)
    member = SimpleNamespace(slug="omeganzerin", name="Omeganzerin", tg_user_id=omegan_id)
    assert staff_address.address_name_of(member) == "Omeganzerin"
    assert staff_address.address_name("omeganzerin", "Omeganzerin") == "Omeganzerin"
