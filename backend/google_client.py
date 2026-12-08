"""
backend/google_client.py
Standard Google Workspace OAuth2 client powered by `google-auth`.

Uses `google.oauth2.service_account.Credentials` and thread-local
`google.auth.transport.requests.AuthorizedSession` instances so concurrent
Google Drive downloads and Sheets fetches remain thread-safe and clean.
"""

from __future__ import annotations

import logging
import threading
from typing import Optional

from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2 import service_account
from requests.adapters import HTTPAdapter

from backend.constants import GOOGLE_SCOPES, get_service_account_path, has_service_account

logger = logging.getLogger(__name__)

_AUTH_LOCK = threading.Lock()
_CREDENTIALS: Optional[service_account.Credentials] = None
_THREAD_LOCAL = threading.local()


def _load_credentials(force_reload: bool = False) -> service_account.Credentials:
    """Load and cache Google Service Account credentials from JSON."""
    global _CREDENTIALS

    with _AUTH_LOCK:
        if force_reload or _CREDENTIALS is None:
            cred_path = get_service_account_path()
            if not has_service_account():
                raise FileNotFoundError(
                    f"Google Service Account file not found at '{cred_path}'. "
                    "Copy config/service_account.json.example to config/service_account.json "
                    "to enable Google Sheets and Drive integration, or use Offline Sample Data."
                )
            _CREDENTIALS = service_account.Credentials.from_service_account_file(
                cred_path,
                scopes=GOOGLE_SCOPES,
            )
            logger.info("Loaded Google Service Account credentials from %s", cred_path)

        if not _CREDENTIALS.valid or _CREDENTIALS.expired:
            _CREDENTIALS.refresh(Request())

        return _CREDENTIALS


def get_authorized_session(force_refresh: bool = False) -> AuthorizedSession:
    """
    Return a thread-local `AuthorizedSession` backed by cached Service Account
    credentials and an HTTP Keep-Alive connection pool.
    """
    creds = _load_credentials(force_reload=force_refresh)

    session: Optional[AuthorizedSession] = getattr(_THREAD_LOCAL, "session", None)
    session_creds = getattr(_THREAD_LOCAL, "creds", None)

    if session is None or session_creds is not creds or force_refresh:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        session = AuthorizedSession(creds)
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        _THREAD_LOCAL.session = session
        _THREAD_LOCAL.creds = creds

    return session


def reset_google_client() -> None:
    """Clear cached credentials and the current thread's HTTP session."""
    global _CREDENTIALS
    with _AUTH_LOCK:
        _CREDENTIALS = None
    session: Optional[AuthorizedSession] = getattr(_THREAD_LOCAL, "session", None)
    if session is not None:
        try:
            session.close()
        except Exception:
            pass
    _THREAD_LOCAL.session = None
    _THREAD_LOCAL.creds = None
