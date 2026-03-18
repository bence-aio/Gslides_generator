#!/usr/bin/env python3
"""Agent 2 adapter.

Reads orchestration JSON from stdin and renders a Google Slides deck using gws CLI.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Any


REQUIRED_SKILLS = ["gws-shared", "gws-slides", "gws-drive"]


def _hex_to_rgb(hex_color: str) -> dict[str, float]:
    c = hex_color.strip().lstrip("#")
    if len(c) != 6:
        c = "1F2937"
    r = int(c[0:2], 16) / 255.0
    g = int(c[2:4], 16) / 255.0
    b = int(c[4:6], 16) / 255.0
    return {"red": r, "green": g, "blue": b}


def _pick_theme(slide_spec: dict[str, Any], render_spec: dict[str, Any] | None = None) -> dict[str, str]:
    presets = [
        {"bg": "F7F8FC", "surface": "E8EEF9", "text": "0F172A", "muted": "475569", "accent": "0F4C81", "heading_font_family": "Poppins", "body_font_family": "Lato"},
        {"bg": "FFF9F2", "surface": "FFE9D5", "text": "1F2937", "muted": "6B7280", "accent": "C2410C", "heading_font_family": "Merriweather", "body_font_family": "Source Sans 3"},
        {"bg": "F3FAF7", "surface": "D9F2E7", "text": "102A22", "muted": "4B635B", "accent": "0F766E", "heading_font_family": "Montserrat", "body_font_family": "Nunito Sans"},
    ]
    title = str(slide_spec.get("presentation", {}).get("title", "deck"))
    idx = abs(hash(title)) % len(presets)
    theme = presets[idx]

    if isinstance(render_spec, dict):
        rs_theme = render_spec.get("theme")
        if isinstance(rs_theme, dict):
            palette = rs_theme.get("palette")
            if isinstance(palette, dict):
                for k, tk in [("bg", "bg"), ("surface", "surface"), ("text", "text"), ("muted", "muted"), ("accent", "accent")]:
                    if isinstance(palette.get(tk), str):
                        theme[k] = str(palette[tk]).lstrip("#")
            if isinstance(rs_theme.get("heading_font_family"), str):
                theme["heading_font_family"] = str(rs_theme["heading_font_family"])
            if isinstance(rs_theme.get("body_font_family"), str):
                theme["body_font_family"] = str(rs_theme["body_font_family"])

    tokens = slide_spec.get("presentation", {}).get("theme_tokens")
    if isinstance(tokens, dict):
        palette = tokens.get("palette")
        if isinstance(palette, dict):
            if isinstance(palette.get("primary"), str):
                theme["accent"] = palette["primary"].lstrip("#")
            if isinstance(palette.get("bg"), str):
                theme["bg"] = palette["bg"].lstrip("#")
            if isinstance(palette.get("text"), str):
                theme["text"] = palette["text"].lstrip("#")
    return theme


def _render_spec_slide_map(render_spec: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(render_spec, dict):
        return out
    slides = render_spec.get("slides", [])
    if not isinstance(slides, list):
        return out
    for s in slides:
        if isinstance(s, dict):
            sid = str(s.get("slide_id", "")).strip()
            if sid:
                out[sid] = s
    return out


def _apply_text_budget(body_text: str, max_bullets: int, max_words_per_bullet: int) -> str:
    lines = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
    out: list[str] = []
    for ln in lines:
        if ln.startswith("-"):
            raw = ln[1:].strip()
        else:
            raw = ln
        words = raw.split()
        if len(words) > max_words_per_bullet:
            raw = " ".join(words[:max_words_per_bullet]).rstrip(".,;:") + "..."
        out.append(f"- {raw}")
        if len(out) >= max_bullets:
            break
    return "\n".join(out) if out else body_text


def _read_input() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("No stdin payload received")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Input payload must be a JSON object")
    return data


def _extract_json(stdout: str) -> dict[str, Any]:
    s = stdout.strip()
    try:
        parsed = json.loads(s)
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object")
        return parsed
    except Exception:
        m = re.search(r"\{[\s\S]*\}\s*$", s)
        if not m:
            raise ValueError(f"Could not parse JSON output: {s[:300]}")
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object")
        return parsed


def _run_gws(parts: list[str], *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> dict[str, Any]:
    cmd = ["npx", "@googleworkspace/cli"] + parts
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body)]

    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"gws command failed: {' '.join(cmd)}\n"
            f"exit={proc.returncode}\n"
            f"stderr={proc.stderr.strip()}\n"
            f"stdout={proc.stdout.strip()}"
        )
    return _extract_json(proc.stdout)


def _first_text(elements: list[dict[str, Any]]) -> str:
    for el in elements:
        if el.get("type") == "text":
            c = el.get("content")
            if isinstance(c, str) and c.strip():
                return c.strip()
            if isinstance(c, list):
                lines = [str(x) for x in c if str(x).strip()]
                if lines:
                    return "\n".join(lines)
    return ""


def _slide_texts(slide: dict[str, Any]) -> tuple[str, str]:
    title = ""
    body = ""
    for el in slide.get("elements", []):
        if not isinstance(el, dict):
            continue
        role = str(el.get("role", "")).lower()
        etype = str(el.get("type", "")).lower()
        content = el.get("content")
        txt = ""
        if etype == "text":
            if isinstance(content, str):
                txt = content
            elif isinstance(content, list):
                txt = "\n".join(f"- {str(x)}" for x in content)
            elif content is not None:
                txt = str(content)
        elif etype == "chart" and isinstance(content, dict):
            chart_title = str(content.get("title", "Chart"))
            insight = str(content.get("insight", "")).strip()
            source = str(content.get("source", "")).strip()
            txt = f"Chart: {chart_title}"
            if insight:
                txt += f"\n- Insight: {insight}"
            if source:
                txt += f"\n- Source: {source}"
        else:
            continue
        if not txt.strip():
            continue
        if any(k in role for k in ["title", "heading", "section"]):
            if not title:
                title = txt.strip()
            else:
                body += ("\n" if body else "") + txt.strip()
        else:
            body += ("\n" if body else "") + txt.strip()

    if not title:
        title = f"Slide {slide.get('index', '')}".strip()
    if not body:
        body = _first_text(slide.get("elements", []))
    return title, body


def _choose_predefined_layout(slide: dict[str, Any], has_chart: bool) -> str:
    stype = str(slide.get("type", "")).lower()
    if stype == "title":
        return "TITLE"
    if stype == "section":
        return "SECTION_HEADER"
    if stype == "closing":
        return "TITLE_AND_BODY"
    if has_chart:
        return "TITLE_AND_TWO_COLUMNS"
    return "TITLE_AND_BODY"


def _compress_body_for_visual(body_text: str) -> str:
    lines = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
    if not lines:
        return body_text
    bullets = [ln for ln in lines if ln.startswith("-")]
    if bullets:
        return "\n".join(bullets[:3])
    return "\n".join(lines[:4])


def _template_requests(
    slide_id: str,
    title_text: str,
    body_text: str,
    layout: str,
    has_chart: bool,
    theme: dict[str, str],
    title_font_size: int,
    body_font_size: int,
    heading_font_family: str,
    body_font_family: str,
    decoration_variant: str,
    icon_chip: str | None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    ids: dict[str, str] = {"title": f"{slide_id}_ph_title"}
    mappings: list[dict[str, Any]] = [
        {
            "layoutPlaceholder": {"type": "TITLE", "index": 0},
            "objectId": ids["title"],
        }
    ]

    has_body = layout not in {"TITLE", "SECTION_HEADER"}

    if layout == "TITLE_AND_TWO_COLUMNS":
        ids["left"] = f"{slide_id}_ph_left"
        ids["right"] = f"{slide_id}_ph_right"
        mappings.extend(
            [
                {
                    "layoutPlaceholder": {"type": "BODY", "index": 0},
                    "objectId": ids["left"],
                },
                {
                    "layoutPlaceholder": {"type": "BODY", "index": 1},
                    "objectId": ids["right"],
                },
            ]
        )
    elif has_body:
        ids["body"] = f"{slide_id}_ph_body"
        mappings.append(
            {
                "layoutPlaceholder": {"type": "BODY", "index": 0},
                "objectId": ids["body"],
            }
        )

    bg_id = f"{slide_id}_bg"
    accent_id = f"{slide_id}_accent"
    reqs: list[dict[str, Any]] = [
        {
            "createSlide": {
                "objectId": slide_id,
                "slideLayoutReference": {"predefinedLayout": layout},
                "placeholderIdMappings": mappings,
            }
        },
        {
            "createShape": {
                "objectId": bg_id,
                "shapeType": "RECTANGLE",
                "elementProperties": {
                    "pageObjectId": slide_id,
                    "size": {
                        "height": {"magnitude": 540, "unit": "PT"},
                        "width": {"magnitude": 960, "unit": "PT"},
                    },
                    "transform": {"scaleX": 1, "scaleY": 1, "translateX": 0, "translateY": 0, "unit": "PT"},
                },
            }
        },
        {
            "updateShapeProperties": {
                "objectId": bg_id,
                "shapeProperties": {
                    "shapeBackgroundFill": {
                        "solidFill": {
                            "color": {"rgbColor": _hex_to_rgb(theme["bg"])},
                            "alpha": 1,
                        }
                    }
                },
                "fields": "shapeBackgroundFill.solidFill.color,shapeBackgroundFill.solidFill.alpha",
            }
        },
        {
            "createShape": {
                "objectId": accent_id,
                "shapeType": "RECTANGLE",
                "elementProperties": {
                    "pageObjectId": slide_id,
                    "size": {
                        "height": {"magnitude": 12, "unit": "PT"},
                        "width": {"magnitude": 960, "unit": "PT"},
                    },
                    "transform": {"scaleX": 1, "scaleY": 1, "translateX": 0, "translateY": 0, "unit": "PT"},
                },
            }
        },
        {
            "updateShapeProperties": {
                "objectId": accent_id,
                "shapeProperties": {
                    "shapeBackgroundFill": {
                        "solidFill": {
                            "color": {"rgbColor": _hex_to_rgb(theme["accent"])},
                            "alpha": 1,
                        }
                    }
                },
                "fields": "shapeBackgroundFill.solidFill.color,shapeBackgroundFill.solidFill.alpha",
            }
        },
        {
            "updatePageElementsZOrder": {
                "slideObjectId": slide_id,
                "objectIds": [bg_id],
                "operation": "SEND_TO_BACK",
            }
        },
        {
            "insertText": {
                "objectId": ids["title"],
                "insertionIndex": 0,
                "text": title_text,
            }
        },
        {
            "updateTextStyle": {
                "objectId": ids["title"],
                "textRange": {"type": "ALL"},
                "style": {
                    "bold": True,
                    "fontSize": {"magnitude": title_font_size, "unit": "PT"},
                    "weightedFontFamily": {"fontFamily": heading_font_family},
                    "foregroundColor": {"opaqueColor": {"rgbColor": _hex_to_rgb(theme["text"])}}
                },
                "fields": "bold,fontSize,foregroundColor,weightedFontFamily",
            }
        },
    ]

    if decoration_variant == "corner_blob":
        reqs.extend(
            [
                {
                    "createShape": {
                        "objectId": f"{slide_id}_blob",
                        "shapeType": "ELLIPSE",
                        "elementProperties": {
                            "pageObjectId": slide_id,
                            "size": {
                                "height": {"magnitude": 120, "unit": "PT"},
                                "width": {"magnitude": 120, "unit": "PT"},
                            },
                            "transform": {"scaleX": 1, "scaleY": 1, "translateX": 820, "translateY": -20, "unit": "PT"},
                        },
                    }
                },
                {
                    "updateShapeProperties": {
                        "objectId": f"{slide_id}_blob",
                        "shapeProperties": {
                            "shapeBackgroundFill": {
                                "solidFill": {
                                    "color": {"rgbColor": _hex_to_rgb(theme["surface"])},
                                    "alpha": 0.8
                                }
                            }
                        },
                        "fields": "shapeBackgroundFill.solidFill.color,shapeBackgroundFill.solidFill.alpha"
                    }
                }
            ]
        )
    elif decoration_variant == "side_card":
        reqs.extend(
            [
                {
                    "createShape": {
                        "objectId": f"{slide_id}_side",
                        "shapeType": "ROUND_RECTANGLE",
                        "elementProperties": {
                            "pageObjectId": slide_id,
                            "size": {
                                "height": {"magnitude": 360, "unit": "PT"},
                                "width": {"magnitude": 305, "unit": "PT"},
                            },
                            "transform": {"scaleX": 1, "scaleY": 1, "translateX": 332, "translateY": 120, "unit": "PT"},
                        },
                    }
                },
                {
                    "updateShapeProperties": {
                        "objectId": f"{slide_id}_side",
                        "shapeProperties": {
                            "shapeBackgroundFill": {
                                "solidFill": {
                                    "color": {"rgbColor": _hex_to_rgb(theme["surface"])},
                                    "alpha": 0.7
                                }
                            }
                        },
                        "fields": "shapeBackgroundFill.solidFill.color,shapeBackgroundFill.solidFill.alpha"
                    }
                }
            ]
        )

    if icon_chip:
        chip_id = f"{slide_id}_chip"
        chip_text = f"{slide_id}_chip_text"
        reqs.extend(
            [
                {
                    "createShape": {
                        "objectId": chip_id,
                        "shapeType": "ROUND_RECTANGLE",
                        "elementProperties": {
                            "pageObjectId": slide_id,
                            "size": {
                                "height": {"magnitude": 24, "unit": "PT"},
                                "width": {"magnitude": 74, "unit": "PT"},
                            },
                            "transform": {"scaleX": 1, "scaleY": 1, "translateX": 850, "translateY": 24, "unit": "PT"},
                        },
                    }
                },
                {
                    "updateShapeProperties": {
                        "objectId": chip_id,
                        "shapeProperties": {
                            "shapeBackgroundFill": {
                                "solidFill": {
                                    "color": {"rgbColor": _hex_to_rgb(theme["accent"])},
                                    "alpha": 1
                                }
                            }
                        },
                        "fields": "shapeBackgroundFill.solidFill.color,shapeBackgroundFill.solidFill.alpha"
                    }
                },
                {
                    "createShape": {
                        "objectId": chip_text,
                        "shapeType": "TEXT_BOX",
                        "elementProperties": {
                            "pageObjectId": slide_id,
                            "size": {
                                "height": {"magnitude": 18, "unit": "PT"},
                                "width": {"magnitude": 70, "unit": "PT"},
                            },
                            "transform": {"scaleX": 1, "scaleY": 1, "translateX": 854, "translateY": 27, "unit": "PT"},
                        },
                    }
                },
                {"insertText": {"objectId": chip_text, "insertionIndex": 0, "text": icon_chip}},
                {
                    "updateTextStyle": {
                        "objectId": chip_text,
                        "textRange": {"type": "ALL"},
                        "style": {
                            "bold": True,
                            "fontSize": {"magnitude": 9, "unit": "PT"},
                            "weightedFontFamily": {"fontFamily": body_font_family},
                            "foregroundColor": {"opaqueColor": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}}
                        },
                        "fields": "bold,fontSize,foregroundColor,weightedFontFamily"
                    }
                }
            ]
        )

    if layout == "TITLE_AND_TWO_COLUMNS":
        left_text = _compress_body_for_visual(body_text)
        reqs.extend(
            [
                {
                    "insertText": {
                        "objectId": ids["left"],
                        "insertionIndex": 0,
                        "text": left_text or " ",
                    }
                },
                {
                    "updateTextStyle": {
                        "objectId": ids["left"],
                        "textRange": {"type": "ALL"},
                        "style": {
                            "fontSize": {"magnitude": body_font_size, "unit": "PT"},
                            "weightedFontFamily": {"fontFamily": body_font_family},
                            "foregroundColor": {"opaqueColor": {"rgbColor": _hex_to_rgb(theme["muted"])}}
                        },
                        "fields": "fontSize,foregroundColor,weightedFontFamily",
                    }
                },
            ]
        )
    elif has_body:
        reqs.extend(
            [
                {
                    "insertText": {
                        "objectId": ids["body"],
                        "insertionIndex": 0,
                        "text": body_text or " ",
                    }
                },
                {
                    "updateTextStyle": {
                        "objectId": ids["body"],
                        "textRange": {"type": "ALL"},
                        "style": {
                            "fontSize": {"magnitude": body_font_size, "unit": "PT"},
                            "weightedFontFamily": {"fontFamily": body_font_family},
                            "foregroundColor": {"opaqueColor": {"rgbColor": _hex_to_rgb(theme["muted"])}}
                        },
                        "fields": "fontSize,foregroundColor,weightedFontFamily",
                    }
                },
            ]
        )

    return reqs, ids


def _manual_requests(slide_id: str, title_text: str, body_text: str) -> list[dict[str, Any]]:
    title_box_id = f"{slide_id}_title"
    body_box_id = f"{slide_id}_body"
    return [
        {
            "createSlide": {
                "objectId": slide_id,
                "slideLayoutReference": {"predefinedLayout": "BLANK"},
            }
        },
        {
            "createShape": {
                "objectId": title_box_id,
                "shapeType": "TEXT_BOX",
                "elementProperties": {
                    "pageObjectId": slide_id,
                    "size": {
                        "height": {"magnitude": 70, "unit": "PT"},
                        "width": {"magnitude": 620, "unit": "PT"},
                    },
                    "transform": {"scaleX": 1, "scaleY": 1, "translateX": 50, "translateY": 32, "unit": "PT"},
                },
            }
        },
        {"insertText": {"objectId": title_box_id, "insertionIndex": 0, "text": title_text}},
        {
            "updateTextStyle": {
                "objectId": title_box_id,
                "textRange": {"type": "ALL"},
                "style": {"bold": True, "fontSize": {"magnitude": 30, "unit": "PT"}},
                "fields": "bold,fontSize",
            }
        },
        {
            "createShape": {
                "objectId": body_box_id,
                "shapeType": "TEXT_BOX",
                "elementProperties": {
                    "pageObjectId": slide_id,
                    "size": {
                        "height": {"magnitude": 360, "unit": "PT"},
                        "width": {"magnitude": 620, "unit": "PT"},
                    },
                    "transform": {"scaleX": 1, "scaleY": 1, "translateX": 50, "translateY": 120, "unit": "PT"},
                },
            }
        },
        {"insertText": {"objectId": body_box_id, "insertionIndex": 0, "text": body_text or " "}},
        {
            "updateTextStyle": {
                "objectId": body_box_id,
                "textRange": {"type": "ALL"},
                "style": {"fontSize": {"magnitude": 16, "unit": "PT"}},
                "fields": "fontSize",
            }
        },
    ]


def _render_slide(
    presentation_id: str,
    slide: dict[str, Any],
    asset_by_id: dict[str, dict[str, Any]],
    image_cache: dict[str, str],
    theme: dict[str, str],
    design: dict[str, Any] | None,
) -> dict[str, Any]:
    idx = int(slide.get("index", 1))
    slide_id = f"slide_{idx:03d}"

    title_text, body_text = _slide_texts(slide)

    chart_elements = [
        el
        for el in slide.get("elements", [])
        if isinstance(el, dict) and str(el.get("type", "")).lower() == "chart"
    ]
    has_chart = len(chart_elements) > 0
    if isinstance(design, dict):
        cp = design.get("chart_policy")
        if isinstance(cp, dict) and isinstance(cp.get("enabled"), bool):
            has_chart = bool(cp.get("enabled")) or has_chart
    layout_mode = str(slide.get("layout_mode", "")).lower()
    if isinstance(design, dict) and isinstance(design.get("layout_variant"), str):
        lv = str(design.get("layout_variant", "")).lower()
        if "chart_right" in lv:
            layout_mode = "chart_right_text_left"
        elif lv in {"two_columns", "body", "title", "section"}:
            layout_mode = lv
    has_chart = has_chart or ("chart" in layout_mode)

    if isinstance(design, dict):
        tb = design.get("text_budget")
        if isinstance(tb, dict):
            mb = int(tb.get("max_bullets", 3 if has_chart else 5))
            mw = int(tb.get("max_words_per_bullet", 10 if has_chart else 14))
            body_text = _apply_text_budget(body_text, mb, mw)

    layout = _choose_predefined_layout(slide, has_chart)
    title_font_size = int((design or {}).get("title_font_size", 30)) if isinstance(design, dict) else 30
    body_font_size = int((design or {}).get("body_font_size", 14 if has_chart else 16)) if isinstance(design, dict) else (14 if has_chart else 16)
    decoration_variant = str((design or {}).get("decoration_variant", "accent_line")) if isinstance(design, dict) else "accent_line"
    icon_chip = (design or {}).get("icon_chip") if isinstance(design, dict) else None

    requests, _ = _template_requests(
        slide_id,
        title_text,
        body_text,
        layout,
        has_chart,
        theme,
        title_font_size,
        body_font_size,
        str(theme.get("heading_font_family", "Poppins")),
        str(theme.get("body_font_family", "Lato")),
        decoration_variant,
        str(icon_chip) if icon_chip is not None else None,
    )

    valid_chart_elements: list[dict[str, Any]] = []
    for el in chart_elements:
        content = el.get("content", {}) if isinstance(el.get("content"), dict) else {}
        asset_id = str(content.get("asset_id", "")).strip()
        asset = asset_by_id.get(asset_id) if asset_id else None
        local_source = str(asset.get("source", "")).strip() if isinstance(asset, dict) else ""
        if local_source and os.path.isfile(local_source):
            valid_chart_elements.append(el)

    total_charts = max(1, len(valid_chart_elements))
    gap = 12
    min_h = 90
    available_h = 330
    chart_h = max(min_h, int((available_h - gap * max(0, total_charts - 1)) / total_charts))

    chart_requests: list[dict[str, Any]] = []
    chart_idx = 0
    for el in valid_chart_elements:
        content = el.get("content", {}) if isinstance(el.get("content"), dict) else {}
        asset_id = str(content.get("asset_id", "")).strip()
        asset = asset_by_id.get(asset_id)
        local_source = str(asset.get("source", "")).strip() if isinstance(asset, dict) else ""
        if not local_source:
            continue

        source_uri = _upload_local_image_to_drive(local_source, image_cache)
        chart_idx += 1
        chart_y = 130 + ((chart_idx - 1) * (chart_h + gap))
        chart_requests.append(
            {
                "createImage": {
                    "objectId": f"{slide_id}_img_{chart_idx}",
                    "url": source_uri,
                    "elementProperties": {
                        "pageObjectId": slide_id,
                        "size": {
                            "height": {"magnitude": chart_h, "unit": "PT"},
                            "width": {"magnitude": 300, "unit": "PT"},
                        },
                        "transform": {
                            "scaleX": 1,
                            "scaleY": 1,
                            "translateX": 340,
                            "translateY": chart_y,
                            "unit": "PT",
                        },
                    },
                }
            }
        )

    try:
        _run_gws(
            ["slides", "presentations", "batchUpdate"],
            params={"presentationId": presentation_id},
            body={"requests": requests + chart_requests},
        )
    except Exception:
        fallback = _manual_requests(slide_id, title_text, body_text)
        _run_gws(
            ["slides", "presentations", "batchUpdate"],
            params={"presentationId": presentation_id},
            body={"requests": fallback + chart_requests},
        )
    return {"slide_id": slide.get("id"), "index": idx, "status": "success"}


def _presentation_url(presentation_id: str) -> str:
    return f"https://docs.google.com/presentation/d/{presentation_id}/edit"


def _upload_local_image_to_drive(local_path: str, image_cache: dict[str, str]) -> str:
    abs_path = os.path.abspath(local_path)
    if abs_path in image_cache:
        return image_cache[abs_path]

    name = os.path.basename(abs_path)
    cmd = [
        "npx",
        "@googleworkspace/cli",
        "drive",
        "files",
        "create",
        "--params",
        json.dumps({"fields": "id"}),
        "--json",
        json.dumps({"name": name, "mimeType": "image/png"}),
        "--upload",
        abs_path,
        "--upload-content-type",
        "image/png",
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"drive upload failed for {abs_path}: {proc.stderr.strip()} {proc.stdout.strip()}"
        )
    uploaded = _extract_json(proc.stdout)
    file_id = str(uploaded.get("id", ""))
    if not file_id:
        raise RuntimeError(f"drive upload did not return file id for {abs_path}")

    _run_gws(
        ["drive", "permissions", "create"],
        params={"fileId": file_id},
        body={"role": "reader", "type": "anyone"},
    )
    url = f"https://drive.google.com/uc?id={file_id}"
    image_cache[abs_path] = url
    return url


def main() -> int:
    try:
        payload = _read_input()
        slide_spec = payload.get("slide_spec")
        if not isinstance(slide_spec, dict):
            raise ValueError("Missing slide_spec object")

        title = str(slide_spec.get("presentation", {}).get("title", "Generated Presentation"))
        template_id = os.environ.get("AGENT2_TEMPLATE_PRESENTATION_ID", "").strip()
        create: dict[str, Any]
        if template_id:
            copied = _run_gws(
                ["drive", "files", "copy"],
                params={"fileId": template_id, "fields": "id,name"},
                body={"name": title},
            )
            presentation_id = str(copied.get("id", ""))
            if not presentation_id:
                raise RuntimeError("Template copy did not return file id")
            create = _run_gws(
                ["slides", "presentations", "get"],
                params={"presentationId": presentation_id},
            )
        else:
            create = _run_gws(
                ["slides", "presentations", "create"],
                body={"title": title},
            )
            presentation_id = str(create.get("presentationId", ""))
        if not presentation_id:
            raise RuntimeError("Slides create did not return presentationId")

        slides = slide_spec.get("slides", [])
        if not isinstance(slides, list):
            slides = []

        assets = slide_spec.get("assets", [])
        asset_by_id: dict[str, dict[str, Any]] = {}
        if isinstance(assets, list):
            for a in assets:
                if isinstance(a, dict):
                    aid = str(a.get("id", "")).strip()
                    if aid:
                        asset_by_id[aid] = a
        image_cache: dict[str, str] = {}
        render_spec = payload.get("render_spec") if isinstance(payload.get("render_spec"), dict) else None
        design_by_slide = _render_spec_slide_map(render_spec)
        theme = _pick_theme(slide_spec, render_spec)

        # Remove existing slides (default slide or template starter slides) before rendering.
        existing_slide_ids: list[str] = []
        top_slides = create.get("slides")
        if isinstance(top_slides, list):
            for s in top_slides:
                if isinstance(s, dict) and s.get("objectId"):
                    existing_slide_ids.append(str(s.get("objectId")))

        if existing_slide_ids:
            _run_gws(
                ["slides", "presentations", "batchUpdate"],
                params={"presentationId": presentation_id},
                body={"requests": [{"deleteObject": {"objectId": sid}} for sid in existing_slide_ids]},
            )

        results: list[dict[str, Any]] = []
        warnings: list[str] = []
        errors: list[str] = []
        retries_used = 0

        ordered = sorted(
            [s for s in slides if isinstance(s, dict)],
            key=lambda x: int(x.get("index", 0)),
        )

        for slide in ordered:
            try:
                slide_id = str(slide.get("id", ""))
                design = design_by_slide.get(slide_id)
                results.append(_render_slide(presentation_id, slide, asset_by_id, image_cache, theme, design))
            except Exception as exc:
                errors.append(f"slide {slide.get('id', 'unknown')}: {exc}")
                results.append(
                    {
                        "slide_id": slide.get("id"),
                        "index": slide.get("index"),
                        "status": "failed",
                        "error_type": "api_or_layout",
                        "error": str(exc),
                    }
                )

        ok = sum(1 for r in results if r.get("status") == "success")
        failed = len(results) - ok
        status = "success" if failed == 0 else "partial_success"

        out = {
            "status": status,
            "presentation_id": presentation_id,
            "presentation_url": _presentation_url(presentation_id),
            "skills_used": REQUIRED_SKILLS,
            "render_summary": {
                "total_slides": len(results),
                "succeeded": ok,
                "failed": failed,
                "retries_used": retries_used,
            },
            "slide_results": results,
            "warnings": warnings,
            "errors": errors,
            "applied_fallbacks": [],
        }
        print(json.dumps(out, ensure_ascii=True))
        return 0
    except Exception as exc:
        out = {
            "status": "failed",
            "presentation_id": None,
            "presentation_url": None,
            "skills_used": REQUIRED_SKILLS,
            "render_summary": {
                "total_slides": 0,
                "succeeded": 0,
                "failed": 0,
                "retries_used": 0,
            },
            "slide_results": [],
            "warnings": [],
            "errors": [str(exc)],
            "applied_fallbacks": [],
        }
        print(json.dumps(out, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
