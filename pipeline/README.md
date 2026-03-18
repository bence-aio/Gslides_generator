# Pipeline Orchestration

`pipeline/orchestrate.py` runs:
1. Agent 1 planner (internally Agent 1A -> Agent 1B -> Agent 1C)
2. `slide_spec` schema validation
3. Agent 2 renderer

It also enforces required skills by default.

Included adapters:
- `pipeline/agent1_adapter.py`
- `pipeline/agent2_adapter.py`

## Prerequisites
- Python 3.10+
- `jsonschema` package:

```bash
pip install jsonschema
```

- Agent 1 adapter dependencies:

```bash
pip install pypdf pypdfium2 pymupdf
```

- Custom local figure extractor:
  - `pipeline/extract_pdf_figures.py` (PyMuPDF backend)

- LLM credentials for Agent 1 adapter (choose one):
  - Gemini (default if key exists):
    - `GEMINI_API_KEY` or `GOOGLE_API_KEY`
    - optional `AGENT1_MODEL` (default: `gemini-2.0-flash`)
    - optional `GEMINI_BASE_URL` (default: `https://generativelanguage.googleapis.com/v1beta`)
  - Vertex AI (default if service-account creds exist and Gemini/OpenAI keys are absent):
    - `GOOGLE_APPLICATION_CREDENTIALS`
    - optional `GOOGLE_CLOUD_PROJECT` (auto-inferred from creds when possible)
    - optional `GOOGLE_CLOUD_LOCATION` (default: `us-central1`)
    - optional `AGENT1A_MODEL` (default: `gemini-2.5-flash`)
    - optional `AGENT1B_MODEL` (default: `gemini-2.5-pro`)
    - optional `AGENT1C_MODEL` (default: `AGENT1B_MODEL`)
    - optional `AGENT1_MODEL` (legacy fallback)
  - OpenAI-compatible:
    - `OPENAI_API_KEY`
    - optional `AGENT1_MODEL` (default: `openai/gpt-5.3-codex`)
    - optional `OPENAI_BASE_URL` (default: `https://api.openai.com/v1`)
  - optional selector: `AGENT1_LLM_PROVIDER=vertex|gemini|openai`

- Installed skills in `~/.agents/skills/`:
  - Agent 1: `pdf`, `docx`, `pptx`, `content-strategy`, `copywriting`, `theme-factory`, `presentation-design`
  - Agent 2: `gws-shared`, `gws-slides`, `gws-drive`

## Agent Command Contract
The script is runtime-agnostic. You provide commands that:
- read JSON from stdin
- write JSON to stdout

Preferred planner response:

```json
{
  "slide_spec": { "...": "..." },
  "skills_used": ["pdf", "docx", "pptx", "content-strategy", "copywriting", "theme-factory"]
}
```

Preferred renderer response:

```json
{
  "status": "success",
  "presentation_id": "...",
  "presentation_url": "https://docs.google.com/presentation/d/.../edit",
  "skills_used": ["gws-shared", "gws-slides", "gws-drive"]
}
```

## Run

```bash
python pipeline/orchestrate.py \
  --user-prompt "Create a 10-slide investor update from uploaded docs" \
  --input-file /absolute/path/to/brief.pdf \
  --input-file /absolute/path/to/kpis.xlsx \
  --agent1-cmd "python pipeline/agent1_adapter.py" \
  --agent1a-prompt "agent1a_extractor_prompt.md" \
  --agent1b-prompt "agent1b_builder_prompt.md" \
  --agent1c-prompt "agent1c_designer_prompt.md"
```

You can also set env vars instead of flags:
- `AGENT1_CMD`
- `AGENT2_CMD`

Optional rendering template:
- `AGENT2_TEMPLATE_PRESENTATION_ID` (Google Slides file ID)
  - When set, Agent 2 copies this template deck and renders into the copy.

If `--agent2-cmd` and `AGENT2_CMD` are both omitted, default is:
- `python pipeline/agent2_adapter.py`

## Artifacts
Each run is stored in `runs/<timestamp>/`:
- `agent1_input.json`
- `agent1_output_raw.json`
- `slide_spec.json`
- `render_spec.json`
- `slide_spec.validation.json`
- `agent2_input.json`
- `agent2_output_raw.json`
- `result.json`

## Skill Enforcement
By default, orchestration fails if required skills are not reported in `skills_used`.

To disable strict enforcement:

```bash
python pipeline/orchestrate.py ... --no-enforce-skill-usage
```
