"""Async client for the unofficial NotebookLM batchexecute API.

The wire format, RPC identifiers and Studio payload shapes follow the
``notebooklm-mcp`` reference implementation (2026-10). Google can change any of
them without notice; this is not a supported public API.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .auth import (
    AUTH_INSTRUCTIONS,
    AuthState,
    AuthTokens,
    AuthenticationError,
    build_cookie_header,
    extract_csrf_from_page,
    extract_session_id_from_page,
)
from .constants import (
    AUDIO_FORMATS,
    AUDIO_LENGTHS,
    BASE_URL,
    BATCHEXECUTE_PATH,
    CLIENT_CONTEXT,
    DEFAULT_BL,
    DEFAULT_TIMEOUT,
    EXTENDED_TIMEOUT,
    FLASHCARD_COUNT_DEFAULT,
    FLASHCARD_DIFFICULTIES,
    INFOGRAPHIC_DETAILS,
    INFOGRAPHIC_ORIENTATIONS,
    OWNERSHIP_MINE,
    QUERY_PATH,
    REPORT_FORMATS,
    RPC_IDS,
    SLIDE_DECK_FORMATS,
    SLIDE_DECK_LENGTHS,
    SOURCE_TYPES,
    STUDIO_TYPES,
    USER_AGENT,
    VIDEO_FORMATS,
    VIDEO_STYLES,
    is_notebooklm_url,
)

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


class NotebookLMError(RuntimeError):
    """Raised for an HTTP or protocol failure from NotebookLM."""


class RpcError(NotebookLMError):
    """Raised when a batchexecute response carries a non-auth error code."""

    def __init__(self, rpc_id: str, codes: list[Any]) -> None:
        self.rpc_id = rpc_id
        self.codes = codes
        super().__init__(
            f"NotebookLM RPC {rpc_id} failed with error code(s) {json.dumps(codes)}"
        )


def parse_response(response_text: str) -> list[Any]:
    """Parse Google's framed batchexecute response into JSON chunks."""

    text = response_text
    if text.startswith(")]}'"):
        text = text[4:]

    results: list[Any] = []
    lines = text.strip().splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line:
            continue

        # Google prefixes each JSON chunk with its byte length. The length is
        # only a frame marker; the JSON itself is on the following line.
        if line.isdigit():
            if index >= len(lines):
                break
            payload = lines[index]
            index += 1
        else:
            payload = line

        try:
            results.append(json.loads(payload))
        except json.JSONDecodeError as exc:
            logger.warning(
                "Skipping unparseable batchexecute chunk (%s): %.80s",
                exc,
                payload,
            )
    return results


def extract_text_from_blocks(data: Any) -> str:
    """Flatten ``get_source`` text blocks, including tables, into plain text."""

    blocks = None
    if isinstance(data, list) and data and isinstance(data[0], list):
        blocks = data[0][0] if data[0] else None
    return _blocks_text(blocks) if isinstance(blocks, list) else ""


def _blocks_text(blocks: list[Any]) -> str:
    return "\n".join(text for text in (_block_text(block) for block in blocks) if text)


def _block_text(block: Any) -> str:
    if not isinstance(block, list):
        return ""

    runs = block[2][0] if len(block) > 2 and isinstance(block[2], list) else None
    if isinstance(runs, list):
        return "".join(
            run[2][0]
            for run in runs
            if (
                isinstance(run, list)
                and len(run) > 2
                and isinstance(run[2], list)
                and run[2]
                and isinstance(run[2][0], str)
            )
        )

    rows = block[4][2] if len(block) > 4 and isinstance(block[4], list) else None
    if isinstance(rows, list):
        return "\n".join(
            " | ".join(
                _blocks_text(cell[2]).strip()
                for cell in (row[2] if isinstance(row, list) and len(row) > 2 and isinstance(row[2], list) else [])
                if isinstance(cell, list) and len(cell) > 2 and isinstance(cell[2], list)
            )
            for row in rows
        )
    return ""


def source_type_code(row: Any) -> int | None:
    """Read a source row's type code (``row[2][4]``)."""

    meta = row[2] if isinstance(row, list) and len(row) > 2 else None
    code = meta[4] if isinstance(meta, list) and len(meta) > 4 else None
    return code if isinstance(code, int) else None


