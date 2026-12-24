from src.settings import AppSettings, normalize_telegram_chat_id


def test_normalize_telegram_chat_id_converts_raw_supergroup_id():
    assert normalize_telegram_chat_id(-9000001009) == -1009000001009


def test_normalize_telegram_chat_id_preserves_canonical_and_small_group_ids():
    assert normalize_telegram_chat_id(-1009000001008) == -1009000001008
    assert normalize_telegram_chat_id(-12345) == -12345


def test_tasks_group_id_is_normalized_for_topic_delivery():
    settings = AppSettings(TASKS_GROUP_ID=-9000001009)

    assert settings.TASKS_GROUP_ID == -1009000001009
