"""Only fetch private, manifest-pinned lesson assets. Do not cache media on disk."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .inspect_posts import validate


class Drive:
    def __init__(self, config: dict, files: Any = None):
        self.config = config
        self.files = files
        self.folder = config["folder_id"]

    def _connect(self):
        if self.files is None:
            from src.services.core.gdrive import GoogleDriveSync
            from src.settings import settings

            self.files = GoogleDriveSync(settings.GSHEET_CREDS_FILE).service.files()
        return self.files

    def _metadata(self, file_id: str) -> dict:
        info = self._connect().get(
            fileId=file_id, fields="name,size,mimeType,parents,trashed,shared"
        ).execute()
        if (info.get("trashed") is not False or info.get("shared") is not False
                or info.get("parents") != [self.folder]):
            raise ValueError("Expected a private course file")
        return info

    def _read(self, file_id, name, size, digest, *, pdf=False):
        meta = self._metadata(file_id)
        if meta["name"] != name or int(meta["size"]) != size or not 0 < size < 49_000_000:
            raise ValueError("Unexpected file metadata")
        if pdf and meta["mimeType"] != "application/pdf":
            raise ValueError("Expected PDF")
        body = self._connect().get_media(fileId=file_id).execute()
        if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("Course asset failed integrity check")
        return body

    def pdf(self, row: dict) -> bytes:
        return self._read(row["pdf_id"], f"PS-{row['day']:02d}.pdf",
                          row["pdf_bytes"], row["pdf_sha256"], pdf=True)

    def lessons(self) -> list[dict]:
        cfg = self.config
        raw = self._read(cfg["plan_id"], "plan.json", cfg["plan_bytes"], cfg["plan_sha256"])
        rows = json.loads(raw.decode("utf-8-sig"))
        for row, video in zip(rows, cfg["videos"], strict=True):
            for field in ("caption", "video_bytes", "video_sha256", "pdf_id"):
                row[field] = video[field]
        validate(rows)
        return rows
