"""FastMCP tool implementations.

Every Studio creation tool is gated by ``confirm``. With ``confirm=False`` (or
the argument omitted) the tool returns ``pending_confirmation`` before making
any network request, so it cannot spend the user's NotebookLM quota.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from .auth import load_tokens
from .client import NotebookLMClient
from .constants import (
    AUDIO_FORMATS,
    AUDIO_LENGTHS,
    FLASHCARD_DIFFICULTIES,
    INFOGRAPHIC_DETAILS,
    INFOGRAPHIC_ORIENTATIONS,
    REPORT_FORMATS,
    SLIDE_DECK_FORMATS,
    SLIDE_DECK_LENGTHS,
)


def pending_confirmation(message: str) -> dict[str, str]:
    return {"status": "pending_confirmation", "message": message}


def _new_client() -> NotebookLMClient:
    return NotebookLMClient(load_tokens())


async def _resolve_source_ids(
    client: NotebookLMClient,
    notebook_id: str,
    source_ids: list[str] | None,
) -> list[str]:
    if source_ids:
        return source_ids
    notebook = await client.get_notebook(notebook_id)
    return [source["id"] for source in notebook["sources"]]


def _resolve_allowed_read_path(file_path: str) -> Path:
    """Allow local reads only under the working directory or the temp dir."""

    def real(path: Path) -> Path:
        try:
            return path.resolve(strict=True)
        except OSError:
            return path.resolve()

    candidate = real(Path(file_path).expanduser())
    allowed_roots = [real(Path.cwd()), real(Path(tempfile.gettempdir()))]
    if not any(
        candidate == root or root in candidate.parents for root in allowed_roots
    ):
        roots = ", ".join(str(root) for root in allowed_roots)
        raise ValueError(
            f'file_path "{file_path}" resolves to {candidate}, outside the allowed '
            f"roots ({roots}). Move it into the working directory or pass the "
            'content inline via "content".'
        )
    return candidate


async def notebook_list(max_results: int = 100) -> dict[str, Any]:
    """List the user's NotebookLM notebooks, owned and shared.

    Returns each notebook's id, title, emoji, sources, ownership and timestamps.
    Use it to find a notebook_id by title before calling notebook_get.
    """

    async with _new_client() as client:
        notebooks = await client.list_notebooks(max_results)
    return {"status": "success", "notebooks": notebooks, "count": len(notebooks)}


async def notebook_create(title: str) -> dict[str, Any]:
    """Create an empty NotebookLM notebook and return it.

    Each call creates another notebook, so check notebook_list for an existing
    one with the same title first. Keep the returned id for later calls.
    """

    async with _new_client() as client:
        notebook = await client.create_notebook(title)
    return {"status": "success", "notebook": notebook}


async def notebook_get(notebook_id: str) -> dict[str, Any]:
    """Get one notebook's title, emoji, ownership, timestamps and sources.

    Each source includes its id, title and type (web_page, youtube,
    pasted_text, pdf, google_docs, ...). Use those ids with notebook_query and
    the Studio tools.
    """

    async with _new_client() as client:
        notebook = await client.get_notebook(notebook_id)
    return {"status": "success", "notebook": notebook}


async def notebook_summarize(notebook_id: str) -> dict[str, Any]:
    """Ask NotebookLM for an overview of the whole notebook.

    Returns a short summary of what its sources cover and the questions
    NotebookLM suggests asking about them. Use notebook_query for specific
    questions.
    """

    async with _new_client() as client:
        summary = await client.describe_notebook(notebook_id)
    return {"status": "success", **summary}


async def source_add_text(
    notebook_id: str,
    title: str,
    content: str | None = None,
    file_path: str | None = None,
) -> dict[str, Any]:
    """Add pasted text as a source, from content or a local file.

    ``content`` wins when both are set. ``file_path`` is only read from the
    server's working directory or the OS temp directory. Returns the new
    source's id, title and type (pasted_text).
    """

    document = content
    if not document and file_path:
        document = _resolve_allowed_read_path(file_path).read_text(encoding="utf-8")
    if not document:
        raise ValueError("Must provide either content or file_path")

    async with _new_client() as client:
        source = await client.add_text_source(notebook_id, document, title)
    return {"status": "success", "source": source, "message": "Text source added"}


async def source_add_url(notebook_id: str, url: str) -> dict[str, Any]:
    """Add a public web page or YouTube URL as a source.

    NotebookLM fetches the page itself, so it must be publicly reachable.
    Returns the new source (id, title, type web_page or youtube). If it cannot
    be fetched, check notebook_get before retrying.
    """

    async with _new_client() as client:
        source = await client.add_url_source(notebook_id, url)
    return {"status": "success", "source": source, "message": "URL source added"}


async def source_get_content(notebook_id: str, source_id: str) -> dict[str, Any]:
    """Get the full text NotebookLM extracted from one source.

    Tables are flattened to ``cell | cell`` rows. The result can be very long;
    prefer notebook_query for questions and use this for verbatim text.
    """

    async with _new_client() as client:
        source = await client.get_source(source_id, notebook_id)
    return {"status": "success", "text": source["content"] or None}


async def notebook_query(
    notebook_id: str,
    query: str,
    source_ids: list[str] | None = None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Ask NotebookLM a question answered only from the notebook's sources.

    Returns the answer (citation numbers such as [1] preserved) and a
    conversation_id. Pass conversation_id back for a follow-up. Omit
    source_ids to use every source in the notebook.
    """

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        response = await client.query(notebook_id, query, ids, conversation_id)
    return {
        "status": "success",
        "answer": response["answer"],
        "conversation_id": response["conversation_id"],
    }


