# Google Slides Generation Pipeline - GSD

## 1) Goal
Build a reliable pipeline that generates Google Slides from:
- user prompt
- uploaded documents/files

The system should produce high-quality, structured slides while asking only essential clarification questions when needed.

## 2) Scope
### In scope
- Two-agent pipeline with a strict handoff contract.
- Agent 1 plans slide content/structure/design intent and runs clarification loop.
- Agent 2 converts approved spec to Google Slides operations and renders deck.
- Validation, retries, and error handling for render step.

### Out of scope (MVP)
- Full WYSIWYG editing UI.
- Human-in-the-loop design editor.
- Deep custom illustration generation pipeline.

## 3) Architecture
### Agent 1: Slide Planner (with Clarification Loop)
**Responsibility:** Understand user intent and source docs, then produce `slide_spec.json`.

**Inputs:**
- user prompt
- uploaded files/documents

**Outputs:**
- `slide_spec.json` (validated)
- `assumptions`
- `unresolved_questions` (prefer empty before handoff)

**Behavior:**
- Extract facts from docs and ground claims in sources.
- Build deck storyline and per-slide structure.
- Define text, layout intent, design guidance, icons/visual suggestions.
- Run clarification loop only for missing details that materially impact quality.

### Agent 2: Slide Renderer
**Responsibility:** Convert `slide_spec.json` into Google Slides operations and execute.

**Inputs:**
- approved `slide_spec.json`

**Outputs:**
- presentation ID/URL
- render logs
- per-slide retry/error report

**Behavior:**
- Deterministic conversion from spec to Slides operations.
- Validate before execution.
- Retry only failed slide operations.
- Avoid duplicate slide creation on retries (idempotency).

## 4) Skills Strategy
Yes, agents should use skills.

### Agent 1 skill set (core)
- `anthropics/skills/pdf` - parse and extract grounded content from uploaded PDFs.
- `anthropics/skills/docx` - parse Word documents and keep structural cues.
- `anthropics/skills/pptx` - ingest existing decks/templates to infer style and narrative structure.
- `coreyhaines31/marketingskills/content-strategy` - build deck storyline, section flow, and topic hierarchy.
- `coreyhaines31/marketingskills/copywriting` - improve slide copy clarity, concision, and audience fit.
- `anthropics/skills/theme-factory` - propose coherent theme directions (palette + font pairing) when brand guidance is limited.

### Agent 1 optional skills
- `jimliu/baoyu-skills/baoyu-slide-deck` - strong outline and slide composition workflow patterns.
- `jimliu/baoyu-skills/baoyu-infographic` - useful for data-heavy source material and diagram-first content.

### Agent 1 skill trigger matrix
- `pdf` -> Use when at least one `.pdf` is uploaded.
- `docx` -> Use when at least one `.docx` or `.doc` is uploaded.
- `pptx` -> Use when user provides prior decks/templates or asks to match an existing style.
- `content-strategy` -> Always use for deck-level narrative planning.
- `copywriting` -> Always use during final text pass before emitting `slide_spec.json`.
- `theme-factory` -> Use when user did not provide strict brand kit.
- `baoyu-slide-deck` / `baoyu-infographic` -> Use only when output needs richer visual planning or dense data visualization.

### Agent 2 skill set
- `googleworkspace/cli:gws-shared` (required prerequisite)
  - Handles auth model, global flags, and security/operational rules for all `gws` commands.
- `googleworkspace/cli:gws-slides` (required)
  - Core rendering engine for creating/updating slide content.
  - `https://skills.sh/googleworkspace/cli/gws-slides`
- `googleworkspace/cli:gws-drive` (strongly recommended)
  - Manage Drive files, folder placement, sharing permissions, and asset lifecycle around generated decks.

### Agent 2 optional skills (future phases)
- `googleworkspace/cli:gws-sheets` - if charts/tables are sourced from Google Sheets.
- `googleworkspace/cli:gws-docs` - if content is pulled directly from Google Docs instead of uploaded files.