def studio_artifact_id(data: Any) -> str:
    """Extract the new Studio artifact id from a CREATE_STUDIO response."""

    row = data[0] if isinstance(data, list) and data else None
    if isinstance(row, list) and row and isinstance(row[0], str) and row[0]:
        return row[0]
    raise NotebookLMError(
        "NotebookLM returned no artifact id. The generation may still have "
        "started: check studio_status before retrying, or a duplicate will use "
        "more quota."
    )


def studio_type_name(row: Any) -> str:
    """Return the artifact type; quiz and flashcards share wire type code 4."""

    if not isinstance(row, list):
        return "unknown"
    code = row[2] if len(row) > 2 and isinstance(row[2], int) else None
    variant = None
    if len(row) > 9 and isinstance(row[9], list) and len(row[9]) > 1:
        variant_row = row[9][1]
        if isinstance(variant_row, list) and variant_row:
            variant = variant_row[0]
    if code == STUDIO_TYPES.get_code("flashcards") and variant == 2:
        return "quiz"
    return STUDIO_TYPES.get_name(code)


def _plain_stream_url(candidates: Any) -> str | None:
    if not isinstance(candidates, list):
        return None
    for entry in candidates:
        if (
            isinstance(entry, list)
            and len(entry) > 1
            and entry[1] == 1
            and isinstance(entry[0], str)
        ):
            return entry[0]
    return None


def studio_download_url(row: Any) -> str | None:
    """Return the downloadable URL for audio, video, infographic or slides."""

    if not isinstance(row, list) or len(row) < 3:
        return None

    url: Any = None
    code = row[2]
    if code == STUDIO_TYPES.get_code("audio") and len(row) > 6:
        media = row[6][5] if isinstance(row[6], list) and len(row[6]) > 5 else None
        url = _plain_stream_url(media)
    elif code == STUDIO_TYPES.get_code("video") and len(row) > 8:
        media = row[8][4] if isinstance(row[8], list) and len(row[8]) > 4 else None
        url = _plain_stream_url(media)
    elif code == STUDIO_TYPES.get_code("infographic") and len(row) > 14:
        try:
            url = row[14][2][0][1][0]
        except (IndexError, TypeError):
            url = None
    elif code == STUDIO_TYPES.get_code("slide_deck") and len(row) > 16:
        url = row[16][3] if isinstance(row[16], list) and len(row[16]) > 3 else None

    return url if isinstance(url, str) and url.startswith("https://") else None