async def studio_status(notebook_id: str) -> dict[str, Any]:
    """List the notebook's Studio artifacts with type, status and download URL.

    Types include audio, video, report, flashcards, quiz, infographic and
    slide_deck. Status is pending, generating, completed or failed. After a
    ``*_create`` call, poll every 30-60 seconds and match the artifact_id.
    """

    async with _new_client() as client:
        artifacts = await client.poll_studio(notebook_id)
    return {"status": "success", "artifacts": artifacts}


async def report_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    report_format: str = "Briefing Doc",
    custom_prompt: str | None = None,
    language: str | None = None,
    interactive: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """Create a written report from the notebook's sources.

    ``report_format`` is one of Briefing Doc, Study Guide, Blog Post or
    "Create Your Own"; for the last one put the brief in ``custom_prompt``.
    ``interactive=False`` (the default) creates a plain-text document;
    ``interactive=True`` creates the Studio-embedded interactive report.

    This spends the user's NotebookLM quota and takes minutes. With
    ``confirm=False`` it does nothing and returns pending_confirmation. With
    ``confirm=True`` it returns an artifact_id; poll studio_status until that
    artifact is completed. Reports have no download file.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate a report. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_report(
            notebook_id,
            ids,
            report_format=report_format,
            custom_prompt=custom_prompt,
            language=language,
            interactive=interactive,
        )
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Report generation started. Use studio_status to check progress.",
    }


async def flashcards_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    difficulty: str = "medium",
    confirm: bool = False,
) -> dict[str, Any]:
    """Create study flashcards from the notebook's sources.

    ``difficulty`` is easy, medium or hard (default medium). This spends quota
    and takes minutes: with ``confirm=False`` it does nothing and returns
    pending_confirmation. With ``confirm=True`` it returns an artifact_id; poll
    studio_status until completed. Flashcards have no download file.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate flashcards. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_flashcards(notebook_id, ids, difficulty)
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Flashcards generation started. Use studio_status to check progress.",
    }


