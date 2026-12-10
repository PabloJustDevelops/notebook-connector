"""Constants and wire-code mappings for Google NotebookLM.

The values here mirror the payloads the NotebookLM web app sends. Google can
change them without notice; this project is an unofficial client.
"""

from __future__ import annotations

from typing import Final


class CodeMapper:
    """Map human-readable option names to the integer codes used on the wire."""

    def __init__(self, mapping: dict[str, int], unknown_label: str = "unknown") -> None:
        self._name_to_code = {name.lower(): code for name, code in mapping.items()}
        self._code_to_name = {code: name for name, code in mapping.items()}
        self._unknown_label = unknown_label
        self._display_names = sorted(mapping)

    def get_code(self, name: str) -> int:
        code = self._name_to_code.get(name.lower())
        if code is None:
            raise ValueError(f'Invalid value "{name}". Valid options: {self.options_str()}')
        return code

    def get_name(self, code: int | None) -> str:
        if code is None:
            return self._unknown_label
        return self._code_to_name.get(code, self._unknown_label)

    def options_str(self) -> str:
        return ", ".join(self._display_names)

    def names(self) -> list[str]:
        return list(self._display_names)


# RPC identifiers used by the current NotebookLM web client.
RPC_IDS: Final[dict[str, str]] = {
    "LIST_NOTEBOOKS": "wXbhsf",
    "GET_NOTEBOOK": "rLM1Ne",
    "CREATE_NOTEBOOK": "CCqFvf",
    "RENAME_NOTEBOOK": "s0tc2d",
    "DELETE_NOTEBOOK": "WWINqb",
    "ADD_SOURCE": "izAoDd",
    "GET_SOURCE": "hizoJc",
    "SYNC_DRIVE": "FLmJqe",
    "DELETE_SOURCE": "tGMBJ",
    "QUERY": "ZAnZ8",
    "GET_CONVERSATIONS": "hPTbtc",
    "SUBSCRIPTION": "ozz5Z",
    "SETTINGS": "ZwVcOc",
    "GET_SUMMARY": "VfAZjd",
    "GET_SOURCE_GUIDE": "tr032e",
    "START_FAST_RESEARCH": "Ljjv0c",
    "START_DEEP_RESEARCH": "QA9ei",
    "POLL_RESEARCH": "e3bVqc",
    "IMPORT_RESEARCH": "LBwxtb",
    "CREATE_STUDIO": "R7cb6c",
    "POLL_STUDIO": "gArtLc",
}

OWNERSHIP_MINE: Final[int] = 1
OWNERSHIP_SHARED: Final[int] = 2

SOURCE_TYPES = CodeMapper(
    {
        "google_docs": 1,
        "google_slides_sheets": 2,
        "pdf": 3,
        "pasted_text": 4,
        "web_page": 5,
        "generated_text": 8,
        "youtube": 9,
        "media": 10,
        "uploaded_file": 11,
        "image": 13,
        "word_doc": 14,
    }
)

STUDIO_TYPES = CodeMapper(
    {
        "audio": 1,
        "report": 2,
        "video": 3,
        "flashcards": 4,
        "infographic": 7,
        "slide_deck": 8,
        "data_table": 9,
    }
)

AUDIO_FORMATS = CodeMapper({"deep_dive": 1, "brief": 2, "critique": 3, "debate": 4})
AUDIO_LENGTHS = CodeMapper({"short": 1, "default": 2, "long": 3})

VIDEO_FORMATS = CodeMapper({"explainer": 1, "brief": 2})
VIDEO_STYLES = CodeMapper(
    {
        "auto_select": 1,
        "custom": 2,
        "classic": 3,
        "whiteboard": 4,
        "kawaii": 5,
        "anime": 6,
        "watercolor": 7,
        "retro_print": 8,
        "heritage": 9,
        "paper_craft": 10,
    }
)

INFOGRAPHIC_ORIENTATIONS = CodeMapper({"landscape": 1, "portrait": 2, "square": 3})
INFOGRAPHIC_DETAILS = CodeMapper({"concise": 1, "standard": 2, "detailed": 3})

SLIDE_DECK_FORMATS = CodeMapper({"detailed_deck": 1, "presenter_slides": 2})
SLIDE_DECK_LENGTHS = CodeMapper({"short": 1, "default": 3})

FLASHCARD_DIFFICULTIES = CodeMapper({"easy": 1, "medium": 2, "hard": 3})
FLASHCARD_COUNT_DEFAULT: Final[int] = 2

REPORT_FORMATS: Final[dict[str, dict[str, str]]] = {
    "Briefing Doc": {
        "title": "Briefing Doc",
        "description": "A comprehensive briefing document",
        "prompt": "Create a briefing document",
    },
    "Study Guide": {
        "title": "Study Guide",
        "description": "A study guide for the material",
        "prompt": "Create a study guide",
    },
    "Blog Post": {
        "title": "Blog Post",
        "description": "A blog post about the material",
        "prompt": "Create a blog post",
    },
    "Create Your Own": {
        "title": "Create Your Own",
        "description": "Custom report format",
        "prompt": "",
    },
}

# NotebookLM moved from notebooklm.google.com to notebook.google.com. Requests
# must go straight to the new host: a cross-origin redirect drops Cookie.
BASE_URL: Final[str] = "https://notebook.google.com"
LEGACY_BASE_URL: Final[str] = "https://notebooklm.google.com"
BATCHEXECUTE_PATH: Final[str] = "/_/LabsTailwindUi/data/batchexecute"
QUERY_PATH: Final[str] = (
    "/_/LabsTailwindUi/data/"
    "google.internal.labs.tailwind.orchestration.v1."
    "LabsTailwindOrchestrationService/GenerateFreeFormStreamed"
)

# Context the web app sends with queries and research imports.
CLIENT_CONTEXT: Final[list[object]] = [
    2,
    None,
    [1],
    [1, None, None, None, None, None, None, None, None, None, [1, 3]],
]

DEFAULT_BL: Final[str] = "boq_labs-tailwind-frontend_20260419.02_p0"

REQUIRED_COOKIES: Final[tuple[str, ...]] = ("SID", "HSID", "SSID", "APISID", "SAPISID")

USER_AGENT: Final[str] = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)

DEFAULT_TIMEOUT: Final[float] = 30.0
EXTENDED_TIMEOUT: Final[float] = 120.0


def is_notebooklm_url(url: object) -> bool:
    """Return True when ``url`` is a page on the current or legacy NotebookLM host."""

    if not isinstance(url, str):
        return False
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    origin = f"{parts.scheme}://{parts.netloc}"
    return origin in (BASE_URL, LEGACY_BASE_URL)