def _parse_timestamp(value: Any) -> str | None:
    if isinstance(value, list) and value and isinstance(value[0], (int, float)):
        return (
            datetime.fromtimestamp(value[0], tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
    return None


class NotebookLMClient:
    """Small async client for NotebookLM's private batchexecute endpoints."""

    def __init__(
        self,
        tokens: AuthTokens,
        *,
        base_url: str = BASE_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        query_timeout: float = EXTENDED_TIMEOUT,
        max_retries: int = 2,
        retry_backoff: float = 0.25,
    ) -> None:
        self.auth = AuthState(tokens)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.query_timeout = query_timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self._request_id = 0
        self._conversation_history: dict[str, list[Any]] = {}
        self._http = httpx.AsyncClient(
            transport=transport,
            follow_redirects=True,
            timeout=timeout,
        )

    async def __aenter__(self) -> "NotebookLMClient":
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ─── HTTP / RPC plumbing ───────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/",
            "Cookie": build_cookie_header(self.auth.cookies),
            "X-Same-Domain": "1",
            "User-Agent": USER_AGENT,
            "sec-ch-ua": '"Not(A:Brand";v="99", "Google Chrome";v="133", "Chromium";v="133"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Linux"',
            "X-Goog-Encode-Response-If-Executable": "base64",
            "X-Google-SIDRT": "1",
        }

    @staticmethod
    def _encode(value: str) -> str:
        # encodeURIComponent leaves only A-Z a-z 0-9 - _ . ! ~ * ' ( )
        return quote(value, safe="-_.!~*'()")

    def _build_body(self, rpc_id: str, params: Any) -> str:
        f_req = json.dumps([[[rpc_id, json.dumps(params), None, "generic"]]])
        parts: list[str] = []
        if self.auth.csrf_token:
            parts.append(f"at={self._encode(self.auth.csrf_token)}")
        if self.auth.session_id:
            parts.append(f"f.sid={self._encode(self.auth.session_id)}")
        parts.append(f"f.req={self._encode(f_req)}")
        return "&".join(parts)

    def _build_url(self, rpc_id: str) -> str:
        self._request_id += 1
        params = {
            "rpcids": rpc_id,
            "bl": self.auth.bl or DEFAULT_BL,
            "hl": "en-US",
            "_reqid": str(self._request_id),
            "rt": "c",
        }
        if self.auth.session_id:
            params["f.sid"] = self.auth.session_id
        query = "&".join(
            f"{self._encode(key)}={self._encode(value)}"
            for key, value in params.items()
        )
        return f"{self.base_url}{BATCHEXECUTE_PATH}?{query}"

    def _build_query_url(self) -> str:
        self._request_id += 1
        params = {
            "bl": self.auth.bl or DEFAULT_BL,
            "hl": "en",
            "_reqid": str(self._request_id),
            "rt": "c",
        }
        if self.auth.session_id:
            params["f.sid"] = self.auth.session_id
        query = "&".join(
            f"{self._encode(key)}={self._encode(value)}"
            for key, value in params.items()
        )
        return f"{self.base_url}{QUERY_PATH}?{query}"

    async def _post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: str,
        timeout: float,
        label: str,
    ) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = await self._http.post(
                    url,
                    headers=headers,
                    content=body,
                    timeout=timeout,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    break
                await asyncio.sleep(self.retry_backoff * (2**attempt))
                continue

            if response.status_code in RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                await asyncio.sleep(self.retry_backoff * (2**attempt))
                continue

            if not response.is_success:
                raise NotebookLMError(
                    f"{label} returned HTTP {response.status_code} "
                    f"{response.reason_phrase}"
                )

            set_cookies = response.headers.get_list("set-cookie")
            if set_cookies:
                self.auth.record_set_cookies(set_cookies)
            return response

        if isinstance(last_error, httpx.TimeoutException):
            raise NotebookLMError(f"{label} timed out after {timeout:.0f}s") from last_error
        if last_error is not None:
            raise NotebookLMError(f"{label} failed: {last_error}") from last_error
        raise NotebookLMError(f"{label} failed after {self.max_retries + 1} attempts")

    async def _refresh_auth_tokens(self) -> None:
        """Scrape CSRF/session values from the landing page.

        This uses the existing cookie jar only: no browser is launched and the
        credential file is never rewritten.
        """

        try:
            response = await self._http.get(
                f"{self.base_url}/",
                headers={
                    "Cookie": build_cookie_header(self.auth.cookies),
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html",
                },
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise NotebookLMError(f"NotebookLM landing page request failed: {exc}") from exc

        if not response.is_success:
            raise NotebookLMError(
                f"NotebookLM landing page returned HTTP {response.status_code} "
                f"{response.reason_phrase}"
            )
        if not is_notebooklm_url(str(response.url)):
            raise AuthenticationError(
                "NotebookLM redirected to Google sign-in: the session is signed out. "
                + AUTH_INSTRUCTIONS
            )

        csrf = extract_csrf_from_page(response.text)
        if not csrf:
            raise AuthenticationError(
                "NotebookLM page has no CSRF token: the session is likely signed out. "
                + AUTH_INSTRUCTIONS
            )
        self.auth.record_csrf_token(csrf)

        session_id = extract_session_id_from_page(response.text)
        if session_id:
            self.auth.record_session_id(session_id)

    def _extract_rpc_result(self, parsed: list[Any], rpc_id: str) -> Any:
        for chunk in parsed:
            if not isinstance(chunk, list):
                continue
            for item in chunk:
                if not isinstance(item, list) or not item:
                    continue

                if (
                    item[0] == "af.httprm"
                    and len(item) >= 3
                    and isinstance(item[2], str)
                ):
                    self.auth.record_session_id(item[2])

                if len(item) < 3:
                    continue
                if item[0] != "wrb.fr" or item[1] != rpc_id:
                    continue

                error_codes = item[5] if len(item) > 5 and isinstance(item[5], list) else []
                if error_codes:
                    if 16 in error_codes:
                        raise AuthenticationError(
                            "NotebookLM session expired. " + AUTH_INSTRUCTIONS
                        )
                    raise RpcError(rpc_id, error_codes)

                result = item[2]
                if isinstance(result, str):
                    try:
                        return json.loads(result)
                    except json.JSONDecodeError:
                        return result
                return result
        return None

    async def _execute(
        self,
        rpc_id: str,
        params: Any,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Any:
        if not self.auth.csrf_token or not self.auth.session_id:
            await self._refresh_auth_tokens()

        for attempt in range(2):
            try:
                response = await self._post(
                    self._build_url(rpc_id),
                    headers=self._headers(),
                    body=self._build_body(rpc_id, params),
                    timeout=timeout,
                    label=f"NotebookLM RPC {rpc_id}",
                )
                return self._extract_rpc_result(parse_response(response.text), rpc_id)
            except AuthenticationError:
                if attempt == 0 and self.auth.reload_from_disk():
                    continue
                raise
        raise AssertionError("unreachable")

    # ─── Notebooks ─────────────────────────────────────────────────────

    def _parse_notebook(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, list):
            raise NotebookLMError(
                "Invalid notebook data from Google. Check the notebook ID, or "
                "whether it was deleted or is not accessible."
            )

        notebook = data
        if (
            notebook
            and isinstance(notebook[0], list)
            and len(notebook[0]) > 2
            and isinstance(notebook[0][2], str)
            and "-" in notebook[0][2]
        ):
            notebook = notebook[0]

        sources: list[dict[str, str]] = []
        raw_sources = notebook[1] if len(notebook) > 1 else None
        if isinstance(raw_sources, list):
            for source in raw_sources:
                if not isinstance(source, list) or not source or not source[0]:
                    continue
                raw_id = source[0]
                source_id = (
                    str(raw_id[0])
                    if isinstance(raw_id, list) and raw_id
                    else str(raw_id or "")
                )
                sources.append(
                    {
                        "id": source_id,
                        "title": source[1] if len(source) > 1 and source[1] else "Untitled",
                        "type": SOURCE_TYPES.get_name(source_type_code(source)),
                    }
                )

        meta = notebook[5] if len(notebook) > 5 and isinstance(notebook[5], list) else None
        return {
            "id": notebook[2] if len(notebook) > 2 and notebook[2] else "",
            "title": notebook[0] if notebook and notebook[0] else "Untitled",
            "emoji": notebook[3] if len(notebook) > 3 and notebook[3] else None,
            "sources": sources,
            "is_shared": bool(meta[1]) if meta and len(meta) > 1 else False,
            "ownership": (
                "mine"
                if meta and meta and meta[0] == OWNERSHIP_MINE
                else "shared"
            ),
            "created_at": _parse_timestamp(meta[8]) if meta and len(meta) > 8 else None,
            "modified_at": _parse_timestamp(meta[5]) if meta and len(meta) > 5 else None,
        }

    async def list_notebooks(self, max_results: int = 100) -> list[dict[str, Any]]:
        result = await self._execute(RPC_IDS["LIST_NOTEBOOKS"], [None, max_results])
        if not isinstance(result, list) or not result or not isinstance(result[0], list):
            return []
        return [
            self._parse_notebook(item)
            for item in result[0]
            if isinstance(item, list)
        ][:max_results]

    async def get_notebook(self, notebook_id: str) -> dict[str, Any]:
        result = await self._execute(RPC_IDS["GET_NOTEBOOK"], [notebook_id])
        return self._parse_notebook(result)

    async def create_notebook(self, title: str) -> dict[str, Any]:
        result = await self._execute(RPC_IDS["CREATE_NOTEBOOK"], [title])
        return self._parse_notebook(result)

    async def describe_notebook(
        self, notebook_id: str
    ) -> dict[str, Any]:
        result = await self._execute(
            RPC_IDS["GET_SUMMARY"], [notebook_id, None, [2]]
        )
        guide = result[0] if isinstance(result, list) and result and isinstance(result[0], list) else []
        summary = (
            guide[0][0]
            if guide and isinstance(guide[0], list) and guide[0] and isinstance(guide[0][0], str)
            else ""
        )
        pairs = (
            guide[1][0]
            if len(guide) > 1 and isinstance(guide[1], list) and guide[1] and isinstance(guide[1][0], list)
            else []
        )
        questions = [
            pair[0]
            for pair in pairs
            if isinstance(pair, list) and pair and isinstance(pair[0], str)
        ]
        return {"summary": summary, "suggested_questions": questions}

    # ─── Sources ───────────────────────────────────────────────────────

    @staticmethod
    def _source_summary(result: Any, fallback_title: str, source_type: str) -> dict[str, str]:
        data = result if isinstance(result, list) else []
        source = data[0][0] if data and isinstance(data[0], list) and data[0] else None
        raw_id = source[0] if isinstance(source, list) and source else ""
        source_id = (
            str(raw_id[0])
            if isinstance(raw_id, list) and raw_id
            else str(raw_id or "")
        )
        return {
            "id": source_id,
            "title": (
                source[1]
                if isinstance(source, list) and len(source) > 1 and source[1]
                else fallback_title
            ),
            "type": source_type,
        }

    async def add_url_source(self, notebook_id: str, url: str) -> dict[str, str]:
        host = ""
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            pass
        is_youtube = (
            host == "youtu.be"
            or host == "youtube.com"
            or host.endswith(".youtube.com")
        )
        source_data = (
            [None, None, None, None, None, None, None, [url], None, None, 1]
            if is_youtube
            else [None, None, [url], None, None, None, None, None, None, None, 1]
        )

        try:
            result = await self._execute(
                RPC_IDS["ADD_SOURCE"],
                [
                    [source_data],
                    notebook_id,
                    [2],
                    [1, None, None, None, None, None, None, None, None, None, [1]],
                ],
                timeout=EXTENDED_TIMEOUT,
            )
        except RpcError as exc:
            if 9 in exc.codes:
                raise NotebookLMError(
                    f"NotebookLM could not fetch {url}. It may be private, "
                    "blocked or temporarily unreachable. Check notebook_get: if "
                    "the source is listed anyway, keep it or delete it; "
                    "otherwise retry, or add the text with source_add_text."
                ) from exc
            raise

        return self._source_summary(
            result, url, "youtube" if is_youtube else "web_page"
        )

    async def add_text_source(
        self, notebook_id: str, text: str, title: str
    ) -> dict[str, str]:
        source_data = [
            None,
            [title, text],
            None,
            2,
            None,
            None,
            None,
            None,
            None,
            None,
            1,
        ]
        result = await self._execute(
            RPC_IDS["ADD_SOURCE"],
            [
                [source_data],
                notebook_id,
                [2],
                [1, None, None, None, None, None, None, None, None, None, [1]],
            ],
            timeout=EXTENDED_TIMEOUT,
        )
        return self._source_summary(result, title, "pasted_text")

    async def get_source(
        self, source_id: str, notebook_id: str
    ) -> dict[str, Any]:
        result = await self._execute(RPC_IDS["GET_SOURCE"], [[source_id]])
        data = result if isinstance(result, list) else []
        meta = data[0] if data and isinstance(data[0], list) else None
        return {
            "id": source_id,
            "title": meta[1] if meta and len(meta) > 1 and meta[1] else "Untitled",
            "type": SOURCE_TYPES.get_name(source_type_code(meta)),
            "content": extract_text_from_blocks(data[3]) if len(data) > 3 else "",
            "summary": None,
            "keywords": [],
        }

    # ─── Query ─────────────────────────────────────────────────────────

    async def query(
        self,
        notebook_id: str,
        query_text: str,
        source_ids: list[str] | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.auth.csrf_token or not self.auth.session_id:
            await self._refresh_auth_tokens()

        history = self._conversation_history.get(conversation_id, []) if conversation_id else []
        params = [
            [[[source_id]] for source_id in source_ids] if source_ids else [],
            query_text,
            history,
            CLIENT_CONTEXT,
            conversation_id or None,
            None,
            None,
            notebook_id,
            1,
        ]

        for attempt in range(2):
            try:
                return await self._query_once(params, query_text, conversation_id)
            except AuthenticationError:
                if attempt == 0 and self.auth.reload_from_disk():
                    continue
                raise
        raise AssertionError("unreachable")

    async def _query_once(
        self,
        params: list[Any],
        query_text: str,
        conversation_id: str | None,
    ) -> dict[str, Any]:
        f_req = json.dumps([None, json.dumps(params)])
        parts = []
        if self.auth.csrf_token:
            parts.append(f"at={self._encode(self.auth.csrf_token)}")
        if self.auth.session_id:
            parts.append(f"f.sid={self._encode(self.auth.session_id)}")
        parts.append(f"f.req={self._encode(f_req)}")

        headers = self._headers()
        headers["X-Goog-BatchExecute-Path"] = QUERY_PATH
        response = await self._post(
            self._build_query_url(),
            headers=headers,
            body="&".join(parts),
            timeout=self.query_timeout,
            label="NotebookLM query",
        )

        best_answer = ""
        conv_id = conversation_id
        for chunk in parse_response(response.text):
            if not isinstance(chunk, list):
                continue
            for item in chunk:
                if not isinstance(item, list) or len(item) < 3 or item[0] != "wrb.fr":
                    continue
                if (
                    len(item) > 6
                    and item[6] == "generic"
                    and isinstance(item[5], list)
                    and 16 in item[5]
                ):
                    raise AuthenticationError(
                        "NotebookLM session expired. " + AUTH_INSTRUCTIONS
                    )
                if not isinstance(item[2], str):
                    continue
                try:
                    data = json.loads(item[2])
                except json.JSONDecodeError:
                    continue
                if not isinstance(data, list) or not data or not isinstance(data[0], list):
                    continue
                inner = data[0]
                answer = inner[0] if inner else None
                if isinstance(answer, str) and len(answer) > len(best_answer):
                    best_answer = answer
                if (
                    len(inner) > 2
                    and isinstance(inner[2], list)
                    and inner[2]
                    and isinstance(inner[2][0], str)
                ):
                    conv_id = inner[2][0]

        if conv_id and best_answer:
            previous = self._conversation_history.get(conv_id, [])
            self._conversation_history[conv_id] = (
                [[best_answer, None, 2], [query_text, None, 1]] + previous
            )[:10]

        return {
            "answer": best_answer,
            "conversation_id": conv_id,
            "sources_used": [],
        }

    # ─── Studio ────────────────────────────────────────────────────────

    @staticmethod
    def _sources_nested(source_ids: list[str]) -> list[Any]:
        # Reference: sourceIds.map((sid) => [[sid]])
        return [[[source_id]] for source_id in source_ids]

    @staticmethod
    def _sources_simple(source_ids: list[str]) -> list[Any]:
        # Reference: sourceIds.map((sid) => [sid])
        return [[source_id] for source_id in source_ids]

    async def _create_studio(self, notebook_id: str, content: list[Any]) -> str:
        result = await self._execute(
            RPC_IDS["CREATE_STUDIO"], [[2], notebook_id, content]
        )
        return studio_artifact_id(result)

    async def create_audio_overview(
        self,
        notebook_id: str,
        source_ids: list[str],
        *,
        format: str = "deep_dive",
        length: str = "default",
        language: str | None = None,
        focus_prompt: str | None = None,
    ) -> str:
        audio_options = [
            None,
            [
                focus_prompt or None,
                AUDIO_LENGTHS.get_code(length),
                None,
                self._sources_simple(source_ids),
                language or None,
                None,
                AUDIO_FORMATS.get_code(format),
            ],
        ]
        content = [
            None,
            None,
            STUDIO_TYPES.get_code("audio"),
            self._sources_nested(source_ids),
            None,
            None,
            audio_options,
        ]
        return await self._create_studio(notebook_id, content)

    async def create_video_overview(
        self,
        notebook_id: str,
        source_ids: list[str],
        *,
        format: str = "explainer",
        visual_style: str = "auto_select",
        language: str | None = None,
        focus_prompt: str | None = None,
    ) -> str:
        video_options = [
            None,
            None,
            [
                self._sources_simple(source_ids),
                language or None,
                focus_prompt or None,
                None,
                VIDEO_FORMATS.get_code(format),
                VIDEO_STYLES.get_code(visual_style),
            ],
        ]
        content = [
            None,
            None,
            STUDIO_TYPES.get_code("video"),
            self._sources_nested(source_ids),
            None,
            None,
            None,
            None,
            video_options,
        ]
        return await self._create_studio(notebook_id, content)

    async def create_infographic(
        self,
        notebook_id: str,
        source_ids: list[str],
        *,
        orientation: str = "landscape",
        detail_level: str = "standard",
        language: str | None = None,
        focus_prompt: str | None = None,
    ) -> str:
        options = [
            [
                focus_prompt or None,
                language or None,
                None,
                INFOGRAPHIC_ORIENTATIONS.get_code(orientation),
                INFOGRAPHIC_DETAILS.get_code(detail_level),
            ]
        ]
        content: list[Any] = [
            None,
            None,
            STUDIO_TYPES.get_code("infographic"),
            self._sources_nested(source_ids),
        ]
        content.extend([None] * 10)
        content.append(options)
        return await self._create_studio(notebook_id, content)

    async def create_slide_deck(
        self,
        notebook_id: str,
        source_ids: list[str],
        *,
        format: str = "detailed_deck",
        length: str = "default",
        language: str | None = None,
        focus_prompt: str | None = None,
    ) -> str:
        options = [
            [
                focus_prompt or None,
                language or None,
                SLIDE_DECK_FORMATS.get_code(format),
                SLIDE_DECK_LENGTHS.get_code(length),
            ]
        ]
        content: list[Any] = [
            None,
            None,
            STUDIO_TYPES.get_code("slide_deck"),
            self._sources_nested(source_ids),
        ]
        content.extend([None] * 12)
        content.append(options)
        return await self._create_studio(notebook_id, content)

    async def create_report(
        self,
        notebook_id: str,
        source_ids: list[str],
        *,
        report_format: str = "Briefing Doc",
        custom_prompt: str | None = None,
        language: str | None = None,
        interactive: bool = False,
    ) -> str:
        fmt = REPORT_FORMATS.get(report_format)
        if fmt is None:
            options = ", ".join(REPORT_FORMATS)
            raise ValueError(
                f'Invalid report_format "{report_format}". Options: {options}'
            )
        prompt = custom_prompt or "" if report_format == "Create Your Own" else fmt["prompt"]

        report_options = [
            None,
            [
                fmt["title"],
                fmt["description"],
                None,
                self._sources_simple(source_ids),
                language or None,
                prompt,
                None,
                bool(interactive),
            ],
        ]
        content = [
            None,
            None,
            STUDIO_TYPES.get_code("report"),
            self._sources_nested(source_ids),
            None,
            None,
            None,
            report_options,
        ]
        return await self._create_studio(notebook_id, content)

    async def create_flashcards(
        self,
        notebook_id: str,
        source_ids: list[str],
        difficulty: str = "medium",
    ) -> str:
        options = [
            None,
            [
                1,
                None,
                None,
                None,
                None,
                None,
                [FLASHCARD_DIFFICULTIES.get_code(difficulty), FLASHCARD_COUNT_DEFAULT],
            ],
        ]
        content = [
            None,
            None,
            STUDIO_TYPES.get_code("flashcards"),
            self._sources_nested(source_ids),
            None,
            None,
            None,
            None,
            None,
            options,
        ]
        return await self._create_studio(notebook_id, content)

    async def create_quiz(
        self,
        notebook_id: str,
        source_ids: list[str],
        question_count: int = 5,
        difficulty: str = "medium",
    ) -> str:
        options = [
            None,
            [
                2,
                None,
                None,
                None,
                None,
                None,
                None,
                [question_count, FLASHCARD_DIFFICULTIES.get_code(difficulty)],
            ],
        ]
        content = [
            None,
            None,
            STUDIO_TYPES.get_code("flashcards"),
            self._sources_nested(source_ids),
            None,
            None,
            None,
            None,
            None,
            options,
        ]
        return await self._create_studio(notebook_id, content)

    async def poll_studio(self, notebook_id: str) -> list[dict[str, Any]]:
        result = await self._execute(
            RPC_IDS["POLL_STUDIO"], [[2], notebook_id]
        )
        if not isinstance(result, list):
            return []
        items = result[0] if result and isinstance(result[0], list) else result

        status_map = {1: "pending", 2: "generating", 3: "completed", 4: "failed"}
        artifacts: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, list):
                continue
            status_code = item[4] if len(item) > 4 and isinstance(item[4], int) else None
            artifacts.append(
                {
                    "id": item[0] if item and isinstance(item[0], str) else "",
                    "type": studio_type_name(item),
                    "status": status_map.get(status_code, "pending"),
                    "download_url": studio_download_url(item),
                }
            )
        return artifacts
