"""Google Sheets append-only output and Google Drive screenshot upload helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import gspread
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as UserCredentials
from google.oauth2.service_account import Credentials as ServiceCredentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from tracker.storage import SHEET_HEADERS, format_sheet_row


SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive"]


class GoogleSheetsReporter:
    """Append-only writer for the Google Sheets Results tab."""

    def __init__(
        self,
        *,
        credentials_file: Path,
        spreadsheet_id: str,
        worksheet_name: str = "Results",
    ) -> None:
        if not credentials_file.exists():
            raise FileNotFoundError(
                f"Service account file not found: {credentials_file}. "
                "See README.md for Google Sheets setup."
            )

        creds = ServiceCredentials.from_service_account_file(
            str(credentials_file),
            scopes=SHEETS_SCOPES,
        )
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(spreadsheet_id)

        try:
            self.worksheet = spreadsheet.worksheet(worksheet_name)
        except gspread.WorksheetNotFound:
            self.worksheet = spreadsheet.add_worksheet(
                title=worksheet_name,
                rows=200,
                cols=len(SHEET_HEADERS),
            )

        self._ensure_headers()

    def _ensure_headers(self) -> None:
        existing_values = self.worksheet.get_all_values()
        if not existing_values or not any(
            str(cell).strip() for row in existing_values for cell in row
        ):
            self.worksheet.update("A1", [SHEET_HEADERS], value_input_option="RAW")
            return

        if existing_values[0] != SHEET_HEADERS:
            raise ValueError(
                f"Worksheet '{self.worksheet.title}' has unexpected headers: "
                f"{existing_values[0]!r}. Expected {SHEET_HEADERS!r}. "
                "No rows were modified."
            )

    def append_result(self, result: dict[str, Any]) -> None:
        """Append a single search result row without overwriting existing rows."""
        row = format_sheet_row(result)
        self.worksheet.append_rows([row], value_input_option="USER_ENTERED")


def create_drive_service(drive_oauth_file: Path, drive_token_file: Path):
    """Authenticate with OAuth 2.0 user credentials and return a Google Drive v3 client."""
    if not drive_oauth_file.exists():
        raise FileNotFoundError(
            f"OAuth client file not found: {drive_oauth_file}. "
            "See README.md for Google Drive upload setup."
        )

    creds: UserCredentials | None = None
    if drive_token_file.exists():
        creds = UserCredentials.from_authorized_user_file(
            str(drive_token_file),
            DRIVE_SCOPES,
        )

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())

    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(drive_oauth_file),
            DRIVE_SCOPES,
        )
        creds = flow.run_local_server(port=0)

    drive_token_file.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def upload_screenshot(
    drive_service,
    local_path: str,
    folder_id: str | None,
) -> tuple[str, str]:
    """Upload a local PNG screenshot to Google Drive and return (webViewLink, error)."""
    file_path = Path(local_path)
    if not local_path or not file_path.exists():
        return "", "Screenshot file was not available for Drive upload."

    metadata: dict[str, Any] = {"name": file_path.name}
    if folder_id:
        metadata["parents"] = [folder_id]

    uploaded = (
        drive_service.files()
        .create(
            body=metadata,
            media_body=MediaFileUpload(str(file_path), mimetype="image/png", resumable=True),
            fields="id, webViewLink",
            supportsAllDrives=True,
        )
        .execute()
    )

    file_id = uploaded["id"]

    # Ensure anyone with the link can view the evidence screenshot from Google Sheets.
    try:
        drive_service.permissions().create(
            fileId=file_id,
            body={"type": "anyone", "role": "reader"},
            fields="id",
            supportsAllDrives=True,
        ).execute()
    except Exception:
        pass

    link = uploaded.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"
    return link, ""
