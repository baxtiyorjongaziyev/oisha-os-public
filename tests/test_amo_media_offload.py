from unittest.mock import Mock

import pytest

from scripts.amo_media_offload import FILES, Archive, batch, check_document, kind


@pytest.fixture
def sample():
    return {
        "uuid": "00000000-0000-4000-8000-000000000001",
        "size": 3,
        "version_uuid": "one",
        "name": "sticker",
        "metadata": {"extension": "png"},
        "is_trashed": False,
        "deleted_at": None,
        "has_multiple_versions": False,
    }


def test_scope(sample):
    assert kind(sample) == "png"
    assert kind(dict(sample, name="tg_123_sticker")) == "png"
    assert (
        kind(dict(sample, name="AnimatedSticker", metadata={"extension": "tgs"}))
        == "tgs"
    )
    assert not kind(dict(sample, name="sticker-contract"))
    assert not kind(dict(sample, has_multiple_versions=True))
    assert not kind(dict(sample, is_trashed=True))
    assert (
        kind(dict(sample, metadata={"extension": "mp3", "mime_type": "audio/mpeg"}))
        == "mp3"
    )


@pytest.mark.parametrize("failure", ["verify", "receipt", "changed", "links", "none"])
def test_delete_gate(sample, failure):
    a = Mock()
    a.entities.side_effect = [
        [("leads", 1)],
        [("leads", 2 if failure == "links" else 1)],
    ]
    a.call.side_effect = [
        dict(sample, version_uuid="two" if failure == "changed" else "one"),
        {},
        None,
    ]
    if failure in ("verify", "receipt"):
        getattr(a, failure).side_effect = ValueError("test")
    if failure != "none":
        with pytest.raises(ValueError):
            Archive.move(a, sample)
        assert all("DELETE" not in c.args for c in a.call.call_args_list)
    else:
        Archive.move(a, sample)
        a.call.assert_any_call(FILES, "DELETE", [{"uuid": sample["uuid"]}])
        assert a.verify.call_count == 2
        a.receipt.assert_called_once()


def test_same_length_corruption():
    a = Mock(root="root")
    a.files.get.return_value.execute.return_value = {
        "trashed": False,
        "shared": False,
        "parents": ["root"],
        "size": 3,
    }
    a.files.get_media.return_value.execute.return_value = b"bad"
    with pytest.raises(ValueError, match="checksum"):
        Archive.verify(a, "file", b"abc")


def test_orphan_requires_receipt(sample):
    a = Mock()
    a.entities.return_value = []
    a.standalone.side_effect = ValueError("missing TXT")
    with pytest.raises(ValueError, match="missing TXT"):
        Archive.move(a, sample)
    a.call.assert_not_called()
    a.receipt.assert_not_called()


def test_reuse_existing_receipt(sample):
    a = Mock(receipts={"Drive_" + sample["uuid"]: sample["uuid"]})
    a.call.return_value = sample
    a.source.return_value = b"link\n"
    Archive.standalone(a, sample["uuid"], "link")
    a.http.post.assert_not_called()


def test_failed_first_batch_does_not_starve_queue():
    queue = list(range(12))
    assert batch(queue, 5, 0) == [0, 1, 2, 3, 4]
    assert batch(queue, 5, 900) == [5, 6, 7, 8, 9]
    assert batch(queue, 5, 1800) == [10, 11, 0, 1, 2]
    assert batch([], 5, 0) == []
    assert sorted(batch(queue, 250, 900)) == queue


@pytest.mark.parametrize(
    ("extension", "mime", "expected"),
    [
        ("mp4", "video/mp4", "mp4"),
        ("MP4", "video/mp4", "mp4"),
        ("MOV", "video/quicktime", "mov"),
        ("mov", "video/quicktime", "mov"),
        ("mp4", "audio/mp4", None),
        ("mov", "video/mp4", None),
        ("webm", "video/webm", None),
    ],
)
def test_video_scope(sample, extension, mime, expected):
    video = dict(
        sample, name="clip", metadata={"extension": extension, "mime_type": mime}
    )
    assert kind(video) == expected
    assert not kind(dict(video, is_trashed=True))
    assert not kind(dict(video, has_multiple_versions=True))


@pytest.mark.parametrize(
    ("extension", "mime", "expected"),
    [
        ("JPG", "image/jpeg", "jpg"),
        ("jpg", "image/jpeg", "jpg"),
        ("png", "image/png", "png"),
        ("PNG", "image/png", "png"),
        ("jpg", "image/png", None),
        ("png", "image/jpeg", None),
        ("jpg", None, None),
        ("jpe", "image/jpeg", "jpe"),
        ("JPE", "image/jpeg", "jpe"),
        ("jpe", "image/png", None),
        ("jpe", None, None),
        ("webp", "image/webp", None),
    ],
)
def test_image_scope(sample, extension, mime, expected):
    photo = dict(
        sample, name="photo", metadata={"extension": extension, "mime_type": mime}
    )
    assert kind(photo) == expected
    assert not kind(dict(photo, is_trashed=True))
    assert not kind(dict(photo, has_multiple_versions=True))
    assert not kind(dict(photo, deleted_at=1))


@pytest.mark.parametrize(
    ("ext", "mime"),
    [
        ("pdf", "application/pdf"),
        ("doc", "application/msword"),
        (
            "docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("xls", "application/vnd.ms-excel"),
        ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("ico", "image/vnd.microsoft.icon"),
        ("ico", "image/x-icon"),
        ("svg", "image/svg+xml"),
    ],
)
def test_documents(sample, ext, mime):
    doc = dict(
        sample, name="file", metadata={"extension": ext.upper(), "mime_type": mime}
    )
    assert kind(doc) == ext
    assert not kind(dict(doc, has_multiple_versions=True))
    assert not kind(dict(doc, metadata={"extension": ext, "mime_type": "text/plain"}))


@pytest.mark.parametrize("mime", ["text/plain", "application/pdf", ""])
def test_txt_never_moved(sample, mime):
    item = dict(
        sample, name="Drive_receipt", metadata={"extension": "txt", "mime_type": mime}
    )
    a = Mock()
    with pytest.raises(ValueError, match="ineligible"):
        Archive.move(a, item)
    a.source.assert_not_called()
    a.call.assert_not_called()


@pytest.mark.parametrize(
    ("ext", "valid"),
    [
        ("xls", bytes.fromhex("d0cf11e0a1b11ae1") + "Workbook".encode("utf-16-le")),
        ("svg", b"<svg width='2'></svg>"),
    ],
)
def test_missing_mime_requires_signature(sample, ext, valid):
    doc = dict(sample, name="file", metadata={"extension": ext, "mime_type": ""})
    assert kind(doc) == ext
    check_document(doc, valid)
    a = Mock()
    a.source.return_value = b"invalid"
    with pytest.raises(ValueError, match="signature"):
        Archive.move(a, doc)
    a.copy.assert_not_called()
    a.call.assert_not_called()
