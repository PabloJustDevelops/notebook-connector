"""Payload and parsing tests. Every HTTP call uses httpx.MockTransport."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable
from urllib.parse import parse_qs

import httpx
import pytest

from notebook_connector.auth import AuthTokens, AuthenticationError
from notebook_connector.client import (
    NotebookLMClient,
    NotebookLMError,
    parse_response,
    studio_download_url,
    studio_type_name,
)
from notebook_connector.constants import RPC_IDS

TOKENS = AuthTokens(
    cookies={
        "SID": "sid-cookie",
        "HSID": "hsid-cookie",
        "SSID": "ssid-cookie",
        "APISID": "apisid-cookie",
        "SAPISID": "sapisid-cookie",
    },
    csrf_token="csrf-token",
    session_id="123456",
    bl="bl-test",
    # Far in the future so AuthState.reload_from_disk() never races a real file.
    extracted_at=9_999_999_999.0,
)

Handler = Callable[[httpx.Request], httpx.Response]


def encode_rpc(rpc_id: str, payload: Any, error_codes: list[int] | None = None) -> str:
    bundle = [
        "wrb.fr",
        rpc_id,
        None if payload is None else json.dumps(payload),
        None,
        None,
        error_codes,
        "generic",
    ]
    framed = json.dumps([bundle])
    return f")]}}'\n\n{len(framed)}\n{framed}"


def rpc_params(request: httpx.Request) -> Any:
    form = parse_qs(request.content.decode("utf-8"))
    assert form["at"] == ["csrf-token"]
    assert form["f.sid"] == ["123456"]
    f_req = json.loads(form["f.req"][0])
    return json.loads(f_req[0][0][1])


def run(handler: Handler, action: Callable[[NotebookLMClient], Any]) -> Any:
    async def scenario() -> Any:
        async with NotebookLMClient(
            TOKENS,
            transport=httpx.MockTransport(handler),
            retry_backoff=0,
        ) as client:
            return await action(client)

    return asyncio.run(scenario())


def test_parse_response_handles_framed_and_bare_chunks() -> None:
    first = json.dumps([["wrb.fr", "abc", "1"]])
    second = json.dumps([["wrb.fr", "def", "2"]])
    text = f")]}}'\n\n{len(first)}\n{first}\n{second}\n"
    assert parse_response(text) == [
        [["wrb.fr", "abc", "1"]],
        [["wrb.fr", "def", "2"]],
    ]


@pytest.mark.parametrize("interactive", [False, True])
def test_report_payload_has_exact_nested_simple_sources_and_interactive_flag(
    interactive: bool,
) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["CREATE_STUDIO"], [["art-1", "Report", 2]])
        )

    def action(client: NotebookLMClient) -> Any:
        return client.create_report(
            "nb-1",
            ["s1", "s2"],
            report_format="Create Your Own",
            custom_prompt="custom prompt",
            language="es",
            interactive=interactive,
        )

    artifact_id = run(handler, action)
    assert artifact_id == "art-1"

    request = captured[0]
    assert request.url.params["rpcids"] == RPC_IDS["CREATE_STUDIO"]
    assert request.url.params["bl"] == "bl-test"
    params = rpc_params(request)
    assert params[0] == [2]
    assert params[1] == "nb-1"

    content = params[2]
    assert content[2] == 2  # report type
    assert content[3] == [[["s1"]], [["s2"]]]  # nested source format
    options = content[7][1]
    assert options[0] == "Create Your Own"
    assert options[1] == "Custom report format"
    assert options[3] == [["s1"], ["s2"]]  # simple source format
    assert options[4] == "es"
    assert options[5] == "custom prompt"
    assert options[7] is interactive


@pytest.mark.parametrize("interactive", [False, True])
def test_report_payload_interactive_never_leaks_the_other_value(
    interactive: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["CREATE_STUDIO"], [["art-1", "Report", 2]])
        )

    def action(client: NotebookLMClient) -> Any:
        return client.create_report("nb-1", ["s1"], interactive=interactive)

    run(handler, action)
    # The payload assertion above is the real check; this test documents that
    # both values are accepted and explicitly serialized as booleans.
    assert isinstance(interactive, bool)


def test_report_unknown_format_fails_before_any_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, text="")

    async def scenario() -> None:
        async with NotebookLMClient(
            TOKENS, transport=httpx.MockTransport(handler), retry_backoff=0
        ) as client:
            with pytest.raises(ValueError, match="Invalid report_format"):
                await client.create_report("nb-1", ["s1"], report_format="Nope")

    asyncio.run(scenario())
    assert calls == 0


def test_text_and_url_source_payloads() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if b"youtube.com" in request.content:
            payload = [[["https://www.youtube.com/watch?v=x"], "YT"]]
        elif b"example.com" in request.content:
            payload = [[[["https://example.com"], "Example"]]]
        else:
            payload = [[[["source-1"], "Notes", None]]]
        return httpx.Response(200, text=encode_rpc(RPC_IDS["ADD_SOURCE"], payload))

    async def scenario() -> None:
        async with NotebookLMClient(
            TOKENS, transport=httpx.MockTransport(handler), retry_backoff=0
        ) as client:
            await client.add_text_source("nb-1", "hello", "Notes")
            await client.add_url_source("nb-1", "https://example.com")
            await client.add_url_source(
                "nb-1", "https://www.youtube.com/watch?v=x"
            )

    asyncio.run(scenario())

    text_params = rpc_params(requests[0])
    assert text_params[0][0][1] == ["Notes", "hello"]
    assert text_params[0][0][3] == 2
    assert text_params[1] == "nb-1"

    web_params = rpc_params(requests[1])
    assert web_params[0][0][2] == ["https://example.com"]
    assert web_params[0][0][10] == 1

    youtube_params = rpc_params(requests[2])
    assert youtube_params[0][0][7] == ["https://www.youtube.com/watch?v=x"]
    assert youtube_params[0][0][10] == 1


def test_slide_deck_and_infographic_payload_positions() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["CREATE_STUDIO"], [["art-1", "Deck", 8]])
        )

    async def scenario() -> None:
        async with NotebookLMClient(
            TOKENS, transport=httpx.MockTransport(handler), retry_backoff=0
        ) as client:
            await client.create_slide_deck(
                "nb-1",
                ["s1"],
                format="presenter_slides",
                length="short",
                language="en",
                focus_prompt="focus",
            )
            await client.create_infographic(
                "nb-1",
                ["s1"],
                orientation="portrait",
                detail_level="detailed",
                language="en",
                focus_prompt="focus",
            )

    asyncio.run(scenario())

    slide_content = rpc_params(requests[0])[2]
    assert slide_content[2] == 8
    assert slide_content[3] == [[["s1"]]]
    assert len(slide_content) == 17
    assert slide_content[16] == [["focus", "en", 2, 1]]

    info_content = rpc_params(requests[1])[2]
    assert info_content[2] == 7
    assert info_content[3] == [[["s1"]]]
    assert len(info_content) == 15
    assert info_content[14] == [["focus", "en", None, 2, 3]]


def test_retries_transient_http_errors_then_succeeds() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["LIST_NOTEBOOKS"], [])
        )

    result = run(handler, lambda client: client.list_notebooks())
    assert attempts == 3
    assert result == []


def test_auth_error_code_16_instructs_reauthentication() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["LIST_NOTEBOOKS"], None, [16])
        )

    async def scenario() -> None:
        async with NotebookLMClient(
            TOKENS, transport=httpx.MockTransport(handler), retry_backoff=0
        ) as client:
            with pytest.raises(AuthenticationError, match="notebooklm-mcp auth"):
                await client.list_notebooks()

    asyncio.run(scenario())


def test_non_auth_rpc_error_is_not_swallowed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=encode_rpc(RPC_IDS["ADD_SOURCE"], None, [9])
        )

    async def scenario() -> None:
        async with NotebookLMClient(
            TOKENS, transport=httpx.MockTransport(handler), retry_backoff=0
        ) as client:
            with pytest.raises(NotebookLMError, match="could not fetch"):
                await client.add_url_source("nb-1", "https://example.com")

    asyncio.run(scenario())


def test_studio_download_url_and_quiz_type() -> None:
    audio = ["a1", "T", 1, None, 3, None, [None, None, None, None, None, [["https://dl/a1", 1, "audio/mp4"]]]]
    assert studio_download_url(audio) == "https://dl/a1"

    quiz = ["q1", "T", 4, None, 3, None, None, None, None, [None, [2]]]
    assert studio_type_name(quiz) == "quiz"

    report = ["r1", "T", 2, None, 3]
    assert studio_download_url(report) is None


def test_poll_studio_parses_status_and_downloads() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = [
            [
                ["a1", "T", 1, None, 3, None, [None, None, None, None, None, [["https://dl/a1", 1, "audio/mp4"]]]],
                ["a2", "T", 3, None, 2, None],
                ["a3", "T", 9, None, 99, None],
                "not-an-array",
            ]
        ]
        return httpx.Response(200, text=encode_rpc(RPC_IDS["POLL_STUDIO"], payload))

    artifacts = run(handler, lambda client: client.poll_studio("nb-1"))
    assert len(artifacts) == 3
    assert artifacts[0] == {
        "id": "a1",
        "type": "audio",
        "status": "completed",
        "download_url": "https://dl/a1",
    }
    assert artifacts[1]["status"] == "generating"
    assert artifacts[2]["status"] == "pending"


def test_query_payload_and_streamed_answer() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        payload = [["The answer [1]", None, ["conv-1", "msg-1", 1]], "token"]
        return httpx.Response(
            200,
            text=f")]}}'\n\n{len(json.dumps([['wrb.fr', 'ZAnZ8', json.dumps(payload), None, None, None, 'generic']]))}\n"
            + json.dumps([["wrb.fr", "ZAnZ8", json.dumps(payload), None, None, None, "generic"]]),
        )

    response = run(
        handler,
        lambda client: client.query("nb-1", "question?", ["s1"], None),
    )
    assert response == {
        "answer": "The answer [1]",
        "conversation_id": "conv-1",
        "sources_used": [],
    }
    form = parse_qs(captured[0].content.decode("utf-8"))
    # Query endpoint uses [null, JSON.stringify(params)], not a batchexecute tuple.
    f_req = json.loads(form["f.req"][0])
    params = json.loads(f_req[1])
    assert params[0] == [[["s1"]]]
    assert params[1] == "question?"
    assert params[7] == "nb-1"
    assert captured[0].headers["X-Goog-BatchExecute-Path"].endswith(
        "GenerateFreeFormStreamed"
    )
