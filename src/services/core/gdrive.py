import os
import logging
from typing import Optional

try:
    from src.services.core.google_client import build
    from googleapiclient.http import MediaFileUpload
    from google.oauth2 import service_account
except ImportError:
    build = None
    MediaFileUpload = None
    service_account = None

logger = logging.getLogger(__name__)


class GoogleDriveSync:
    """
    Manages Google Drive uploads for Oisha-OS media synchronization.
    """

    SCOPES = ["https://www.googleapis.com/auth/drive"]

    def __init__(self, creds_file: str):
        """Authenticate via service account or explicitly configured user OAuth.

        OAuth is required when files must use a personal account's storage
        quota. No tokens are committed or logged.
        """
        self.creds_file = creds_file
        mode = os.getenv("GDRIVE_AUTH_MODE", "service_account").strip().lower()
        if mode == "auto":
            oauth_file = os.getenv("GDRIVE_OAUTH_TOKEN_FILE", "").strip()
            mode = "oauth" if oauth_file and os.path.isfile(oauth_file) else "service_account"
        if mode == "oauth":
            from google.oauth2.credentials import Credentials
            from google.auth.transport.requests import Request

            token_path = os.getenv("GDRIVE_OAUTH_TOKEN_FILE", "").strip()
            if not token_path or not os.path.isfile(token_path):
                raise RuntimeError("GDRIVE_OAUTH_TOKEN_FILE is missing/inaccessible")
            self.creds = Credentials.from_authorized_user_file(
                token_path, scopes=self.SCOPES
            )
            if not self.creds.valid:
                if not self.creds.refresh_token:
                    raise RuntimeError("Google Drive OAuth refresh token missing")
                self.creds.refresh(Request())
        elif mode == "service_account":
            if service_account is None:
                raise RuntimeError("google-auth service-account support unavailable")
            self.creds = service_account.Credentials.from_service_account_file(
                creds_file, scopes=self.SCOPES
            )
        else:
            raise ValueError("GDRIVE_AUTH_MODE must be auto, oauth or service_account")
        if build is None:
            raise RuntimeError("google-api-python-client unavailable")
        self.service = build("drive", "v3", credentials=self.creds)

    def upload_file(
        self, file_path: str, folder_id: Optional[str] = None
    ) -> Optional[str]:
        """
        Uploads a local file to Google Drive and returns the shareable link.
        """
        try:
            file_name = os.path.basename(file_path)
            file_metadata = {"name": file_name}
            if folder_id:
                file_metadata["parents"] = [folder_id]

            media = MediaFileUpload(file_path, resumable=True)
            uploaded_file = (
                self.service.files()
                .create(body=file_metadata, media_body=media, fields="id, webViewLink", supportsAllDrives=True)
                .execute()
            )

            # Make readable for the user (anyone with the link - optional, depends on security)
            # self.service.permissions().create(
            #     fileId=uploaded_file.get('id'),
            #     body={'type': 'anyone', 'role': 'viewer'}
            # ).execute()

            logger.info(
                f"[GDRIVE] Uploaded {file_name} successfully: {uploaded_file.get('id')}"
            )
            return uploaded_file.get("webViewLink")

        except Exception as e:
            logger.error(f"[GDRIVE] Upload error: {e}")
            return None

    def create_folder(
        self, folder_name: str, parent_id: Optional[str] = None
    ) -> Optional[str]:
        """Creates a directory in Google Drive."""
        try:
            file_metadata = {
                "name": folder_name,
                "mimeType": "application/vnd.google-apps.folder",
            }
            if parent_id:
                file_metadata["parents"] = [parent_id]

            folder = (
                self.service.files().create(body=file_metadata, fields="id", supportsAllDrives=True).execute()
            )
            return folder.get("id")
        except Exception as e:
            logger.error(f"[GDRIVE] Error creating folder: {e}")
            return None
    
    def search_files(self, query: str) -> list:
        """
        Searches for files in Google Drive by name.
        """
        try:
            results = (
                self.service.files()
                .list(
                    q=f"name contains '{query}'",
                    fields="files(id, name, webViewLink, mimeType)",
                )
                .execute()
            )
            return results.get("files", [])
        except Exception as e:
            logger.error(f"[GDRIVE] Search error: {e}")
            return []

    def download_file(self, file_id: str, dest_path: str) -> bool:
        """
        Downloads a file from Google Drive to the local filesystem.
        """
        try:
            from googleapiclient.http import MediaIoBaseDownload
            
            request = self.service.files().get_media(fileId=file_id)
            with open(dest_path, "wb") as fh:
                downloader = MediaIoBaseDownload(fh, request)
                done = False
                while done is False:
                    status, done = downloader.next_chunk()
            
            logger.info(f"[GDRIVE] Downloaded {file_id} to {dest_path}")
            return True
        except Exception as e:
            logger.error(f"[GDRIVE] Download error: {e}")
            return False

    def list_recent_files(self, limit: int = 10) -> list:
        """
        Lists recent files in Google Drive.
        """
        try:
            results = (
                self.service.files()
                .list(
                    pageSize=limit,
                    orderBy="modifiedTime desc",
                    fields="files(id, name, webViewLink, mimeType)",
                )
                .execute()
            )
            return results.get("files", [])
        except Exception as e:
            logger.error(f"[GDRIVE] List recent files error: {e}")
            return []
