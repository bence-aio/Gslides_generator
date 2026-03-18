#!/usr/bin/env python3
"""Orchestrate Agent 1 -> schema validation -> Agent 2 for slide generation.

This script is runtime-agnostic: you provide commands for Agent 1 and Agent 2.

Agent command contract:
- Agent receives JSON payload on stdin.
- Agent returns JSON on stdout.

Recommended response formats:
1) Planner (preferred):
   {
     "slide_spec": { ... },
     "skills_used": ["pdf", ...]
   }
   or direct slide spec JSON

2) Renderer:
   {
     "status": "success|partial_success|failed",
     "presentation_id": "...",
     "presentation_url": "https://docs.google.com/presentation/d/.../edit",
     "skills_used": ["gws-shared", "gws-slides", "gws-drive"],
     ...
   }
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

try:
    import jsonschema  # type: ignore
except Exception:  # pragma: no cover
    jsonschema = None


AGENT1_REQUIRED_SKILLS = [
    "pdf",
    "docx",
    "pptx",
    "content-strategy",
    "copywriting",
    "theme-factory",
    "presentation-design",
]

AGENT2_REQUIRED_SKILLS = [
    "gws-shared",
    "gws-slides",
    "gws-drive",
]


@dataclass
class OrchestratorConfig:
    root_dir: pathlib.Path
    runs_dir: pathlib.Path
    schema_path: pathlib.Path
    planner_prompt_path: pathlib.Path
    agent1a_prompt_path: pathlib.Path
    agent1b_prompt_path: pathlib.Path
    agent1c_prompt_path: pathlib.Path
    renderer_prompt_path: pathlib.Path
    render_schema_path: pathlib.Path
    user_prompt: str
    input_files: list[str]
    agent1_cmd: str
    agent2_cmd: str
    enforce_skill_usage: bool


def _read_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: pathlib.Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=True), encoding="utf-8")


def _assert_files_exist(paths: list[pathlib.Path]) -> None:
    missing = [str(p) for p in paths if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing required files: {missing}")


def _assert_skills_installed(required_skills: list[str]) -> None:
    base = pathlib.Path.home() / ".agents" / "skills"
    missing = [s for s in required_skills if not (base / s).exists()]
    if missing:
        raise RuntimeError(
            "Missing installed skills under ~/.agents/skills: "
            + ", ".join(missing)
        )


def _extract_json(stdout: str) -> Any:
    stdout = stdout.strip()
    if not stdout:
        raise ValueError("Agent returned empty stdout")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        start = stdout.find("{")
        end = stdout.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise ValueError("Agent stdout is not valid JSON")
        return json.loads(stdout[start : end + 1])


def _run_agent(cmd: str, payload: dict[str, Any]) -> dict[str, Any]:
    proc = subprocess.run(
        shlex.split(cmd),
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Agent command failed: {cmd}\n"
            f"exit={proc.returncode}\n"
            f"stderr={proc.stderr.strip()}\n"
            f"stdout={proc.stdout.strip()}"
        )
    parsed = _extract_json(proc.stdout)
    if not isinstance(parsed, dict):
        raise ValueError("Agent output JSON must be an object")
    return parsed


def _validate_slide_spec(schema: dict[str, Any], slide_spec: dict[str, Any]) -> list[str]:
    if jsonschema is None:
        raise RuntimeError(
            "jsonschema package is not installed. Install with: pip install jsonschema"
        )
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(slide_spec), key=lambda e: list(e.path))
    out: list[str] = []
    for err in errors:
        path = ".".join(str(x) for x in err.path) or "<root>"
        out.append(f"{path}: {err.message}")
    return out


def _ensure_skills_used(
    response_obj: dict[str, Any],
    required: list[str],
    stage: str,
    enforce: bool,
) -> list[str]:
    skills_used = response_obj.get("skills_used", [])
    if not isinstance(skills_used, list):
        skills_used = []
    skills_used_str = [str(s) for s in skills_used]
    missing = [s for s in required if s not in skills_used_str]
    if enforce and missing:
        raise RuntimeError(
            f"{stage}: required skills not confirmed as used: {missing}. "
            f"Agent returned skills_used={skills_used_str}"
        )
    return skills_used_str


def _build_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _load_prompt(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def orchestrate(cfg: OrchestratorConfig) -> dict[str, Any]:
    _assert_files_exist(
        [
            cfg.schema_path,
            cfg.planner_prompt_path,
            cfg.agent1a_prompt_path,
            cfg.agent1b_prompt_path,
            cfg.agent1c_prompt_path,
            cfg.renderer_prompt_path,
            cfg.render_schema_path,
        ]
    )
    _assert_skills_installed(AGENT1_REQUIRED_SKILLS + AGENT2_REQUIRED_SKILLS)

    run_id = _build_run_id()
    run_dir = cfg.runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    planner_prompt = _load_prompt(cfg.planner_prompt_path)
    agent1a_prompt = _load_prompt(cfg.agent1a_prompt_path)
    agent1b_prompt = _load_prompt(cfg.agent1b_prompt_path)
    agent1c_prompt = _load_prompt(cfg.agent1c_prompt_path)
    renderer_prompt = _load_prompt(cfg.renderer_prompt_path)
    schema = _read_json(cfg.schema_path)
    render_schema = _read_json(cfg.render_schema_path)

    planner_input = {
        "stage": "agent1_planner",
        "system_prompt": planner_prompt,
        "system_prompt_agent1a": agent1a_prompt,
        "system_prompt_agent1b": agent1b_prompt,
        "system_prompt_agent1c": agent1c_prompt,
        "render_spec_schema": render_schema,
        "required_skills": AGENT1_REQUIRED_SKILLS,
        "user_prompt": cfg.user_prompt,
        "input_files": cfg.input_files,
        "run_dir": str(run_dir),
        "output_format": "slide_spec_json",
    }
    _write_json(run_dir / "agent1_input.json", planner_input)

    planner_response = _run_agent(cfg.agent1_cmd, planner_input)
    _write_json(run_dir / "agent1_output_raw.json", planner_response)
    if isinstance(planner_response.get("agent1_plan"), dict):
        _write_json(run_dir / "agent1_plan.json", planner_response["agent1_plan"])
    if isinstance(planner_response.get("render_spec"), dict):
        _write_json(run_dir / "render_spec.json", planner_response["render_spec"])

    planner_skills = _ensure_skills_used(
        planner_response,
        AGENT1_REQUIRED_SKILLS,
        stage="Agent 1",
        enforce=cfg.enforce_skill_usage,
    )

    slide_spec = planner_response.get("slide_spec")
    if slide_spec is None:
        slide_spec = planner_response
    if not isinstance(slide_spec, dict):
        raise RuntimeError("Agent 1 output does not include a valid slide_spec object")

    validation_errors = _validate_slide_spec(schema, slide_spec)
    validation_report = {
        "valid": len(validation_errors) == 0,
        "errors": validation_errors,
    }
    _write_json(run_dir / "slide_spec.validation.json", validation_report)
    if validation_errors:
        _write_json(run_dir / "slide_spec.invalid.json", slide_spec)
        raise RuntimeError("Slide spec validation failed. See slide_spec.validation.json")

    _write_json(run_dir / "slide_spec.json", slide_spec)

    renderer_input = {
        "stage": "agent2_renderer",
        "system_prompt": renderer_prompt,
        "required_skills": AGENT2_REQUIRED_SKILLS,
        "slide_spec": slide_spec,
        "render_spec": planner_response.get("render_spec"),
    }
    _write_json(run_dir / "agent2_input.json", renderer_input)

    renderer_response = _run_agent(cfg.agent2_cmd, renderer_input)
    _write_json(run_dir / "agent2_output_raw.json", renderer_response)

    renderer_skills = _ensure_skills_used(
        renderer_response,
        AGENT2_REQUIRED_SKILLS,
        stage="Agent 2",
        enforce=cfg.enforce_skill_usage,
    )

    status = str(renderer_response.get("status", "unknown"))
    result = {
        "run_id": run_id,
        "status": status,
        "presentation_id": renderer_response.get("presentation_id"),
        "presentation_url": renderer_response.get("presentation_url"),
        "agent1_skills_used": planner_skills,
        "agent2_skills_used": renderer_skills,
        "run_dir": str(run_dir),
    }
    _write_json(run_dir / "result.json", result)
    return result


def parse_args() -> OrchestratorConfig:
    parser = argparse.ArgumentParser(description="Run slide generation orchestration")
    parser.add_argument("--user-prompt", required=True, help="User prompt for the deck")
    parser.add_argument(
        "--input-file",
        action="append",
        default=[],
        help="Path to an input document (repeatable)",
    )
    parser.add_argument(
        "--agent1-cmd",
        default=os.environ.get("AGENT1_CMD", ""),
        help="Planner command that reads JSON on stdin and writes JSON on stdout",
    )
    parser.add_argument(
        "--agent2-cmd",
        default=os.environ.get("AGENT2_CMD", "python pipeline/agent2_adapter.py"),
        help="Renderer command that reads JSON on stdin and writes JSON on stdout",
    )
    parser.add_argument(
        "--schema",
        default="slide_spec.schema.json",
        help="Path to slide_spec.schema.json",
    )
    parser.add_argument(
        "--planner-prompt",
        default="agent1_planner_prompt.md",
        help="Path to legacy Agent 1 prompt file",
    )
    parser.add_argument(
        "--agent1a-prompt",
        default="agent1a_extractor_prompt.md",
        help="Path to Agent 1A prompt file",
    )
    parser.add_argument(
        "--agent1b-prompt",
        default="agent1b_builder_prompt.md",
        help="Path to Agent 1B prompt file",
    )
    parser.add_argument(
        "--agent1c-prompt",
        default="agent1c_designer_prompt.md",
        help="Path to Agent 1C prompt file",
    )
    parser.add_argument(
        "--renderer-prompt",
        default="agent2_renderer_prompt.md",
        help="Path to Agent 2 prompt file",
    )
    parser.add_argument(
        "--render-schema",
        default="render_spec.schema.json",
        help="Path to render_spec.schema.json",
    )
    parser.add_argument(
        "--runs-dir",
        default="runs",
        help="Directory where run artifacts are stored",
    )
    parser.add_argument(
        "--no-enforce-skill-usage",
        action="store_true",
        help="Do not fail if agent does not explicitly report required skills_used",
    )

    args = parser.parse_args()
    if not args.agent1_cmd:
        parser.error("--agent1-cmd is required (or set AGENT1_CMD)")

    root = pathlib.Path.cwd()
    file_paths = [str(pathlib.Path(p).resolve()) for p in args.input_file]

    return OrchestratorConfig(
        root_dir=root,
        runs_dir=(root / args.runs_dir).resolve(),
        schema_path=(root / args.schema).resolve(),
        planner_prompt_path=(root / args.planner_prompt).resolve(),
        agent1a_prompt_path=(root / args.agent1a_prompt).resolve(),
        agent1b_prompt_path=(root / args.agent1b_prompt).resolve(),
        agent1c_prompt_path=(root / args.agent1c_prompt).resolve(),
        renderer_prompt_path=(root / args.renderer_prompt).resolve(),
        render_schema_path=(root / args.render_schema).resolve(),
        user_prompt=args.user_prompt,
        input_files=file_paths,
        agent1_cmd=args.agent1_cmd,
        agent2_cmd=args.agent2_cmd,
        enforce_skill_usage=not args.no_enforce_skill_usage,
    )


def main() -> int:
    try:
        cfg = parse_args()
        result = orchestrate(cfg)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
