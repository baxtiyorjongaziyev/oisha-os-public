"""JonBranding document and media archive. Dry run unless explicitly applied."""

import argparse
import asyncio
import hashlib
import io
import logging
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
API = "https://jonbranding.amocrm.ru/api/v4"
FILES = "https://drive-b.amocrm.ru/v1.0/files"


DOCUMENTS = {
    "pdf": ("application/pdf",),
    "doc": ("application/msword",),
    "docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    "xls": ("application/vnd.ms-excel",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
    "ico": ("image/vnd.microsoft.icon", "image/x-icon"),
    "svg": ("image/svg+xml",),
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def kind(x):
    if (
        x.get("is_trashed") is not False
        or x.get("deleted_at")
        or x.get("has_multiple_versions") is not False
    ):
        return None
    meta = x.get("metadata") or {}
    ext = str(meta.get("extension")).lower()
    if ext in DOCUMENTS:
        mime = meta.get("mime_type") or ""
        if mime in DOCUMENTS[ext] or (ext in ("xls", "svg") and not mime):
            return ext
        return None
    if (ext, meta.get("mime_type")) in (
        ("jpe", "image/jpeg"),
        ("jpg", "image/jpeg"),
        ("png", "image/png"),
        ("mp4", "video/mp4"),
        ("mov", "video/quicktime"),
    ):
        return ext
    if ext == "mp3" and meta.get("mime_type") in ("audio/mpeg", "audio/mp3"):
        return ext
    if ext in ("png", "tgs", "webp", "webm") and re.fullmatch(
        r"(?:tg_\d+_)?(?:animated)?sticker(?:\." + ext + ")?", x["name"], re.IGNORECASE
    ):
        return ext
    return None


def check_document(x, data):
    """Some amoCRM XLS and SVG entries have no MIME. Never render or execute them."""
    if x["metadata"].get("mime_type"):
        return
    if kind(x) == "xls":
        require(
            data.startswith(bytes.fromhex("d0cf11e0a1b11ae1"))
            and any(name.encode("utf-16-le") in data for name in ("Workbook", "Book")),
            "XLS signature",
        )
    elif kind(x) == "svg":
        prefix = data[:4096].removeprefix(bytes.fromhex("efbbbf")).lstrip()
        require(re.match(rb"(?:<\?xml[^>]*\?>\s*)?<svg[\s>]", prefix), "SVG signature")


def client():
    from scripts.safe_crm_drive_sync import (
        GoogleDriveSync,
        check_drive_access,
        settings,
    )
    from src.services.core.crm.amocrm_sync import AmoCRMSync
    from src.services.core.crm.drive_oauth_onboarding import expected_email, token_path

    require(expected_email(), "missing owner")
    os.environ.update(
        GDRIVE_AUTH_MODE="oauth",
        GDRIVE_OAUTH_TOKEN_FILE=str(token_path()),
        GDRIVE_EXPECTED_EMAIL=expected_email(),
    )
    root = settings.GDRIVE_OFFLOAD_FOLDER_ID
    drive = GoogleDriveSync(settings.GSHEET_CREDS_FILE)
    asyncio.run(check_drive_access(drive, root))
    files = drive.service.files()
    require(
        files.get(fileId=root, fields="shared").execute(num_retries=4).get("shared")
        is False,
        "shared root",
    )
    amo = AmoCRMSync()
    amo._load_token()
    return Archive(amo._get_headers(), files, root)


class Archive:
    def __init__(self, headers, files, root):
        self.headers, self.files, self.root = headers, files, root
        self.http = requests.Session()
        account = self.call(API + "/account?with=drive_url")
        require(
            account["id"] == 32681154
            and account["drive_url"].rstrip("/") + "/v1.0/files" == FILES,
            "account",
        )

    def call(self, url, method="GET", body=None, missing=False):
        time.sleep(0.21)
        resp = self.http.request(
            method,
            url,
            headers=self.headers,
            json=body,
            timeout=40,
            allow_redirects=False,
        )
        if missing and resp.status_code == 404:
            return None
        if resp.status_code == 204:
            return {}
        require(resp.status_code in (200, 201), f"{method} {resp.status_code}")
        return resp.json()

    def rows(self, url, key):
        for page in range(1, 1001):
            result = self.call(f"{url}?limit=250&page={page}")
            if not result:
                return
            yield from result["_embedded"][key]
            if not result.get("_links", {}).get("next"):
                return
        raise ValueError("pagination")

    def entities(self, uid):
        items = self.call(f"{API}/files/{uid}/links")["entities"]
        targets = {(e["entity_type"], int(e["id"])) for e in items}
        require(
            all(
                t in ("leads", "contacts", "companies", "customers") and i > 0
                for t, i in targets
            ),
            "unlinked",
        )
        return sorted(targets)

    def source(self, x):
        url = x["_links"]["download"]["href"]
        for _ in range(4):
            u = urlsplit(url)
            require(
                u.scheme == "https"
                and u.netloc
                in (
                    "drive-a.amocrm.ru",
                    "drive-b.amocrm.ru",
                    "hb.ru-msk.vkcloud-storage.ru",
                ),
                "download host",
            )
            headers = self.headers if u.netloc.endswith(".amocrm.ru") else {}
            r = self.http.get(url, headers=headers, allow_redirects=False, timeout=60)
            if r.is_redirect:
                url = r.headers["Location"]
                continue
            require(
                r.status_code == 200 and len(r.content) == x["size"] > 0, "source size"
            )
            return r.content
        raise ValueError("redirect")

    def copy(self, x, data):
        from googleapiclient.http import MediaIoBaseUpload

        key = str(UUID(x["uuid"])) + "-" + str(UUID(x["version_uuid"]))
        q = f"'{self.root}' in parents and trashed=false and appProperties has {{ key='amoMedia' and value='{key}' }}"
        found = self.files.list(q=q, fields="files(id),nextPageToken").execute(
            num_retries=4
        )
        require(
            not found.get("nextPageToken") and len(found["files"]) <= 1,
            "ambiguous copy",
        )
        if found["files"]:
            return found["files"][0]["id"]
        name = re.sub(r"[\x00-\x1f/\\]", "_", x["name"])
        if not name.lower().endswith("." + kind(x)):
            name += "." + kind(x)
        body = {
            "name": key[:8] + "_" + name,
            "parents": [self.root],
            "appProperties": {"amoMedia": key},
        }
        media = MediaIoBaseUpload(io.BytesIO(data), mimetype="application/octet-stream")
        return self.files.create(body=body, media_body=media, fields="id").execute()[
            "id"
        ]

    def verify(self, fid, data):
        info = self.files.get(fileId=fid, fields="parents,shared,trashed,size").execute(
            num_retries=4
        )
        require(
            not info["trashed"]
            and not info["shared"]
            and info["parents"] == [self.root]
            and int(info["size"]) == len(data),
            "unsafe copy",
        )
        remote = self.files.get_media(fileId=fid).execute(num_retries=4)
        require(
            hashlib.sha256(remote).digest() == hashlib.sha256(data).digest(), "checksum"
        )

    def receipt(self, target, text):
        url = f"{API}/{target[0]}/{target[1]}/notes"
        note = next(
            (
                n
                for n in self.rows(url, "notes")
                if n["note_type"] == "common" and n["params"].get("text") == text
            ),
            None,
        )
        if not note:
            body = [{"note_type": "common", "params": {"text": text}}]
            note = self.call(url, "POST", body)["_embedded"]["notes"][0]
        check = self.call(url + "/" + str(int(note["id"])))
        require(
            check["entity_id"] == target[1] and check["params"]["text"] == text,
            "receipt",
        )

    def standalone(self, uid, text):
        name = "Drive_" + uid
        data = (text + "\n").encode()
        existing = self.receipts.get(name)
        if not existing:
            upload = self.call(
                FILES.replace("/files", "/sessions"),
                "POST",
                {
                    "file_name": name + ".txt",
                    "file_size": len(data),
                    "content_type": "text/plain",
                },
            )["upload_url"]
            require(
                urlsplit(upload).scheme == "https"
                and urlsplit(upload).netloc
                in ("drive-a.amocrm.ru", "drive-b.amocrm.ru"),
                "upload host",
            )
            r = self.http.post(
                upload,
                data=data,
                timeout=30,
                allow_redirects=False,
                headers={"Content-Type": "application/octet-stream"},
            )
            require(r.status_code == 200, f"upload {r.status_code}")
            existing = str(UUID(r.json()["uuid"]))
        meta = self.call(FILES + "/" + existing)
        require(not meta["is_trashed"] and self.source(meta) == data, "missing TXT")

    def move(self, x):
        uid = str(UUID(x["uuid"]))
        require(kind(x) and 0 < x["size"] <= 100 * 1024**2, "ineligible")
        targets = self.entities(uid)
        data = self.source(x)
        check_document(x, data)
        fid = self.copy(x, data)
        self.verify(fid, data)
        text = f"Google Drive | {kind(x).upper()} | {uid}\nhttps://drive.google.com/file/d/{fid}/view"
        if not targets:
            self.standalone(uid, text)
        for target in targets:
            self.receipt(target, text)
        self.verify(fid, data)
        require(self.entities(uid) == targets, "links changed")
        fresh = self.call(FILES + "/" + uid)
        require(
            kind(fresh) == kind(x)
            and all(fresh[k] == x[k] for k in ("uuid", "version_uuid", "size", "name")),
            "version changed",
        )
        self.call(FILES, "DELETE", [{"uuid": uid}])
        after = self.call(FILES + "/" + uid, missing=True)
        require(after is None or after.get("is_trashed"), "delete unconfirmed")
        print("verified", uid, fid, x["size"], targets, flush=True)


def batch(selected, limit, timestamp):
    """Rotate the bounded window every timer interval so failures cannot block later files."""
    if limit <= 0 or not selected:
        return []
    start = (int(timestamp) // 900 * limit) % len(selected)
    return (selected[start:] + selected[:start])[:limit]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument(
        "--type", choices=[*DOCUMENTS, "jpe", "jpg", "mp4", "mov", "mp3", "png", "tgs"]
    )
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    archive = client()
    rows = list(archive.rows(FILES, "files"))
    selected = [
        x
        for x in rows
        if 0 < x["size"] <= 100 * 1024**2
        and kind(x)
        and (not args.type or kind(x) == args.type)
    ]
    print(
        "inventory",
        len(rows),
        len(selected),
        sum(x["size"] for x in selected),
        flush=True,
    )
    if not args.apply:
        return
    archive.receipts = {
        x["name"].removesuffix(".txt"): str(UUID(x["uuid"]))
        for x in rows
        if x["name"].startswith("Drive_") and not x["is_trashed"]
    }
    skipped = 0
    for x in batch(selected, args.limit, time.time()):
        try:
            archive.move(x)
        except Exception as exc:  # noqa: BLE001 - isolate failures without logging signed URLs
            reason = type(exc).__name__
            if type(exc) is ValueError and re.fullmatch(
                r"[A-Za-z0-9 ]{1,32}", str(exc)
            ):
                reason = str(exc)
            print(
                "retained_or_pending",
                x["uuid"],
                reason,
                getattr(exc, "status_code", ""),
                flush=True,
            )
            skipped += 1
    if skipped:
        raise SystemExit(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 - prevent sensitive HTTP tracebacks
        print(
            "stopped",
            type(error).__name__,
            getattr(error, "status_code", ""),
            str(error) if type(error) is ValueError and len(str(error)) < 32 else "",
            sys.exc_info()[2].tb_lineno,
            flush=True,
        )
        raise SystemExit(1) from None