async def quiz_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    question_count: int = 5,
    difficulty: str = "medium",
    confirm: bool = False,
) -> dict[str, Any]:
    """Create a multiple-choice quiz from the notebook's sources.

    ``question_count`` defaults to 5; ``difficulty`` is easy, medium or hard.
    This spends quota and takes minutes: with ``confirm=False`` it does nothing
    and returns pending_confirmation. With ``confirm=True`` it returns an
    artifact_id; poll studio_status until completed. Quizzes have no download
    file.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate a quiz. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_quiz(
            notebook_id, ids, question_count, difficulty
        )
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Quiz generation started. Use studio_status to check progress.",
    }


async def slide_deck_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    format: str = "detailed_deck",
    length: str = "default",
    language: str | None = None,
    focus_prompt: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Create a slide deck from the notebook's sources.

    ``format`` is detailed_deck or presenter_slides; ``length`` is short or
    default. This spends quota and takes minutes: with ``confirm=False`` it does
    nothing and returns pending_confirmation. With ``confirm=True`` it returns
    an artifact_id; poll studio_status until completed, then use its
    download_url for the PDF.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate a slide deck. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_slide_deck(
            notebook_id,
            ids,
            format=format,
            length=length,
            language=language,
            focus_prompt=focus_prompt,
        )
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Slide deck generation started. Use studio_status to check progress.",
    }


async def infographic_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    orientation: str = "landscape",
    detail_level: str = "standard",
    language: str | None = None,
    focus_prompt: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Create an infographic that summarises the notebook's sources visually.

    ``orientation`` is landscape, portrait or square; ``detail_level`` is
    concise, standard or detailed. This spends quota and takes minutes: with
    ``confirm=False`` it does nothing and returns pending_confirmation. With
    ``confirm=True`` it returns an artifact_id; poll studio_status until
    completed, then use its download_url for the image.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate an infographic. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_infographic(
            notebook_id,
            ids,
            orientation=orientation,
            detail_level=detail_level,
            language=language,
            focus_prompt=focus_prompt,
        )
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Infographic generation started. Use studio_status to check progress.",
    }


async def audio_overview_create(
    notebook_id: str,
    source_ids: list[str] | None = None,
    format: str = "deep_dive",
    length: str = "default",
    language: str | None = None,
    focus_prompt: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Create an Audio Overview: a podcast-style conversation about the sources.

    ``format`` is deep_dive, brief, critique or debate; ``length`` is short,
    default or long. This spends quota and takes minutes: with
    ``confirm=False`` it does nothing and returns pending_confirmation. With
    ``confirm=True`` it returns an artifact_id; poll studio_status until
    completed, then use its download_url for the audio file.
    """

    if not confirm:
        return pending_confirmation(
            "Set confirm=true to generate an audio overview. No quota was spent."
        )

    async with _new_client() as client:
        ids = await _resolve_source_ids(client, notebook_id, source_ids)
        artifact_id = await client.create_audio_overview(
            notebook_id,
            ids,
            format=format,
            length=length,
            language=language,
            focus_prompt=focus_prompt,
        )
    return {
        "status": "success",
        "artifact_id": artifact_id,
        "message": "Audio generation started. Use studio_status to check progress.",
    }


# ─── Catalog metadata used by the README and tests ─────────────────────

REPORT_FORMAT_NAMES = tuple(REPORT_FORMATS)
AUDIO_FORMAT_NAMES = tuple(AUDIO_FORMATS.names())
AUDIO_LENGTH_NAMES = tuple(AUDIO_LENGTHS.names())
INFOGRAPHIC_ORIENTATION_NAMES = tuple(INFOGRAPHIC_ORIENTATIONS.names())
INFOGRAPHIC_DETAIL_NAMES = tuple(INFOGRAPHIC_DETAILS.names())
SLIDE_DECK_FORMAT_NAMES = tuple(SLIDE_DECK_FORMATS.names())
SLIDE_DECK_LENGTH_NAMES = tuple(SLIDE_DECK_LENGTHS.names())
FLASHCARD_DIFFICULTY_NAMES = tuple(FLASHCARD_DIFFICULTIES.names())

TOOL_FUNCTIONS = (
    notebook_list,
    notebook_create,
    notebook_get,
    notebook_summarize,
    source_add_text,
    source_add_url,
    source_get_content,
    notebook_query,
    studio_status,
    report_create,
    flashcards_create,
    quiz_create,
    slide_deck_create,
    infographic_create,
    audio_overview_create,
)

__all__ = [
    "TOOL_FUNCTIONS",
    "audio_overview_create",
    "flashcards_create",
    "infographic_create",
    "notebook_create",
    "notebook_get",
    "notebook_list",
    "notebook_query",
    "notebook_summarize",
    "quiz_create",
    "report_create",
    "slide_deck_create",
    "source_add_text",
    "source_add_url",
    "source_get_content",
    "studio_status",
]
