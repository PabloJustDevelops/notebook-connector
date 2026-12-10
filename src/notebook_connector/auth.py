"""Authentication loading and in-memory state for the NotebookLM client.

Tokens are read from ``~/.notebooklm-mcp/auth.json``, the file written by the
reference ``notebooklm-mcp auth`` command. This module never prints cookie
values and never launches a browser.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .constants import BASE_URL, REQUIRED_COOKIES


AUTH_INSTRUCTIONS = (
    "Run `notebooklm-mcp auth` once in a terminal to authenticate "
    "(or `npx @m4ykeldev/notebooklm-mcp auth`), then retry."
)

DEFAULT_AUTH_FILE = Path.home() / ".notebooklm-mcp" / "auth.json"


class AuthenticationError(RuntimeError):
    """Raised when NotebookLM credentials are missing, invalid or expired."""


@dataclass
class AuthTokens:
    """Cookie bundle plus the CSRF/session/backend-release values Google uses."""

    cookies: dict[str, str] = field(default_factory=dict)
    csrf_token: str = ""
    session_id: str = ""
    bl: str = ""
    extracted_at: float = 0.0


def validate_cookies(cookies: dict[str, str]) -> bool:
    return all(name in cookies for name in REQUIRED_COOKIES)


def build_cookie_header(cookies: dict[str, str]) -> str:
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


def parse_cookie_string(raw: str) -> dict[str, str]:
    """Parse a Cookie header or a Netscape-style cookie dump."""

    cookies: dict[str, str] = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        for part in line.split(";"):
            name, sep, value = part.partition("=")
            if sep and name.strip():
                cookies[name.strip()] = value.strip()
    return cookies


def extract_csrf_from_page(html: str) -> str | None:
    for pattern in (
        r'"SNlM0e":"([^"]+)"',
        r"at=([^&\"']+)",
        r'"FdrFJe":"([^"]+)"',
    ):
        match = re.search(pattern, html)
        if match:
            return match.group(1)
    return None


def extract_session_id_from_page(html: str) -> str | None:
    for pattern in (r'"FdrFJe":"([^"]+)"', r"f\.sid=(\d+)"):
        match = re.search(pattern, html)
        if match:
            return match.group(1)
    return None


def _tokens_from_mapping(data: dict[str, Any]) -> AuthTokens | None:
    cookies = data.get("cookies")
    if not isinstance(cookies, dict) or not validate_cookies(cookies):
        return None
    cookies = {str(name): str(value) for name, value in cookies.items()}
    return AuthTokens(
        cookies=cookies,
        csrf_token=str(data.get("csrf_token") or ""),
        session_id=str(data.get("session_id") or ""),
        bl=str(data.get("bl") or ""),
        extracted_at=float(data.get("extracted_at") or 0.0),
    )


def load_tokens_from_env() -> AuthTokens | None:
    cookie_string = os.environ.get("NOTEBOOKLM_COOKIES")
    if not cookie_string:
        return None
    cookies = parse_cookie_string(cookie_string)
    if not validate_cookies(cookies):
        return None
    return AuthTokens(
        cookies=cookies,
        csrf_token=os.environ.get("NOTEBOOKLM_CSRF_TOKEN", ""),
        session_id=os.environ.get("NOTEBOOKLM_SESSION_ID", ""),
        bl=os.environ.get("NOTEBOOKLM_BL", ""),
        extracted_at=0.0,
    )


def load_tokens_from_cache(path: Path | str | None = None) -> AuthTokens | None:
    auth_file = Path(path).expanduser() if path is not None else DEFAULT_AUTH_FILE
    try:
        raw = auth_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return _tokens_from_mapping(data)


def load_tokens(path: Path | str | None = None) -> AuthTokens:
    """Load tokens from the environment or the shared auth.json cache.

    Raises :class:`AuthenticationError` with the one-time re-auth instruction
    when nothing usable is available. No network or browser action is taken.
    """

    tokens = load_tokens_from_env() or load_tokens_from_cache(path)
    if tokens is None:
        auth_file = Path(path).expanduser() if path is not None else DEFAULT_AUTH_FILE
        raise AuthenticationError(
            f"No usable NotebookLM credentials found in {auth_file}. {AUTH_INSTRUCTIONS}"
        )
    return tokens


class AuthState:
    """Mutable in-memory auth state.

    The reference implementation writes refreshed CSRF/session values back to
    auth.json. This connector keeps them in memory only, so running tests or
    tools never rewrites the user's credential file.
    """

    def __init__(self, tokens: AuthTokens, auth_file: Path | str | None = None) -> None:
        self._tokens = tokens
        self._csrf_token = tokens.csrf_token
        self._session_id = tokens.session_id
        self.auth_file = Path(auth_file).expanduser() if auth_file is not None else DEFAULT_AUTH_FILE

    @property
    def tokens(self) -> AuthTokens:
        return self._tokens

    @property
    def csrf_token(self) -> str:
        return self._csrf_token

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def cookies(self) -> dict[str, str]:
        return self._tokens.cookies

    @property
    def bl(self) -> str:
        return self._tokens.bl

    def record_session_id(self, session_id: str) -> None:
        self._session_id = session_id
        self._tokens.session_id = session_id

    def record_csrf_token(self, csrf_token: str) -> None:
        self._csrf_token = csrf_token
        self._tokens.csrf_token = csrf_token

    def record_set_cookies(self, set_cookie_lines: list[str]) -> None:
        for line in set_cookie_lines:
            first = line.split(";", 1)[0]
            name, sep, value = first.partition("=")
            if sep and name.strip():
                self._tokens.cookies[name.strip()] = value.strip()

    def reload_from_disk(self) -> bool:
        """Reload auth.json when it is newer than the in-memory bundle."""

        fresh = load_tokens_from_cache(self.auth_file)
        if fresh is None:
            return False
        current = self._tokens
        newer = fresh.extracted_at > current.extracted_at
        fills_gap = (
            (not self._csrf_token and bool(fresh.csrf_token))
            or (not self._session_id and bool(fresh.session_id))
            or (not self._tokens.bl and bool(fresh.bl))
        )
        if not newer and not fills_gap:
            return False
        self._tokens = fresh
        self._csrf_token = fresh.csrf_token
        self._session_id = fresh.session_id
        return True

    def landing_url(self) -> str:
        return BASE_URL
