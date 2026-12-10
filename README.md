# notebook-connector

Unofficial MCP connector for Google NotebookLM. It talks to the private
`batchexecute` endpoints used by the NotebookLM web app, exposes notebooks and
sources as typed MCP tools, and can start Studio generation behind an explicit
confirmation gate.

This project is not affiliated with Google. The API is undocumented and can
change or break at any time.

## Requirements

- Python 3.11 or newer
- A Google account signed in to NotebookLM
- Node.js only if you use the reference CLI to authenticate
  (`notebooklm-mcp` / `npx @m4ykeldev/notebooklm-mcp`)

## Installation

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
```

The console script is `notebook-connector`; it starts the FastMCP server over
stdio.

## Authentication

Credentials are read from `~/.notebooklm-mcp/auth.json`, the file written by the
reference `notebooklm-mcp` project:

```bash
notebooklm-mcp auth
# or, without a global install:
npx @m4ykeldev/notebooklm-mcp auth
```

The file must contain the Google cookies `SID`, `HSID`, `SSID`, `APISID` and
`SAPISID`, plus `csrf_token`, `session_id` and optionally `bl`. Environment
variables are also supported as a fallback: `NOTEBOOKLM_COOKIES`,
`NOTEBOOKLM_CSRF_TOKEN`, `NOTEBOOKLM_SESSION_ID` and `NOTEBOOKLM_BL`.

The connector never prints cookie values, never launches a browser and never
writes `auth.json`. If Google rejects the session, the error asks you to run
`notebooklm-mcp auth` once and retry.

## Hermes configuration

Add a stdio MCP server entry to `~/.hermes/config.yaml`, pointing at the
installed script (or use the virtualenv path):

```yaml
mcp_servers:
  notebook-connector:
    command: notebook-connector
    args: []
    timeout: 300
```

Restart Hermes after changing the configuration. The tools then appear under
the `notebook-connector` server name.

## Tools

| Tool | Purpose |
| --- | --- |
| `notebook_list` | List owned and shared notebooks, with sources and timestamps. |
| `notebook_create` | Create an empty notebook. |
| `notebook_get` | Read one notebook and its source IDs. |
| `notebook_summarize` | Get NotebookLM's overview and suggested questions. |
| `source_add_text` | Add pasted text, or read a local file under cwd/tmp. |
| `source_add_url` | Add a public web page or YouTube URL. |
| `source_get_content` | Get the full text extracted from one source. |
| `notebook_query` | Ask a question from the notebook's sources. |
| `studio_status` | List Studio artifacts, status and download URLs. |
| `report_create` | Create a Briefing Doc, Study Guide, Blog Post or custom report. |
| `flashcards_create` | Create study flashcards. |
| `quiz_create` | Create a multiple-choice quiz. |
| `slide_deck_create` | Create a slide deck (PDF download when completed). |
| `infographic_create` | Create an infographic image. |
| `audio_overview_create` | Create an Audio Overview (podcast-style audio). |

`report_create` takes `interactive=False` by default, which produces a
plain-text document. `interactive=True` requests the Studio-embedded
interactive report. The flag is sent in the last slot of the report options
payload.

A Video Overview client method exists, but no MCP tool is exposed because the
video tool was not part of the requested surface.

## Studio quota and confirmation

Studio generation uses the signed-in user's NotebookLM quota, can take several
minutes, and cannot always be cancelled. Every Studio tool therefore takes
`confirm: bool = False`:

- With `confirm` omitted or `false`, the tool returns
  `status: "pending_confirmation"` and makes no network request, so no quota is
  spent.
- With `confirm: true`, it starts generation and returns an `artifact_id`.
- Poll `studio_status` every 30-60 seconds until that artifact is `completed`
  or `failed`.

Reports, flashcards and quizzes have no download file: open them in NotebookLM.
Completed audio, video, infographics and slide decks expose a `download_url`.
Retrying after an ambiguous failure can create a duplicate and spend more
quota; check `studio_status` first.

## Unofficial API notes

- Base host: `https://notebook.google.com` (the legacy
  `notebooklm.google.com` host redirects and must not be used for RPC calls,
  because a cross-origin redirect drops cookies).
- Batchexecute path: `/_/LabsTailwindUi/data/batchexecute`.
- Free-form query path:
  `/_/LabsTailwindUi/data/google.internal.labs.tailwind.orchestration.v1.LabsTailwindOrchestrationService/GenerateFreeFormStreamed`.
- RPC IDs, Studio type codes and option codes mirror the web client as
  observed in the reference implementation. They are brittle by nature.
- Responses are Google's framed `)]}'` format with optional byte-count lines;
  both framed and bare JSON chunks are parsed.
- Transient HTTP 429/5xx responses and transport errors are retried a bounded
  number of times. Error code `16` in an RPC response is treated as an expired
  session and is never retried blindly.

## Tests

```bash
pytest
```

The suite uses `httpx.MockTransport`; it performs no network calls and never
reads credentials. Tests cover report payloads with `interactive` true and
false, the confirmation gate, source payload shapes, Studio payload positions,
retries, auth errors, response parsing and MCP tool enumeration.

## License

MIT
