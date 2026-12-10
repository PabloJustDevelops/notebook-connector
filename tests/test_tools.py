"""Confirmation-gate and tool-catalog tests (no network, no credentials)."""

from __future__ import annotations

import asyncio
import inspect

import pytest

from notebook_connector import server, tools

STUDIO_GATES = [
    (tools.report_create, {"report_format": "Briefing Doc", "interactive": True}),
    (tools.flashcards_create, {"difficulty": "hard"}),
    (tools.quiz_create, {"question_count": 7}),
    (tools.slide_deck_create, {"format": "presenter_slides"}),
    (tools.infographic_create, {"orientation": "portrait"}),
    (tools.audio_overview_create, {"format": "brief"}),
]


@pytest.mark.parametrize("tool, kwargs", STUDIO_GATES)
def test_studio_tools_require_explicit_confirmation(
    tool, kwargs, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_if_used() -> None:
        raise AssertionError("a gated tool must not create a client or use the network")

    monkeypatch.setattr(tools, "_new_client", fail_if_used)

    result = asyncio.run(tool(notebook_id="nb-1", **kwargs))
    assert result["status"] == "pending_confirmation"
    assert "artifact_id" not in result
    assert "confirm=true" in result["message"]


def test_report_gate_is_false_by_default() -> None:
    signature = inspect.signature(tools.report_create)
    assert signature.parameters["confirm"].default is False
    assert signature.parameters["interactive"].default is False


def test_report_gate_accepts_interactive_true_but_still_waits_for_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tools,
        "_new_client",
        lambda: (_ for _ in ()).throw(AssertionError("no client expected")),
    )
    result = asyncio.run(
        tools.report_create(
            notebook_id="nb-1",
            report_format="Study Guide",
            interactive=True,
        )
    )
    assert result["status"] == "pending_confirmation"


def _tool_names() -> set[str]:
    async def names() -> set[str]:
        # FastMCP 2 exposes get_tools(); FastMCP 3/4 use list_tools().
        if hasattr(server.mcp, "get_tools"):
            found = await server.mcp.get_tools()
            return set(found) if isinstance(found, dict) else {tool.name for tool in found}
        found = await server.mcp.list_tools()
        return {tool.name for tool in found}

    return asyncio.run(names())


def test_mcp_lists_all_required_tools() -> None:
    required = {
        "notebook_list",
        "notebook_get",
        "source_add_text",
        "source_add_url",
        "source_get_content",
        "notebook_query",
        "notebook_summarize",
        "studio_status",
        "report_create",
        "flashcards_create",
        "quiz_create",
        "slide_deck_create",
        "infographic_create",
    }
    names = _tool_names()
    assert required <= names
    # Extra requested/clear additions.
    assert {"notebook_create", "audio_overview_create"} <= names


def test_report_tool_documents_interactive_and_confirmation() -> None:
    description = tools.report_create.__doc__ or ""
    assert "interactive" in description.lower()
    assert "confirm=false" in description.lower()
    assert "quota" in description.lower()
