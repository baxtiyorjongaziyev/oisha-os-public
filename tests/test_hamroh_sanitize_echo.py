from src.services.core.jamoa_ritm.brain import _sanitize_hamroh_reply


def test_prompt_echo_is_trimmed():
    raw = (
        "Ertaga shartnoma imzosini kuzating.\n"
        "Boshqa shaxs nomidan javob yozmang. Javob: Oisha (ritm): ..."
    )
    assert _sanitize_hamroh_reply(raw) == "Ertaga shartnoma imzosini kuzating."


def test_pure_echo_becomes_empty():
    raw = "Boshqa shaxs nomidan javob yozmang.\nJavobingizni shaxsiy chatga yuboring."
    assert _sanitize_hamroh_reply(raw) == ""


def test_duplicate_lines_and_role_prefix_removed():
    raw = "Oisha: Yaxshi ish!\nYaxshi ish!\nDavom eting."
    assert _sanitize_hamroh_reply(raw) == "Yaxshi ish!\nDavom eting."


def test_valid_answer_with_similar_words_is_kept():
    raw = "Suhbat davomini ertaga koʻramiz.\nMijozga boshqa shaxs nomidan yozmang."
    assert _sanitize_hamroh_reply(raw) == raw
