"""OAuth2 (installed-app) authentication for Sheets, Docs and Drive.

Files created by these clients are owned by the authenticated user (a normal
Gmail account). A Service Account is intentionally NOT used: it has no Drive
storage quota and cannot create Docs without a Workspace Shared Drive.
"""
from __future__ import annotations

import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

import config


def _save(creds) -> None:
    with open(config.TOKEN_FILE, "w", encoding="utf-8") as fh:
        fh.write(creds.to_json())


def _load_credentials():
    creds = None
    if os.path.exists(config.TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(config.TOKEN_FILE, config.SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save(creds)
            return creds
        except Exception:
            pass  # refresh failed -> fall back to interactive consent

    if not os.path.exists(config.CREDENTIALS_FILE):
        raise FileNotFoundError(
            f"OAuth client file '{config.CREDENTIALS_FILE}' not found. Download it "
            "from Google Cloud Console (APIs & Services -> Credentials -> OAuth "
            "client ID, application type 'Desktop app')."
        )
    flow = InstalledAppFlow.from_client_secrets_file(config.CREDENTIALS_FILE, config.SCOPES)
    creds = flow.run_local_server(port=0)
    _save(creds)
    return creds


def get_services():
    """Return (sheets, docs, drive) authenticated API clients."""
    creds = _load_credentials()
    sheets = build("sheets", "v4", credentials=creds, cache_discovery=False)
    docs = build("docs", "v1", credentials=creds, cache_discovery=False)
    drive = build("drive", "v3", credentials=creds, cache_discovery=False)
    return sheets, docs, drive