### Agent 2 skill trigger matrix
- `gws-shared` -> Always load first (prerequisite for auth and execution conventions).
- `gws-slides` -> Always use for slide create/update/render operations.
- `gws-drive` -> Use when deck needs folder placement, sharing, file search, or external asset file handling.
- `gws-sheets` -> Use only when slide data references Sheets ranges/charts.
- `gws-docs` -> Use only when source content is stored in Google Docs.

### Suggested install commands
```bash
npx skills add https://github.com/anthropics/skills --skill pdf
npx skills add https://github.com/anthropics/skills --skill docx
npx skills add https://github.com/anthropics/skills --skill pptx
npx skills add https://github.com/coreyhaines31/marketingskills --skill content-strategy
npx skills add https://github.com/coreyhaines31/marketingskills --skill copywriting
npx skills add https://github.com/anthropics/skills --skill theme-factory
npx skills add https://github.com/googleworkspace/cli --skill gws-shared
npx skills add https://github.com/googleworkspace/cli --skill gws-slides
npx skills add https://github.com/googleworkspace/cli --skill gws-drive
```

## 5) Clarification Guardrail (Agent 1)
Clarification loop is owned by Agent 1.

### Ask questions only when they materially change output quality
Examples:
- target audience
- slide count/duration
- tone/style (executive, technical, sales)
- must-include points, names, or legal/compliance constraints
- branding constraints (logo/colors)

### Policy
- Ask max 3-5 essential questions per round.
- If user does not answer, apply sensible defaults and continue.
- Record defaults under `assumptions`.
- Keep `unresolved_questions` explicit.

## 6) Handoff Contract (`slide_spec.json`)
Agent 1 -> Agent 2 contract must be schema-validated.

```json
{
  "presentation": {
    "title": "Q2 Product Update",
    "audience": "Leadership",
    "tone": "executive",
    "target_slide_count": 10,
    "theme": {
      "palette": ["#0B1F3A", "#1E88E5", "#F5F7FA"],
      "font_heading": "Montserrat",
      "font_body": "Source Sans 3"
    }
  },
  "global_constraints": {
    "must_mention": ["ARR", "churn", "roadmap"],
    "forbidden_claims": [],
    "citation_mode": "footnote"
  },
  "slides": [
    {
      "id": "s1",
      "type": "title",
      "layout": "title_subtitle",
      "elements": [
        { "type": "text", "role": "title", "content": "Q2 Product Update" },
        { "type": "text", "role": "subtitle", "content": "Progress, metrics, next bets" }
      ],
      "notes": "30 sec opener",
      "sources": ["doc:brief.pdf#p2"]
    }
  ],
  "assumptions": [
    "Defaulted to executive tone"
  ],
  "unresolved_questions": []
}
```

## 7) Rendering and Retry Policy (Agent 2)
1. Validate `slide_spec.json` against schema.
2. Compile each slide into operation list.
3. Dry-validate operation payloads.
4. Execute per slide.
5. On failure, classify error (`syntax`, `missing_asset`, `overflow/layout`, `api/transient`).
6. Retry only failed slide up to configured limit.
7. Preserve idempotency keys to prevent duplicate slides.

## 8) Non-Functional Requirements
- **Reliability:** deterministic render path and bounded retries.
- **Traceability:** each claim can be mapped to source docs when required.
- **Observability:** logs for planning, clarification, rendering, retries, failures.
- **Safety:** avoid ungrounded claims; surface assumptions clearly.

## 9) MVP Acceptance Criteria
- User can provide prompt + files and receive a deck URL.
- Agent 1 asks only essential questions, not generic extras.
- Agent 1 outputs valid `slide_spec.json` every run.
- Agent 2 renders deck from spec with retry handling.
- Failures are reported per-slide with actionable messages.

## 10) MVP Implementation Plan
1. Define and lock `slide_spec` JSON schema + validator.
2. Build Agent 1 prompt and clarification policy.
3. Build document ingestion and fact-grounding pipeline.
4. Implement Agent 2 using `gws-slides` skill.
5. Add render retry/idempotency/error classification.
6. Run evaluation set (5-10 realistic prompts/docs).

## 11) Open Decisions
- Preferred default theme when user gives no brand guidance.
- Maximum slide count fallback default.
- Citation strictness level (all claims vs key claims).
- Whether to block final render if unresolved questions remain.
