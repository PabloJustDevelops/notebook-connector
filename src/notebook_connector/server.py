"""FastMCP server exposing the NotebookLM connector tools over stdio."""

from __future__ import annotations

from fastmcp import FastMCP

from .tools import TOOL_FUNCTIONS

SERVER_INSTRUCTIONS = """\
Google NotebookLM: notebooks of sources (web pages, YouTube, text) that answer
questions only from those sources and generate Studio content.

Workflow: find a notebook with notebook_list (match by title before creating a
duplicate) or create one with notebook_create. Add sources with source_add_url
or source_add_text; each returns the new source's id. Ask questions with
notebook_query and pass the returned conversation_id back for follow-ups.

Studio tools (report, flashcards, quiz, slide deck, infographic, audio) spend
the user's NotebookLM quota and take minutes: they act only with confirm=true.
With confirm=false they return pending_confirmation and spend nothing. After a
successful create, poll studio_status for the returned artifact_id.

Authentication is read from ~/.notebooklm-mcp/auth.json. If a call reports an
authentication error, ask the user to run `notebooklm-mcp auth` (or
`npx @m4ykeldev/notebooklm-mcp auth`) once in a terminal. This server never
launches a browser or writes the credential file."""

mcp = FastMCP(
    "notebook-connector",
    instructions=SERVER_INSTRUCTIONS,
)

# ``mcp.tool()(fn)`` works on FastMCP 2, 3 and 4; older releases do not accept a
# callable as the first positional argument.
for _tool in TOOL_FUNCTIONS:
    mcp.tool()(_tool)


def main() -> None:
    """Run the MCP server over stdio."""

    mcp.run()


if __name__ == "__main__":
    main()
