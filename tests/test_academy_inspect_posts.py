"""No channel access or production course data. All attachments are synthetic."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace as Obj

import pytest

from src.services.core.academy_delivery.inspect_posts import Conflict, matches, validate


def _lesson(n):
    nn, tag = f"{n:02d}", f"#PS_{n:02d}"
    return {
        "day": n, "date": (date(2026, 12, 26) + timedelta(days=n)).isoformat(),
        "tag": tag, "title": f"Demo title {nn}",
        "caption": f"{nn}/64  ·  Pro Sotuvchi  ·  10:00\nDemo title {nn}\n{tag}",
        "pdf_caption": f"{nn}/64  ·  Mashq daftari\nDemo title {nn}\n{tag} #PS_Daftar",
        "pdf_id": f"mock_{nn}", "pdf_bytes": 200 + n, "video_bytes": 1000 + n,
        "pdf_sha256": f"{n:064x}", "video_sha256": f"{n+300:064x}",
        "quiz": {
            "question": f"PS {nn}/64 · Demo {n}?",
            "options": ["Alpha", "Beta", "Gamma"], "correct_option": 2,
            "explanation": "Example.",
        },
    }


ROW = _lesson(4)
TODAY = datetime(2026, 12, 29, 20, tzinfo=UTC)


def _file(caption, mime="video/mp4", size=9900, stamp=TODAY):
    doc = Obj(mime_type=mime, size=size)
    return Obj(media=Obj(document=doc), message=caption, date=stamp)


def _poll(question, quiz=True, caption="", public=False):
    poll = Obj(question=Obj(text=question), quiz=quiz, public_voters=public)
    return Obj(media=Obj(poll=poll), message=caption, date=TODAY)


@pytest.fixture
def rows():
    return [_lesson(n) for n in range(1, 65)]


def test_full_plan_and_bounds(rows):
    assert validate(rows) is None
    for invalid in (None, {}, rows[:63], rows + [rows[0]], rows[::-1]):
        with pytest.raises(ValueError):
            validate(invalid)


@pytest.mark.parametrize("key,value", [
    ("date", "2027-01-02"), ("day", True), ("tag", "#PS_64"),
    ("caption", "01/64 · Pro Sotuvchi · Label #PS_012"), ("pdf_caption", ""),
    ("caption", "01/64 · Pro Sotuvchi · Label #PS_01 #PS_02"),
    ("pdf_bytes", 49_000_000), ("video_bytes", -1), ("video_bytes", True),
    ("pdf_bytes", 202), ("video_bytes", 1002),
    ("pdf_id", "../file"), ("pdf_id", "  "), ("pdf_id", "mock_02"),
    ("video_sha256", "f" * 63), ("pdf_sha256", "Q" * 64),
    ("video_sha256", _lesson(2)["video_sha256"]), ("pdf_sha256", None),
    ("quiz", None),
])
def test_broken_or_ambiguous_manifest(rows, key, value):
    rows[0][key] = value
    with pytest.raises(ValueError):
        validate(rows)


@pytest.mark.parametrize("key,value", [
    ("options", ["A", "  A  "]), ("options", ["A", "  "]), ("options", ["A"]),
    ("options", ["A", "B" * 101]), ("options", ["A", 7]), ("options", "AB"),
    ("correct_option", False), ("correct_option", 0), ("correct_option", 4),
    ("question", "PS 02/64 · Demo"), ("question", "PS 01/64 · " + "x" * 255),
    ("explanation", "  "), ("explanation", "a" * 201),
])
def test_unpublishable_quiz(rows, key, value):
    rows[0]["quiz"][key] = value
    with pytest.raises(ValueError):
        validate(rows)


def test_mixed_history_does_not_conflate_three_slots_or_dates():
    video = _file(ROW["caption"])
    pdf = _file(ROW["pdf_caption"], "application/pdf", ROW["pdf_bytes"])
    quiz = _poll(ROW["quiz"]["question"])
    unrelated = [_file(_lesson(3)["caption"]), _poll(_lesson(9)["quiz"]["question"]),
                 _file("Other video"), Obj(message="Ordinary notice", date=TODAY)]
    messages = [video, pdf, quiz, *unrelated]
    for kind, expected in [("video", video), ("pdf", pdf), ("quiz", quiz)]:
        assert matches(messages, ROW, kind) == [expected]
        assert matches(unrelated, ROW, kind) == []
    with pytest.raises(ValueError):
        matches(messages, ROW, "audio")


def test_transcodes_tags_and_edited_captions_preserve_every_matching_post():
    by_header = _file("04/64   ·\n Pro Sotuvchi  ·  12:00")
    by_tag = _file("Different words #PS_04")
    by_size = _file("Renamed", size=ROW["video_bytes"])
    by_attr = Obj(video=Obj(size=42), raw_text="Test\n#PS_04")
    other = _file("Other #PS_040 #PS_04A x#PS_04")
    expected = [by_header, by_tag, by_size, by_attr]
    assert matches([*expected, other], ROW, "video") == expected
    assert matches([*expected, other], ROW, "pdf") == []


def test_document_size_and_file_name():
    by_size = _file("", "application/pdf", ROW["pdf_bytes"])
    by_name = _file("Draft #PS_04", "application/octet-stream", ROW["pdf_bytes"])
    by_name.media.document.attributes = [Obj(file_name="demo.PDF")]
    assert matches([by_size, by_name], ROW, "pdf") == [by_size, by_name]


def test_wrong_pdf_or_modified_answers_require_review_without_resend():
    poll = _poll(ROW["quiz"]["question"])
    poll.media.poll.answers = [Obj(text=Obj(text="Different"))]
    with pytest.raises(Conflict):
        matches([poll], ROW, "quiz")
    with pytest.raises(Conflict):
        matches([_file(ROW["pdf_caption"], "application/pdf", 42)], ROW, "pdf")


@pytest.mark.parametrize("kind,message", [
    ("video", _file("04/64 · Pro Sotuvchi · Demo #PS_05")),
    ("video", _file("05/64 · Pro Sotuvchi · Demo #PS_04")),
    ("video", _file("04/64 · Pro Sotuvchi", "application/pdf")),
    ("pdf", _file(ROW["pdf_caption"], "video/mp4")),
    ("pdf", _file(ROW["pdf_caption"], "text/plain")),
    ("pdf", Obj(media=Obj(photo=Obj()), message="04/64")),
    ("pdf", _file("04/64 edit", "application/pdf")),
    ("video", _file("Demo title 04")),
    ("video", _file("")),
    ("video", _file(_lesson(3)["caption"], size=ROW["video_bytes"])),
    ("video", Obj(message=ROW["caption"])),
    ("quiz", _poll("", caption="04/64")),
    ("quiz", _poll("PS 04/64 · ")),
    ("quiz", _poll("PS 04/64 · Changed?")),
    ("quiz", _poll(ROW["quiz"]["question"], quiz=False)),
    ("quiz", _poll(ROW["quiz"]["question"], public=True)),
    ("quiz", _poll(None)),
    ("quiz", Obj(message=ROW["quiz"]["question"])),
])
def test_ambiguous_evidence_blocks_resend(kind, message):
    with pytest.raises(Conflict):
        matches([message], ROW, kind)


def test_normalized_poll_question_and_day_alone_not_proof():
    photo = Obj(date=TODAY, media=Obj(photo=Obj()))
    quiz = _poll("PS  04/64 \n ·  Demo 4?")
    old = _file("", stamp=TODAY - timedelta(days=1))
    assert matches([photo, quiz], ROW, "quiz") == [quiz]
    assert matches([photo, old, quiz], ROW, "video") == []
    assert matches([photo, old, quiz], ROW, "pdf") == []


def test_pinned_lesson_links_and_quiz_caption_are_not_files():
    index = Obj(message="Lessons\n04/64 #PS_04\n05/64 #PS_05")
    preview = Obj(message=index.message, media=Obj(webpage=Obj()),
                  video=Obj(size=ROW["video_bytes"]))
    link = Obj(message="04/64 #PS_04", media=Obj(webpage=Obj()))
    quiz = _poll(ROW["quiz"]["question"], caption=ROW["quiz"]["question"])
    for kind in ("video", "pdf"):
        assert matches([index, link, preview, quiz], ROW, kind) == []


def test_utc_date_conversion_and_prior_day_recovery():
    earlier = TODAY.replace(hour=18, tzinfo=None)
    assert matches([_file("", stamp=earlier)], ROW, "video") == []
    later = TODAY + timedelta(days=1)
    replay = _file(ROW["caption"], stamp=later)
    assert matches([replay], ROW, "video") == [replay]
