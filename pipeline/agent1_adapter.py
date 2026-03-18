#!/usr/bin/env python3
"""Agent 1 adapter with 1A -> 1B internal orchestration.

Flow:
1) Read orchestrator payload from stdin.
2) Extract text from uploaded files (PDF/DOCX/PPTX/plain fallback).
3) Run Agent 1A prompt to produce plan.json.
4) Run Agent 1B prompt to produce slide_spec.json.
5) Validate slide_spec against schema and repair once.
6) Return {slide_spec, skills_used} JSON.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

try:
    import jsonschema  # type: ignore
except Exception:  # pragma: no cover
    jsonschema = None

try:
    import google.auth  # type: ignore
    from google.auth.transport.requests import Request as GoogleAuthRequest  # type: ignore
except Exception:  # pragma: no cover
    google = None  # type: ignore
    GoogleAuthRequest = None  # type: ignore

try:
    from pypdf import PdfReader  # type: ignore
except Exception:  # pragma: no cover
    PdfReader = None

try:
    import pypdfium2 as pdfium  # type: ignore
except Exception:  # pragma: no cover
    pdfium = None

try:
    from PIL import Image  # type: ignore
except Exception:  # pragma: no cover
    Image = None


REQUIRED_SKILLS = [
    "pdf",
    "docx",
    "pptx",
    "content-strategy",
    "copywriting",
    "theme-factory",
    "presentation-design",
]

AGENT1A_REQUIRED_SKILLS = [
    "pdf",
    "docx",
    "pptx",
    "content-strategy",
    "copywriting",
]

AGENT1B_REQUIRED_SKILLS = [
    "content-strategy",
    "copywriting",
    "theme-factory",
]

AGENT1C_REQUIRED_SKILLS = [
    "presentation-design",
    "content-strategy",
    "copywriting",
    "theme-factory",
]

MAX_FILE_EXTRACT_CHARS = 24000
MAX_TOTAL_CONTEXT_CHARS = 120000


def _load_env_file() -> None:
    env_path = Path.cwd() / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _read_input() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("No stdin payload received")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Input payload must be a JSON object")
    return payload


def _safe_read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        try:
            return path.read_text(encoding="latin-1")
        except Exception:
            return ""


def _extract_pdf(path: Path) -> str:
    if PdfReader is None:
        return ""
    try:
        reader = PdfReader(str(path))
        chunks: list[str] = []
        for page in reader.pages:
            text = page.extract_text() or ""
            if text:
                chunks.append(text)
            if sum(len(c) for c in chunks) >= MAX_FILE_EXTRACT_CHARS:
                break
        return "\n".join(chunks)[:MAX_FILE_EXTRACT_CHARS]
    except Exception:
        return ""


def _extract_docx(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as zf:
            with zf.open("word/document.xml") as f:
                xml_bytes = f.read()
        root = ElementTree.fromstring(xml_bytes)
        texts: list[str] = []
        for node in root.iter():
            if node.tag.endswith("}t") and node.text:
                texts.append(node.text)
        return " ".join(texts)[:MAX_FILE_EXTRACT_CHARS]
    except Exception:
        return ""


def _extract_pptx(path: Path) -> str:
    texts: list[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            slide_names = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            slide_names.sort()
            for name in slide_names:
                with zf.open(name) as f:
                    xml_bytes = f.read()
                root = ElementTree.fromstring(xml_bytes)
                for node in root.iter():
                    if node.tag.endswith("}t") and node.text:
                        texts.append(node.text)
                if sum(len(t) for t in texts) >= MAX_FILE_EXTRACT_CHARS:
                    break
        return " ".join(texts)[:MAX_FILE_EXTRACT_CHARS]
    except Exception:
        return ""


def _extract_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        txt = _extract_pdf(path)
        if txt:
            return txt
    if ext == ".docx":
        txt = _extract_docx(path)
        if txt:
            return txt
    if ext == ".pptx":
        txt = _extract_pptx(path)
        if txt:
            return txt
    return _safe_read_text(path)[:MAX_FILE_EXTRACT_CHARS]


def _build_document_context(input_files: list[str]) -> str:
    blocks: list[str] = []
    total = 0
    for file_str in input_files:
        path = Path(file_str)
        if not path.exists() or not path.is_file():
            blocks.append(f"[FILE MISSING] {path}")
            continue
        content = _extract_file(path)
        if not content.strip():
            blocks.append(f"[FILE EMPTY/UNREADABLE] {path.name}")
            continue
        snippet = content[:MAX_FILE_EXTRACT_CHARS]
        block = f"\n=== FILE: {path.name} ===\n{snippet}\n"
        blocks.append(block)
        total += len(block)
        if total >= MAX_TOTAL_CONTEXT_CHARS:
            break
    joined = "\n".join(blocks)
    return joined[:MAX_TOTAL_CONTEXT_CHARS]


def _extract_json_obj(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Model response does not contain JSON object")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Parsed model output is not a JSON object")
    return parsed


def _validate_slide_spec(schema: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    if jsonschema is None:
        return []
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(spec), key=lambda e: list(e.path))
    out: list[str] = []
    for err in errors:
        path = ".".join(str(x) for x in err.path) or "<root>"
        out.append(f"{path}: {err.message}")
    return out


def _validate_any_schema(schema: dict[str, Any], obj: dict[str, Any]) -> list[str]:
    if jsonschema is None:
        return []
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(obj), key=lambda e: list(e.path))
    out: list[str] = []
    for err in errors:
        path = ".".join(str(x) for x in err.path) or "<root>"
        out.append(f"{path}: {err.message}")
    return out


def _fallback_spec(user_prompt: str, input_files: list[str]) -> dict[str, Any]:
    count_match = re.findall(r"(\d{1,3})\s*slides?", user_prompt.lower())
    count = int(count_match[-1]) if count_match else 8
    count = max(1, min(100, count))
    title = "Generated Presentation"
    if input_files:
        title = Path(input_files[0]).stem.replace("-", " ").replace("_", " ").title()

    slides: list[dict[str, Any]] = []
    for i in range(1, count + 1):
        slide_type = "content"
        layout = "two_column"
        if i == 1:
            slide_type = "title"
            layout = "title_subtitle"
        elif i == count:
            slide_type = "closing"
            layout = "thank_you_contact"
        slides.append(
            {
                "id": f"s{i:02d}",
                "index": i,
                "type": slide_type,
                "layout": layout,
                "objective": f"Deliver message for slide {i}",
                "narrative_role": "other",
                "elements": [
                    {
                        "id": f"s{i:02d}_e1",
                        "type": "text",
                        "role": "title" if i == 1 else "heading",
                        "content": title if i == 1 else f"Slide {i}",
                        "placement": {"zone": "top"},
                    },
                    {
                        "id": f"s{i:02d}_e2",
                        "type": "text",
                        "role": "bullets",
                        "content": [
                            "Add grounded insight from provided sources",
                            "State implication clearly",
                            "End with actionable takeaway",
                        ],
                        "placement": {"zone": "main"},
                    },
                ],
                "speaker_notes": "Fallback draft slide.",
                "sources": [f"file:{Path(p).name}" for p in input_files],
                "qa_checks": ["no_overflow", "contrast_aa"],
            }
        )

    return {
        "version": "1.0.0",
        "request_id": f"req_{uuid.uuid4().hex[:12]}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "ready_for_render",
        "presentation": {
            "title": title,
            "subtitle": "Auto-generated fallback",
            "audience": "general",
            "tone": "professional",
            "language": "en",
            "target_slide_count": count,
            "aspect_ratio": "16:9",
            "design_intent": {
                "mood": ["clear"],
                "visual_style": ["editorial"],
                "energy": "medium",
                "content_density": "balanced",
                "imagery_direction": "document-grounded visuals",
                "icon_style": "minimal",
                "animation_intent": "subtle",
            },
            "brand_constraints": {
                "must_use_logo": False,
                "logo_asset_id": None,
                "fixed_colors": [],
                "fixed_fonts": [],
                "forbidden_styles": ["low contrast"],
            },
            "style_rules": {
                "min_contrast_standard": "WCAG_AA",
                "max_font_families": 2,
                "max_colors_excluding_neutrals": 4,
                "allow_generated_theme_tokens": True,
                "avoid_template_repetition": True,
            },
            "theme_tokens": {
                "generated_for_this_deck": True,
                "generation_strategy": "fallback default",
                "palette": None,
                "fonts": None,
                "rationale": "Fallback mode",
            },
        },
        "global_constraints": {
            "must_mention": [],
            "must_not_mention": [],
            "forbidden_claims": [],
            "compliance_notes": [],
            "citation_mode": "footnote",
            "max_bullets_per_slide": 5,
            "max_words_per_bullet": 12,
        },
        "assets": [],
        "slides": slides,
        "assumptions": ["Fallback spec used due to planning failure."],
        "unresolved_questions": [],
        "render_hints": {
            "idempotency_key": f"idem_{uuid.uuid4().hex[:12]}",
            "on_overflow": "reduce_body_font_then_trim_text",
            "on_missing_asset": "replace_with_shape_placeholder",
            "on_api_transient": "retry_with_exponential_backoff",
            "max_retries_per_slide": 2,
        },
    }


def _call_openai(system_prompt: str, user_content: str, model_override: str | None = None) -> str:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set")

    model = model_override or os.environ.get("AGENT1_MODEL", "openai/gpt-5.3-codex")
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    endpoint = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"OpenAI HTTP {e.code}: {body[:1000]}") from e
    data = json.loads(raw)
    choices = data.get("choices", [])
    if not choices:
        raise RuntimeError("OpenAI returned no choices")
    message = choices[0].get("message", {})
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    raise RuntimeError("OpenAI response content format not supported")


def _call_gemini(system_prompt: str, user_content: str, model_override: str | None = None) -> str:
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY (or GOOGLE_API_KEY) is not set")

    model = model_override or os.environ.get("AGENT1_MODEL", "gemini-2.0-flash")
    base_url = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    endpoint = f"{base_url}/models/{model}:generateContent?key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        "generationConfig": {"temperature": 0.2},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Gemini HTTP {e.code}: {body[:1000]}") from e
    data = json.loads(raw)
    candidates = data.get("candidates", [])
    if not candidates:
        raise RuntimeError("Gemini returned no candidates")
    content = candidates[0].get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else []
    texts = [p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
    joined = "\n".join(t for t in texts if t)
    if not joined.strip():
        raise RuntimeError("Gemini response had no text output")
    return joined


def _resolve_vertex_project_location() -> tuple[str, str]:
    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "").strip() or "us-central1"

    if project:
        return project, location

    cred_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if cred_path:
        try:
            data = json.loads(Path(cred_path).read_text(encoding="utf-8"))
            p = str(data.get("project_id", "")).strip()
            if p:
                return p, location
        except Exception:
            pass

    raise RuntimeError("GOOGLE_CLOUD_PROJECT is not set and project_id could not be inferred")


def _call_vertex(system_prompt: str, user_content: str, model_override: str | None = None) -> str:
    if google is None or GoogleAuthRequest is None:
        raise RuntimeError("google-auth is not installed. Install with: pip install google-auth requests")

    project, location = _resolve_vertex_project_location()
    model = model_override or os.environ.get("AGENT1_MODEL", "gemini-2.5-flash")
    endpoint = (
        f"https://{location}-aiplatform.googleapis.com/v1/projects/{project}/"
        f"locations/{location}/publishers/google/models/{model}:generateContent"
    )

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(GoogleAuthRequest())
    token = credentials.token
    if not token:
        raise RuntimeError("Failed to obtain Google access token for Vertex")

    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        "generationConfig": {"temperature": 0.2},
    }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Vertex HTTP {e.code}: {body[:1000]}") from e

    data = json.loads(raw)
    candidates = data.get("candidates", [])
    if not candidates:
        raise RuntimeError("Vertex returned no candidates")
    content = candidates[0].get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else []
    texts = [p.get("text", "") for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]
    joined = "\n".join(t for t in texts if t)
    if not joined.strip():
        raise RuntimeError("Vertex response had no text output")
    return joined


def _call_llm(system_prompt: str, user_content: str, model_override: str | None = None) -> str:
    provider = os.environ.get("AGENT1_LLM_PROVIDER", "").strip().lower()
    if not provider:
        if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            provider = "gemini"
        elif os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            provider = "vertex"
        elif os.environ.get("OPENAI_API_KEY"):
            provider = "openai"
        else:
            provider = "gemini"

    if provider == "vertex":
        return _call_vertex(system_prompt, user_content, model_override=model_override)
    if provider == "gemini":
        return _call_gemini(system_prompt, user_content, model_override=model_override)
    if provider == "openai":
        return _call_openai(system_prompt, user_content, model_override=model_override)
    raise RuntimeError("Unsupported AGENT1_LLM_PROVIDER. Use 'vertex', 'gemini', or 'openai'.")


def _agent1a_payload(
    user_prompt: str,
    input_files: list[str],
    extracted_docs: str,
) -> str:
    file_list = "\n".join(f"- {Path(p).name}: {p}" for p in input_files) or "- none"
    return (
        "Create plan.json from the provided inputs.\n"
        "Return ONLY JSON. No markdown, no commentary.\n"
        "Do not wrap with code fences.\n\n"
        f"User prompt:\n{user_prompt}\n\n"
        f"Input files:\n{file_list}\n\n"
        f"Extracted source content:\n{extracted_docs}\n"
    )


def _agent1b_payload(
    user_prompt: str,
    plan_obj: dict[str, Any],
    schema_summary: str,
    fix_errors: list[str] | None = None,
) -> str:
    fix_section = ""
    if fix_errors:
        joined = "\n".join(f"- {e}" for e in fix_errors)
        fix_section = (
            "\nValidation errors from previous attempt:\n"
            f"{joined}\n"
            "Fix all errors and regenerate full slide_spec JSON.\n"
        )
    return (
        "Convert this plan.json into a complete schema-valid slide_spec.json.\n"
        "Return ONLY JSON. No markdown, no commentary.\n"
        "Do not wrap with code fences.\n\n"
        f"User prompt:\n{user_prompt}\n\n"
        f"Schema guidance:\n{schema_summary}\n\n"
        f"plan.json:\n{json.dumps(plan_obj, ensure_ascii=True)}\n"
        f"{fix_section}"
    )


def _schema_summary() -> str:
    return (
        "Required top-level fields: version, request_id, presentation, global_constraints, "
        "slides, assumptions, unresolved_questions.\n"
        "Each slide requires: id, index, type, layout, objective, elements, speaker_notes, sources.\n"
        "Allowed slide type enum: title, section, content, comparison, timeline, data, quote, closing.\n"
        "Each element requires: id, type, role, placement. If type=image, asset_id required.\n"
        "Ensure JSON strictly follows schema and includes non-repetitive slide content grounded in sources."
    )


def _load_schema() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    schema_path = root / "slide_spec.schema.json"
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema not found: {schema_path}")
    return json.loads(schema_path.read_text(encoding="utf-8"))


def _normalize_spec(candidate: Any) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise ValueError("Model output must be a JSON object")
    if isinstance(candidate.get("slide_spec"), dict):
        return candidate["slide_spec"]
    return candidate


def _normalize_plan(candidate: Any) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise ValueError("Agent 1A output must be a JSON object")
    if isinstance(candidate.get("plan"), dict):
        return candidate["plan"]
    return candidate


def _normalize_render_spec(candidate: Any) -> dict[str, Any]:
    if not isinstance(candidate, dict):
        raise ValueError("Agent 1C output must be a JSON object")
    if isinstance(candidate.get("render_spec"), dict):
        return candidate["render_spec"]
    return candidate


def _fallback_render_spec(slide_spec: dict[str, Any]) -> dict[str, Any]:
    slides = slide_spec.get("slides", []) if isinstance(slide_spec.get("slides"), list) else []
    rs_slides: list[dict[str, Any]] = []
    for s in slides:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id", ""))
        elements = s.get("elements", []) if isinstance(s.get("elements"), list) else []
        has_chart = any(isinstance(e, dict) and str(e.get("type", "")).lower() == "chart" for e in elements)
        rs_slides.append(
            {
                "slide_id": sid,
                "layout_variant": "chart_right_text_left" if has_chart else "body",
                "text_density": "low" if has_chart else "medium",
                "visual_priority": "high" if has_chart else "medium",
                "background_style": "accent_band",
                "body_font_size": 14 if has_chart else 16,
                "title_font_size": 30,
                "text_budget": {
                    "max_bullets": 3 if has_chart else 5,
                    "max_words_per_bullet": 10 if has_chart else 14,
                },
                "zones": {
                    "title": {"x": 50, "y": 32, "w": 620, "h": 70},
                    "body": {"x": 50, "y": 120, "w": 300 if has_chart else 620, "h": 360},
                    "visual": {"x": 340, "y": 130, "w": 300, "h": 300},
                },
                "chart_policy": {
                    "enabled": has_chart,
                    "placement": "right",
                    "max_charts": 2 if has_chart else 0,
                },
                "icon_chip": "KPI" if has_chart else ("SEC" if str(s.get("type", "")) == "section" else None),
                "decoration_variant": "side_card" if has_chart else "accent_line",
            }
        )
    return {
        "version": "1.0.0",
        "theme": {
            "palette": {
                "bg": "#F7F8FC",
                "surface": "#E8EEF9",
                "text": "#0F172A",
                "muted": "#475569",
                "accent": "#0F4C81",
            },
            "title_font_size": 30,
            "body_font_size": 16,
            "chart_body_font_size": 14,
            "heading_font_family": "Poppins",
            "body_font_family": "Lato",
        },
        "rules": {
            "max_bullets_default": 5,
            "max_bullets_with_chart": 3,
            "max_words_per_bullet_default": 14,
            "max_words_per_bullet_with_chart": 10,
            "prefer_templates": True,
        },
        "slides": rs_slides,
    }


def _validate_plan_minimal(plan: dict[str, Any]) -> list[str]:
    required = ["deck_intent", "facts", "sections", "slides_draft", "assumptions", "clarification_needed"]
    errors: list[str] = []
    for key in required:
        if key not in plan:
            errors.append(f"missing required plan field: {key}")
    if "slides_draft" in plan and not isinstance(plan.get("slides_draft"), list):
        errors.append("slides_draft must be an array")
    if "facts" in plan and not isinstance(plan.get("facts"), list):
        errors.append("facts must be an array")
    if "chart_candidates" in plan and not isinstance(plan.get("chart_candidates"), list):
        errors.append("chart_candidates must be an array")
    return errors


def _parse_source_page(source: str) -> int | None:
    m = re.search(r"#p(\d+)", source.lower())
    if not m:
        return None
    try:
        p = int(m.group(1))
        return p if p >= 1 else None
    except Exception:
        return None


def _file_path_from_source(source: str, input_files: list[str]) -> Path | None:
    m = re.search(r"file:([^#]+)", source)
    if not m:
        return None
    name = m.group(1).strip()
    for p in input_files:
        fp = Path(p)
        if fp.name == name:
            return fp
    return None


def _extract_chart_images(
    chart_candidates: list[dict[str, Any]],
    input_files: list[str],
    output_dir: Path | None,
) -> dict[str, str]:
    image_map: dict[str, str] = {}
    if output_dir is None or pdfium is None:
        return image_map

    charts_dir = output_dir / "chart_images"
    charts_dir.mkdir(parents=True, exist_ok=True)

    tool_path = Path(__file__).resolve().parent / "extract_pdf_figures.py"

    for c in chart_candidates:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("chart_id", "")).strip()
        source = str(c.get("source", "")).strip()
        if not cid or not source:
            continue
        page_num = _parse_source_page(source)
        src_path = _file_path_from_source(source, input_files)
        if page_num is None or src_path is None or src_path.suffix.lower() != ".pdf":
            continue
        # Preferred path: dedicated figure extractor tool (PyMuPDF backend).
        if tool_path.exists():
            cmd = [
                sys.executable,
                str(tool_path),
                "--pdf",
                str(src_path),
                "--output-dir",
                str(charts_dir),
                "--page",
                str(page_num),
                "--best-only",
                "--prefix",
                cid,
            ]
            proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
            if proc.returncode == 0:
                try:
                    out = json.loads(proc.stdout.strip())
                    figs = out.get("figures", []) if isinstance(out, dict) else []
                    if isinstance(figs, list) and figs:
                        p = figs[0].get("image_path")
                        if isinstance(p, str) and p:
                            image_map[cid] = p
                            continue
                except Exception:
                    pass
        try:
            doc = pdfium.PdfDocument(str(src_path))
            page_index = page_num - 1
            if page_index < 0 or page_index >= len(doc):
                continue
            page = doc[page_index]
            pil_image = page.render(scale=2.0).to_pil()
            pil_image = _smart_chart_crop(pil_image)
            out_path = charts_dir / f"{cid}.png"
            pil_image.save(str(out_path), format="PNG")
            image_map[cid] = str(out_path.resolve())
        except Exception:
            continue

    return image_map


def _smart_chart_crop(pil_image: Any) -> Any:
    if Image is None:
        return pil_image

    gray = pil_image.convert("L")
    w, h = gray.size
    if w < 200 or h < 200:
        return pil_image

    px = gray.load()
    ink_thr = 245

    row_counts: list[int] = [0] * h
    col_counts: list[int] = [0] * w
    for y in range(h):
        rc = 0
        for x in range(w):
            if px[x, y] < ink_thr:
                rc += 1
                col_counts[x] += 1
        row_counts[y] = rc

    row_gate = max(2, int(0.005 * w))
    col_gate = max(2, int(0.005 * h))

    ys = [i for i, c in enumerate(row_counts) if c > row_gate]
    xs = [i for i, c in enumerate(col_counts) if c > col_gate]
    if not ys or not xs:
        return pil_image.crop((int(0.08 * w), int(0.22 * h), int(0.92 * w), int(0.88 * h)))

    y0, y1 = ys[0], ys[-1]
    x0, x1 = xs[0], xs[-1]

    # Find dense row segments likely to contain figures/charts.
    dense_gate = max(4, int(0.02 * w))
    segments: list[tuple[int, int, int]] = []
    seg_start = None
    for y in range(y0, y1 + 1):
        if row_counts[y] >= dense_gate:
            if seg_start is None:
                seg_start = y
        else:
            if seg_start is not None:
                seg_end = y - 1
                seg_h = seg_end - seg_start + 1
                if seg_h >= int(0.08 * h):
                    area_score = seg_h * max(row_counts[seg_start:seg_end + 1])
                    segments.append((seg_start, seg_end, area_score))
                seg_start = None
    if seg_start is not None:
        seg_end = y1
        seg_h = seg_end - seg_start + 1
        if seg_h >= int(0.08 * h):
            area_score = seg_h * max(row_counts[seg_start:seg_end + 1])
            segments.append((seg_start, seg_end, area_score))

    if segments:
        seg_start, seg_end, _ = sorted(segments, key=lambda t: t[2], reverse=True)[0]
        # Column bounds within selected segment.
        seg_h = seg_end - seg_start + 1
        seg_col_gate = max(2, int(0.01 * seg_h))
        seg_cols: list[int] = []
        for x in range(x0, x1 + 1):
            c = 0
            for y in range(seg_start, seg_end + 1):
                if px[x, y] < ink_thr:
                    c += 1
            if c > seg_col_gate:
                seg_cols.append(x)
        if seg_cols:
            cx0, cx1 = seg_cols[0], seg_cols[-1]
            pad_x = int(0.02 * w)
            pad_y = int(0.02 * h)
            crop = (
                max(0, cx0 - pad_x),
                max(0, seg_start - pad_y),
                min(w, cx1 + pad_x),
                min(h, seg_end + pad_y),
            )
            c_w = crop[2] - crop[0]
            c_h = crop[3] - crop[1]
            area_ratio = (c_w * c_h) / float(w * h)
            if 0.18 <= area_ratio <= 0.9:
                if area_ratio > 0.62:
                    # Too large (likely almost full page): tighten around densest horizontal band.
                    peak_y = max(range(seg_start, seg_end + 1), key=lambda yy: row_counts[yy])
                    band_h = int(0.46 * h)
                    ny0 = max(0, peak_y - band_h // 2)
                    ny1 = min(h, ny0 + band_h)
                    if ny1 - ny0 < int(0.25 * h):
                        ny0 = max(0, int(0.30 * h))
                        ny1 = min(h, int(0.80 * h))
                    nx0 = max(0, cx0 - pad_x)
                    nx1 = min(w, cx1 + pad_x)
                    return pil_image.crop((nx0, ny0, nx1, ny1))
                return pil_image.crop(crop)

    # Fallback: content bbox with gentle trimming.
    pad_x = int(0.02 * w)
    pad_y = int(0.02 * h)
    fx0 = max(0, x0 - pad_x)
    fx1 = min(w, x1 + pad_x)
    fy0 = max(0, y0 + int(0.08 * h) - pad_y)
    fy1 = min(h, y1 + pad_y)
    if (fx1 - fx0) * (fy1 - fy0) > int(0.62 * w * h):
        peak_y = max(range(y0, y1 + 1), key=lambda yy: row_counts[yy])
        fy0 = max(0, peak_y - int(0.23 * h))
        fy1 = min(h, peak_y + int(0.23 * h))
        fx0 = max(0, int(0.08 * w))
        fx1 = min(w, int(0.92 * w))
    if fx1 - fx0 < int(0.4 * w) or fy1 - fy0 < int(0.2 * h):
        return pil_image.crop((int(0.08 * w), int(0.22 * h), int(0.92 * w), int(0.88 * h)))
    return pil_image.crop((fx0, fy0, fx1, fy1))


def _spec_from_plan(
    plan: dict[str, Any],
    user_prompt: str,
    input_files: list[str],
    output_dir: Path | None = None,
) -> dict[str, Any]:
    def _truncate_words(text: str, max_words: int = 12) -> str:
        words = str(text).split()
        if len(words) <= max_words:
            return str(text)
        return " ".join(words[:max_words]).rstrip(".,;:") + "..."

    deck_intent = plan.get("deck_intent", {}) if isinstance(plan.get("deck_intent"), dict) else {}
    slides_draft = plan.get("slides_draft", []) if isinstance(plan.get("slides_draft"), list) else []
    assumptions = plan.get("assumptions", []) if isinstance(plan.get("assumptions"), list) else []
    clarifications = plan.get("clarification_needed", []) if isinstance(plan.get("clarification_needed"), list) else []
    facts = plan.get("facts", []) if isinstance(plan.get("facts"), list) else []
    chart_candidates = plan.get("chart_candidates", []) if isinstance(plan.get("chart_candidates"), list) else []

    source_map: dict[str, str] = {}
    for f in facts:
        if isinstance(f, dict):
            fid = str(f.get("fact_id", "")).strip()
            src = str(f.get("source", "")).strip()
            if fid and src:
                source_map[fid] = src

    chart_image_map = _extract_chart_images(
        [c for c in chart_candidates if isinstance(c, dict)],
        input_files,
        output_dir,
    )

    chart_map: dict[str, dict[str, Any]] = {}
    assets: list[dict[str, Any]] = []
    for c in chart_candidates:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("chart_id", "")).strip()
        if not cid:
            continue
        chart_map[cid] = c
        source = str(c.get("source", "")).strip() or (f"file:{Path(input_files[0]).name}" if input_files else "file:unknown")
        local_img = chart_image_map.get(cid)
        assets.append(
            {
                "id": f"asset_chart_{cid}",
                "type": "image",
                "source": local_img or source,
                "status": "available" if local_img else "pending",
                "usage_rights": "user_provided",
                "alt_text": str(c.get("title", "Chart visual from source")),
                "meta": {
                    "chart_id": cid,
                    "inclusion_mode": str(c.get("inclusion_mode", "image")),
                    "type_guess": str(c.get("type_guess", "other")),
                    "local_image_path": local_img or "",
                },
            }
        )

    title = str(deck_intent.get("goal") or "Generated Presentation")
    audience = str(deck_intent.get("audience") or "general")
    tone = str(deck_intent.get("tone") or "professional")
    target = int(deck_intent.get("target_slide_count") or max(1, len(slides_draft) or 8))
    target = max(1, min(100, target))

    slides: list[dict[str, Any]] = []
    for i, draft in enumerate(slides_draft, start=1):
        d = draft if isinstance(draft, dict) else {}
        idx = int(d.get("index") or i)
        sid = f"s{idx:02d}"
        stype = str(d.get("recommended_type") or "content")
        if stype not in ["title", "section", "content", "comparison", "timeline", "data", "quote", "closing"]:
            stype = "content"
        layout = str(d.get("recommended_layout") or ("title_subtitle" if idx == 1 else "two_column"))
        purpose = str(d.get("purpose") or f"Slide {idx} purpose")
        primary = str(d.get("primary_message") or purpose)
        draft_content = d.get("draft_content", {}) if isinstance(d.get("draft_content"), dict) else {}
        title_text = str(draft_content.get("title") or primary)
        bullets = draft_content.get("bullets", [])
        if not isinstance(bullets, list):
            bullets = [str(bullets)]
        notes = str(draft_content.get("notes") or "")

        fact_ids = d.get("fact_ids", []) if isinstance(d.get("fact_ids"), list) else []
        chart_ids = d.get("chart_ids", []) if isinstance(d.get("chart_ids"), list) else []
        sources = [source_map[fid] for fid in fact_ids if isinstance(fid, str) and fid in source_map]
        sources.extend(
            [
                str(chart_map[cid].get("source", ""))
                for cid in chart_ids
                if isinstance(cid, str) and cid in chart_map and str(chart_map[cid].get("source", "")).strip()
            ]
        )
        # de-duplicate while preserving order
        seen: set[str] = set()
        sources = [s for s in sources if not (s in seen or seen.add(s))]
        if not sources:
            sources = [f"file:{Path(p).name}" for p in input_files]

        has_charts = len(chart_ids) > 0
        if has_charts:
            bullets = [_truncate_words(str(b), 11) for b in bullets[:3]]
        else:
            bullets = [_truncate_words(str(b), 14) for b in bullets[:5]]

        elements = [
            {
                "id": f"{sid}_e1",
                "type": "text",
                "role": "title" if stype == "title" else "heading",
                "content": title_text,
                "placement": {"zone": "top"},
            }
        ]
        if bullets:
            elements.append(
                {
                    "id": f"{sid}_e2",
                    "type": "text",
                    "role": "bullets",
                    "content": [str(b) for b in bullets[:6]],
                    "placement": {"zone": "main"},
                }
            )

        for pos, cid in enumerate(chart_ids):
            if not isinstance(cid, str) or cid not in chart_map:
                continue
            chart = chart_map[cid]
            chart_title = str(chart.get("title") or f"Chart {cid}")
            chart_insight = str(chart.get("insight") or "")
            elements.append(
                {
                    "id": f"{sid}_chart_{pos+1}",
                    "type": "chart",
                    "role": "supporting_chart",
                    "content": {
                        "chart_id": cid,
                        "asset_id": f"asset_chart_{cid}",
                        "title": chart_title,
                        "type_guess": str(chart.get("type_guess", "other")),
                        "inclusion_mode": str(chart.get("inclusion_mode", "image")),
                        "insight": chart_insight,
                        "source": str(chart.get("source", "")),
                    },
                    "placement": {"zone": "right" if pos == 0 else "main"},
                }
            )
            if chart_insight:
                elements.append(
                    {
                        "id": f"{sid}_chart_note_{pos+1}",
                        "type": "text",
                        "role": "chart_caption",
                        "content": f"{chart_title}: {chart_insight}",
                        "placement": {"zone": "bottom"},
                    }
                )

        slides.append(
            {
                "id": sid,
                "index": idx,
                "type": stype,
                "layout": layout,
                "objective": purpose,
                "narrative_role": "other",
                "visual_priority": "high" if has_charts else "medium",
                "text_density": "low" if has_charts else "medium",
                "layout_mode": "chart_right_text_left" if has_charts else "standard",
                "elements": elements,
                "speaker_notes": notes,
                "sources": sources,
                "qa_checks": ["no_overflow", "contrast_aa"],
            }
        )

    unresolved_questions = []
    for q in clarifications:
        if isinstance(q, dict) and q.get("question"):
            unresolved_questions.append(
                {
                    "id": f"uq_{uuid.uuid4().hex[:8]}",
                    "question": str(q.get("question")),
                    "impact": str(q.get("impact") or "medium"),
                    "default_used": str(q.get("default_if_unanswered") or ""),
                }
            )

    return {
        "version": "1.0.0",
        "request_id": f"req_{uuid.uuid4().hex[:12]}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "ready_for_render",
        "presentation": {
            "title": title,
            "subtitle": str(deck_intent.get("goal") or ""),
            "audience": audience,
            "tone": tone,
            "language": "en",
            "target_slide_count": target,
            "aspect_ratio": "16:9",
            "design_intent": {
                "mood": ["clear", "confident"],
                "visual_style": ["editorial", "data-forward"],
                "energy": "medium",
                "content_density": "balanced",
                "imagery_direction": "document-grounded visuals",
                "icon_style": "minimal outline",
                "animation_intent": "subtle",
            },
            "brand_constraints": {
                "must_use_logo": False,
                "logo_asset_id": None,
                "fixed_colors": [],
                "fixed_fonts": [],
                "forbidden_styles": ["low contrast", "template repetition"],
            },
            "style_rules": {
                "min_contrast_standard": "WCAG_AA",
                "max_font_families": 2,
                "max_colors_excluding_neutrals": 4,
                "allow_generated_theme_tokens": True,
                "avoid_template_repetition": True,
            },
            "theme_tokens": {
                "generated_for_this_deck": True,
                "generation_strategy": "derived from Agent 1A plan",
                "palette": None,
                "fonts": None,
                "rationale": "No strict brand lock in input plan",
            },
        },
        "global_constraints": {
            "must_mention": [],
            "must_not_mention": [],
            "forbidden_claims": [],
            "compliance_notes": [],
            "citation_mode": "footnote",
            "max_bullets_per_slide": 5,
            "max_words_per_bullet": 12,
        },
        "assets": assets,
        "slides": sorted(slides, key=lambda x: int(x.get("index", 0))),
        "assumptions": assumptions or ["Spec generated from Agent 1A plan due to Agent 1B schema mismatch."],
        "unresolved_questions": unresolved_questions,
        "render_hints": {
            "idempotency_key": f"idem_{uuid.uuid4().hex[:12]}",
            "on_overflow": "reduce_body_font_then_trim_text",
            "on_missing_asset": "replace_with_shape_placeholder",
            "on_api_transient": "retry_with_exponential_backoff",
            "max_retries_per_slide": 2,
        },
    }


def main() -> int:
    try:
        _load_env_file()
        payload = _read_input()
        user_prompt = str(payload.get("user_prompt", "Generate a concise deck"))
        input_files_raw = payload.get("input_files", [])
        if not isinstance(input_files_raw, list):
            input_files_raw = []
        input_files = [str(x) for x in input_files_raw]
        run_dir_raw = str(payload.get("run_dir", "")).strip()
        run_dir = Path(run_dir_raw) if run_dir_raw else None
        legacy_prompt = str(payload.get("system_prompt", "")).strip()
        prompt_1a = str(payload.get("system_prompt_agent1a", "")).strip() or legacy_prompt
        prompt_1b = str(payload.get("system_prompt_agent1b", "")).strip() or legacy_prompt
        prompt_1c = str(payload.get("system_prompt_agent1c", "")).strip() or legacy_prompt
        if not prompt_1a:
            raise ValueError("Missing Agent 1A prompt in payload")
        if not prompt_1b:
            raise ValueError("Missing Agent 1B prompt in payload")
        if not prompt_1c:
            raise ValueError("Missing Agent 1C prompt in payload")

        model_1a = os.environ.get("AGENT1A_MODEL", "gemini-2.5-flash")
        model_1b = os.environ.get("AGENT1B_MODEL", os.environ.get("AGENT1_MODEL", "gemini-2.5-pro"))
        model_1c = os.environ.get("AGENT1C_MODEL", model_1b)

        docs_context = _build_document_context(input_files)
        schema = _load_schema()
        render_schema = payload.get("render_spec_schema")
        if not isinstance(render_schema, dict):
            render_schema_path = Path(__file__).resolve().parents[1] / "render_spec.schema.json"
            render_schema = json.loads(render_schema_path.read_text(encoding="utf-8"))
        schema_help = _schema_summary()

        diagnostics: dict[str, Any] = {
            "agent1a_model": model_1a,
            "agent1b_model": model_1b,
            "agent1a_errors": [],
            "agent1b_errors": [],
            "agent1c_errors": [],
            "schema_errors": [],
        }

        # Agent 1A: extraction and draft planning
        plan_payload = _agent1a_payload(user_prompt, input_files, docs_context)
        raw_plan = _call_llm(prompt_1a, plan_payload, model_override=model_1a)
        plan_obj = _normalize_plan(_extract_json_obj(raw_plan))
        plan_errors = _validate_plan_minimal(plan_obj)
        if plan_errors:
            diagnostics["agent1a_errors"] = plan_errors
            raise RuntimeError("Agent 1A produced invalid plan structure")

        # Agent 1B: plan -> schema-valid slide_spec
        user_content = _agent1b_payload(user_prompt, plan_obj, schema_help)
        raw_out = _call_llm(prompt_1b, user_content, model_override=model_1b)
        obj = _extract_json_obj(raw_out)
        spec = _normalize_spec(obj)

        errors = _validate_slide_spec(schema, spec)
        diagnostics["schema_errors"] = errors

        # Agent 1B repair attempt with validation feedback
        if errors:
            user_content2 = _agent1b_payload(
                user_prompt,
                plan_obj,
                schema_help,
                fix_errors=errors,
            )
            raw_out2 = _call_llm(prompt_1b, user_content2, model_override=model_1b)
            obj2 = _extract_json_obj(raw_out2)
            spec2 = _normalize_spec(obj2)
            errors2 = _validate_slide_spec(schema, spec2)
            if not errors2:
                spec = spec2
                errors = []
            else:
                diagnostics["agent1b_errors"] = errors2
                errors = errors2

        if errors:
            plan_spec = _spec_from_plan(plan_obj, user_prompt, input_files, output_dir=run_dir)
            plan_spec_errors = _validate_slide_spec(schema, plan_spec)
            if not plan_spec_errors:
                spec = plan_spec
                errors = []
            else:
                diagnostics["plan_to_spec_errors"] = plan_spec_errors
                spec = _fallback_spec(user_prompt, input_files)
                fallback_errors = _validate_slide_spec(schema, spec)
                if fallback_errors:
                    raise RuntimeError("LLM, plan->spec, and fallback outputs failed schema validation")

        # Agent 1C: design composer -> render_spec
        render_payload = (
            "Create render_spec.json from this slide_spec and plan. Return JSON only.\n"
            f"slide_spec:\n{json.dumps(spec, ensure_ascii=True)}\n\n"
            f"plan.json:\n{json.dumps(plan_obj, ensure_ascii=True)}\n"
        )
        render_raw = _call_llm(prompt_1c, render_payload, model_override=model_1c)
        render_obj = _normalize_render_spec(_extract_json_obj(render_raw))
        render_errors = _validate_any_schema(render_schema, render_obj)
        if render_errors:
            diagnostics["agent1c_errors"] = render_errors
            render_obj = _fallback_render_spec(spec)
            render_fallback_errors = _validate_any_schema(render_schema, render_obj)
            if render_fallback_errors:
                diagnostics["agent1c_errors"] = diagnostics["agent1c_errors"] + render_fallback_errors
                raise RuntimeError("Agent 1C and fallback render_spec failed schema validation")

        out = {
            "slide_spec": spec,
            "agent1_plan": plan_obj,
            "render_spec": render_obj,
            "skills_used": REQUIRED_SKILLS,
            "agent1a_skills_used": AGENT1A_REQUIRED_SKILLS,
            "agent1b_skills_used": AGENT1B_REQUIRED_SKILLS,
            "agent1c_skills_used": AGENT1C_REQUIRED_SKILLS,
            "agent1_diagnostics": diagnostics,
        }
        print(json.dumps(out, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {
                    "slide_spec": None,
                    "skills_used": [],
                    "error": str(exc),
                },
                ensure_ascii=True,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
