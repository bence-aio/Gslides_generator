#!/usr/bin/env python3
"""Extract likely figure/chart regions from PDF pages.

Primary backend: PyMuPDF (fitz)
Design goal: return chart-like figure crops, avoid paragraph blocks.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import fitz  # type: ignore
except Exception as exc:  # pragma: no cover
    raise SystemExit(
        "PyMuPDF is required for extract_pdf_figures.py. Install with: pip install pymupdf"
    ) from exc


@dataclass
class Candidate:
    page: int
    bbox: tuple[float, float, float, float]
    score: float
    kind: str


def _rect_area(r: fitz.Rect) -> float:
    return max(0.0, r.width) * max(0.0, r.height)


def _intersection_area(a: fitz.Rect, b: fitz.Rect) -> float:
    i = a & b
    if i.is_empty:
        return 0.0
    return _rect_area(i)


def _word_stats(page: fitz.Page, rect: fitz.Rect) -> dict[str, float]:
    words = page.get_text("words", clip=rect)
    if not words:
        return {"word_count": 0.0, "digit_ratio": 0.0, "avg_word_len": 0.0}
    tokens = [str(w[4]) for w in words if len(w) > 4]
    if not tokens:
        return {"word_count": 0.0, "digit_ratio": 0.0, "avg_word_len": 0.0}
    digit_chars = sum(ch.isdigit() for t in tokens for ch in t)
    total_chars = sum(len(t) for t in tokens)
    avg_len = total_chars / max(1, len(tokens))
    return {
        "word_count": float(len(tokens)),
        "digit_ratio": float(digit_chars) / max(1.0, float(total_chars)),
        "avg_word_len": float(avg_len),
    }


def _text_block_overlap(page: fitz.Page, rect: fitz.Rect) -> float:
    blocks = page.get_text("blocks")
    rect_area = _rect_area(rect)
    if rect_area <= 0:
        return 1.0
    overlap = 0.0
    for b in blocks:
        if len(b) < 4:
            continue
        br = fitz.Rect(float(b[0]), float(b[1]), float(b[2]), float(b[3]))
        overlap += _intersection_area(rect, br)
    return min(1.0, overlap / rect_area)


def _normalize_rect(rect: fitz.Rect, page_rect: fitz.Rect) -> fitz.Rect:
    x0 = max(page_rect.x0, rect.x0)
    y0 = max(page_rect.y0, rect.y0)
    x1 = min(page_rect.x1, rect.x1)
    y1 = min(page_rect.y1, rect.y1)
    return fitz.Rect(x0, y0, x1, y1)


def _candidate_score(page: fitz.Page, rect: fitz.Rect, kind: str) -> float:
    page_area = _rect_area(page.rect)
    area_ratio = _rect_area(rect) / max(1.0, page_area)
    if area_ratio < 0.04 or area_ratio > 0.80:
        return -1.0

    text_overlap = _text_block_overlap(page, rect)
    stats = _word_stats(page, rect)
    word_count = stats["word_count"]
    digit_ratio = stats["digit_ratio"]

    # Chart-like heuristic:
    # - medium area
    # - not mostly paragraph text
    # - some numeric density is good
    score = 0.0
    score += 0.30 if 0.10 <= area_ratio <= 0.55 else 0.15
    score += 0.25 if text_overlap < 0.65 else -0.20
    score += 0.25 if digit_ratio >= 0.07 else 0.05
    score += 0.10 if 8 <= word_count <= 220 else -0.05
    score += 0.08 if kind == "image" else 0.05

    # Paragraph rejection: many words but very low numeric ratio.
    if word_count > 180 and digit_ratio < 0.03:
        score -= 0.35

    return score


def _merge_close_rects(rects: list[fitz.Rect], page_rect: fitz.Rect) -> list[fitz.Rect]:
    if not rects:
        return []
    out: list[fitz.Rect] = []
    for r in rects:
        merged = False
        for i, ex in enumerate(out):
            expand = fitz.Rect(ex.x0 - 12, ex.y0 - 12, ex.x1 + 12, ex.y1 + 12)
            if not (expand & r).is_empty:
                out[i] = fitz.Rect(
                    min(ex.x0, r.x0),
                    min(ex.y0, r.y0),
                    max(ex.x1, r.x1),
                    max(ex.y1, r.y1),
                )
                merged = True
                break
        if not merged:
            out.append(r)
    return [_normalize_rect(r, page_rect) for r in out]


def _collect_candidates(page: fitz.Page, page_num: int) -> list[Candidate]:
    rects: list[tuple[fitz.Rect, str]] = []

    # Raster images
    try:
        for info in page.get_image_info(xrefs=True):
            bbox = info.get("bbox")
            if bbox:
                rects.append((fitz.Rect(bbox), "image"))
    except Exception:
        pass

    # Vector drawing regions (often charts)
    try:
        drawings = page.get_drawings()
        draw_rects = [fitz.Rect(d["rect"]) for d in drawings if d.get("rect")]
        for r in _merge_close_rects(draw_rects, page.rect):
            rects.append((r, "vector"))
    except Exception:
        pass

    # De-duplicate near-identical rectangles
    uniq: list[tuple[fitz.Rect, str]] = []
    for r, kind in rects:
        dup = False
        for er, _ in uniq:
            if _intersection_area(r, er) / max(1.0, min(_rect_area(r), _rect_area(er))) > 0.92:
                dup = True
                break
        if not dup:
            uniq.append((r, kind))

    candidates: list[Candidate] = []
    for r, kind in uniq:
        nr = _normalize_rect(r, page.rect)
        s = _candidate_score(page, nr, kind)
        if s >= 0.20:
            candidates.append(Candidate(page=page_num, bbox=(nr.x0, nr.y0, nr.x1, nr.y1), score=s, kind=kind))

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def _render_crop(page: fitz.Page, bbox: tuple[float, float, float, float], out_path: Path) -> None:
    rect = fitz.Rect(*bbox)
    pix = page.get_pixmap(matrix=fitz.Matrix(2.2, 2.2), clip=rect, alpha=False)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pix.save(str(out_path))


def run(pdf_path: Path, output_dir: Path, pages: list[int], best_only: bool, prefix: str) -> dict[str, Any]:
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    doc = fitz.open(str(pdf_path))
    results: list[dict[str, Any]] = []

    requested = pages or list(range(1, len(doc) + 1))
    for p in requested:
        idx = p - 1
        if idx < 0 or idx >= len(doc):
            continue
        page = doc[idx]
        candidates = _collect_candidates(page, p)
        if best_only and candidates:
            candidates = [candidates[0]]

        for i, c in enumerate(candidates, start=1):
            name = f"{prefix}_p{p}_{i}.png"
            out_path = output_dir / name
            _render_crop(page, c.bbox, out_path)
            results.append(
                {
                    "page": p,
                    "bbox": [round(v, 2) for v in c.bbox],
                    "score": round(c.score, 4),
                    "kind": c.kind,
                    "image_path": str(out_path.resolve()),
                }
            )

    return {"pdf": str(pdf_path.resolve()), "figures": results}


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract likely figure regions from PDF")
    parser.add_argument("--pdf", required=True, help="Absolute path to PDF")
    parser.add_argument("--output-dir", required=True, help="Directory for extracted images")
    parser.add_argument("--page", action="append", type=int, default=[], help="1-based page number (repeatable)")
    parser.add_argument("--best-only", action="store_true", help="Export only best candidate per page")
    parser.add_argument("--prefix", default="figure", help="Output filename prefix")
    args = parser.parse_args()

    try:
        payload = run(
            pdf_path=Path(args.pdf),
            output_dir=Path(args.output_dir),
            pages=list(args.page),
            best_only=args.best_only,
            prefix=args.prefix,
        )
        print(json.dumps(payload, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(json.dumps({"figures": [], "error": str(exc)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
