"""Finds what in a shot's prompt Alibaba's content filter refuses, before paying for videos.

It sends the prompt text to the prompt-writing AI (Qwen on Model Studio), whose input goes
through a similar Alibaba content filter, asking for a one-token reply, so each check costs
a tiny fraction of a cent. When the whole prompt is refused, it checks each line, each
character and each sentence of the action separately to point at the part to reword.
This filter is close to Wan's but not identical, so treat the result as a strong hint.
"""

from __future__ import annotations

import re

import requests

from .director import llm_target


def _filter_target(project: Project) -> tuple[str, str, str]:
    """Qwen on Model Studio, whose input goes through a filter close to Wan's, even when another writing
    AI (Claude, Gemini, OpenAI) writes the prompts: only Alibaba's filter can say what Alibaba refuses."""
    from . import ai

    if ai.llm_settings()["provider"] != "alibaba":
        return ai.qwen_target()
    return llm_target(project)
from .project import Project, ProjectError, Shot
from .prompts import build_prompt, build_request, resolve_mode
from .render import is_content_refusal


def refused(project: Project, text: str) -> bool:
    url, key, model = _filter_target(project)
    try:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "max_tokens": 1,
                  "messages": [{"role": "user", "content": "Reply with OK.\n\n" + text}]},
            timeout=120,
        )
    except requests.RequestException as e:
        raise ProjectError(f"couldn't reach the prompt-writing AI: {e}") from e
    if r.status_code < 400:
        return False
    if is_content_refusal(r.text):
        return True
    raise ProjectError(f"the prompt-writing AI returned HTTP {r.status_code}: {r.text[:300]}")


def parts(prompt: str) -> list[str]:
    """The prompt split into the pieces worth testing on their own."""
    out = []
    for line in prompt.splitlines():
        if line.startswith("Characters: "):
            out += [c.strip() for c in line[len("Characters: "):].split(" | ")]
        elif line.startswith(("Action: ", "Sound: ")):
            out += [s.strip() for s in re.split(r"(?<=[.!?])\s+", line) if s.strip()]
        elif line.strip():
            out.append(line.strip())
    return out


def check_shot(project: Project, shot: Shot, pass_name: str = "draft") -> list[str] | None:
    """None if the prompt passes, else the parts that are refused on their own
    (empty if only the combination is refused)."""
    if resolve_mode(project, shot) == "chain":
        prompt = build_prompt(project, shot, "chain", [])  # only the text matters here
    else:
        prompt = build_request(project, shot, pass_name, 1).prompt
    if not refused(project, prompt):
        return None
    return [p for p in parts(prompt) if refused(project, p)]
