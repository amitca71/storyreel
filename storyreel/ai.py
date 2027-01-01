"""The writing AI and the picture AI, for the app and the command line.

The writing AI is any OpenAI-compatible chat endpoint: by default Qwen on your own
Alibaba Model Studio account (the same key and workspace as Wan), or OpenAI. The
picture AI is Wan text-to-image on Model Studio; it draws suggested reference pictures
for characters and places, in the series' style and on a plain background.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import requests

from .project import ProjectError, load_dotenv, user_env_file

LLM_PROVIDERS = {"alibaba": "Qwen on your Alibaba Model Studio account", "anthropic": "Claude (Anthropic)",
                 "google": "Gemini (Google)", "openai": "OpenAI"}
LLM_MODELS = {"alibaba": ["qwen3.8-max", "qwen-plus", "qwen-flash"],
              "anthropic": ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"],
              "google": ["gemini-3.8-flash", "gemini-4-argon"],
              "openai": ["gpt-4.1-mini", "gpt-4.1"]}
# The OpenAI-compatible chat endpoint and key of each writing AI other than Qwen (which uses Model Studio).
LLM_ENDPOINTS = {"anthropic": ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", "Anthropic (Claude Console)"),
                 "google": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY", "Gemini"),
                 "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY", "OpenAI")}
LLM_KEYS = {provider: env for provider, (_, env, _) in LLM_ENDPOINTS.items()}
IMAGE_MODEL = "wan2.6-t2i"  # from text alone
STYLE_IMAGE_MODEL = "wan2.6-image"  # also takes 1-4 pictures, here to match the series' style
# What suggested pictures must not be: given as a negative prompt, since "no X" in a prompt tends to bring X.
PICTURE_NEGATIVE = ("photograph, photorealistic, 3D render, CGI, anime, manga, chibi, cartoon mascot, "
                    "text, letters, watermark, logo, frame, border, other people, crowd, background scenery, furniture")
IMAGE_PRICE_USD = 0.03  # per picture, Model Studio list price (Frankfurt/US ~0.029, Singapore 0.03)
REALISTIC = re.compile(r"(?i)\b(realistic|photo-?real|photograph\w*|live[- ]action|film look|cinematic photo)")


DRAWN = re.compile(r"(?i)(hand-?drawn|\b2d\b|animat|illustrat|cartoon|watercolou?r|\bink\b|storybook|"
                   r"painterly|anime|comic|no photo-?realism|not realistic)")


def is_realistic(style: str) -> bool:
    """A style meant to look like a photo or a live-action film. A drawn style stays drawn even when it
    mentions realistic proportions or reference ("traced from realistic reference")."""
    return bool(REALISTIC.search(style or "")) and not DRAWN.search(style or "")


def picture_negative(style: str) -> str:
    """What a suggested picture must not be: for a realistic style, a photo look is what's wanted."""
    if is_realistic(style):
        return PICTURE_NEGATIVE.replace("photograph, photorealistic, ", "").replace("3D render, CGI, ", "")
    return PICTURE_NEGATIVE


EDIT_LEAD = ("Edit this picture: {change} Keep everything else exactly as it is: the same place, objects, "
             "people who stay, light, colours, camera angle, framing and look. Change nothing else.")


def _env(name: str, default: str = "") -> str:
    load_dotenv(user_env_file())  # settings saved on this computer, if not already in the environment
    return (os.environ.get(name) or default).strip()


def alibaba_base() -> str:
    workspace, region = _env("WAN_WORKSPACE_ID"), _env("WAN_REGION", "ap-southeast-1")
    if not workspace:
        raise ProjectError("no Model Studio workspace ID yet: save it in Settings (or run `storyreel setup`)")
    return f"https://{workspace}.{region}.maas.aliyuncs.com"


# -- the writing AI ---------------------------------------------------------------
def llm_settings() -> dict:
    """The writing AI chosen on this computer (Settings in the app), with its defaults."""
    provider = _env("STORYREEL_LLM_PROVIDER", "alibaba")
    if provider not in LLM_PROVIDERS:
        provider = "alibaba"
    model = _env("STORYREEL_LLM_MODEL") or LLM_MODELS[provider][0]
    return {"provider": provider, "model": model}


def llm_target() -> tuple[str, str, str]:
    """(chat completions URL, API key, model) from this computer's settings."""
    s = llm_settings()
    if s["provider"] in LLM_ENDPOINTS:
        base, env, label = LLM_ENDPOINTS[s["provider"]]
        key = _env(env)
        if not key:
            raise ProjectError(f"no {label} API key yet: save it in Settings")
        if s["provider"] == "openai":
            base = _env("OPENAI_BASE_URL", base)
        return base.rstrip("/") + "/chat/completions", key, s["model"]
    return qwen_target(s["model"])


def qwen_target(model: str = "") -> tuple[str, str, str]:
    """Qwen on the Model Studio account: its input goes through the same content filter as Wan's, which
    is why `storyreel check` always asks it, whichever writing AI is chosen."""
    key = _env("DASHSCOPE_API_KEY")
    if not key:
        raise ProjectError("no Model Studio API key yet: save it in Settings (or run `storyreel setup`)")
    return alibaba_base() + "/compatible-mode/v1/chat/completions", key, model or LLM_MODELS["alibaba"][0]


def _with_limits(url: str, body: dict) -> dict:
    """Claude wants a reply length; the other services choose one themselves."""
    if "api.anthropic.com" in url and "max_tokens" not in body:
        body["max_tokens"] = 16000
    return body


def chat(system: str, user: str, target: tuple[str, str, str] | None = None, timeout: int = 300) -> str:
    url, key, model = target or llm_target()
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                          json=_with_limits(url, {"model": model, "messages": [{"role": "system", "content": system},
                                                                               {"role": "user", "content": user}]}))
    except requests.RequestException as e:
        raise ProjectError(f"couldn't reach the writing AI: {e}") from e
    if r.status_code >= 400:
        raise ProjectError(f"the writing AI refused the request: HTTP {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"]


def chat_messages(messages: list[dict], tools: list[dict] | None = None,
                  target: tuple[str, str, str] | None = None, timeout: int = 300) -> dict:
    """One turn of a conversation, with tools the model may call: returns the reply message
    ({"content": ..., "tool_calls": [...]}) as the OpenAI-compatible API gives it."""
    url, key, model = target or llm_target()
    body = {"model": model, "messages": messages}
    if tools:
        body["tools"] = tools
    try:
        r = requests.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                          json=_with_limits(url, body))
    except requests.RequestException as e:
        raise ProjectError(f"couldn't reach the writing AI: {e}") from e
    if r.status_code >= 400:
        raise ProjectError(f"the writing AI refused the request: HTTP {r.status_code}: {r.text[:300]}")
    return r.json()["choices"][0]["message"]


# Vision models to try, in order: not every Model Studio region has every model (Frankfurt has
# qwen3-vl-plus but not qwen-vl-max), so the first one the account has is used, and remembered.
VISION_MODELS = {"alibaba": ["qwen3-vl-plus", "qwen3-vl-flash", "qwen-vl-max", "qwen-vl-plus"],
                 "anthropic": [], "google": [], "openai": ["gpt-4.1-mini", "gpt-4.1"]}  # Claude, Gemini: the chosen model sees
_vision_found: dict[str, str] = {}


def _missing_model(r) -> bool:
    text = (r.text or "").lower()
    return r.status_code in (400, 404) and any(w in text for w in (
        "model_not_found", "model not found", "model not exist", "does not exist", "not support", "invalid model"))


def describe_image(path: Path, question: str, timeout: int = 120) -> str:
    """What a picture shows, from a vision model on the writing AI's account: STORYREEL_VISION_MODEL if
    set, else the first of VISION_MODELS that the account and region have."""
    import base64
    import mimetypes

    url, key, model_chosen = llm_target()
    provider = llm_settings()["provider"]
    chosen = _env("STORYREEL_VISION_MODEL")
    kind = mimetypes.guess_type(Path(path).name)[0] or "image/jpeg"
    if provider == "anthropic":  # Claude reads pictures itself, through its own Messages API
        return _claude_sees(key, chosen or model_chosen, kind, base64.b64encode(Path(path).read_bytes()).decode(),
                            question, timeout)
    candidates = [chosen] if chosen else ([_vision_found[url]] if url in _vision_found
                                          else VISION_MODELS[provider] or [model_chosen])
    picture = f"data:{kind};base64," + base64.b64encode(Path(path).read_bytes()).decode()
    message = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": picture}},
                                           {"type": "text", "text": question}]}
    for model in candidates:
        try:
            r = requests.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=timeout,
                              json={"model": model, "messages": [message]})
        except requests.RequestException as e:
            raise ProjectError(f"couldn't reach the picture-reading AI: {e}") from e
        if r.status_code < 400:
            _vision_found[url] = model
            return r.json()["choices"][0]["message"]["content"]
        if not (_missing_model(r) and not chosen):
            raise ProjectError(f"the picture-reading AI ({model}) refused the request: HTTP {r.status_code}: {r.text[:300]}")
    raise ProjectError("no picture-reading model is available on this Model Studio account and region (tried "
                       + ", ".join(candidates) + "). Turn one on in the Model Studio console, or set "
                       "STORYREEL_VISION_MODEL to a vision model you have.")


def _claude_sees(key: str, model: str, kind: str, data: str, question: str, timeout: int) -> str:
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=timeout,
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json={"model": model, "max_tokens": 2000, "messages": [{"role": "user", "content": [
                              {"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}},
                              {"type": "text", "text": question}]}]})
    except requests.RequestException as e:
        raise ProjectError(f"couldn't reach Claude: {e}") from e
    if r.status_code >= 400:
        raise ProjectError(f"Claude refused to read the picture: HTTP {r.status_code}: {r.text[:300]}")
    return "".join(b.get("text", "") for b in r.json().get("content") or [] if b.get("type") == "text")


def parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ProjectError(f"the writing AI didn't answer in the expected form: {text[:300]}")
    try:
        return json.loads(m.group(0))
    except ValueError as e:
        raise ProjectError(f"the writing AI's answer couldn't be read: {e}") from e


EXTRACT_SYSTEM = """You prepare the cast and places of an animated series from its story.
Read the story and list every recurring character and every place where scenes happen.

For each character:
- "name": how the story calls them, in English letters (keep a nickname if that's what is used).
- "key": a short lowercase English id, letters, digits and underscores only.
- "looks": what they look like, for an image model that has never read the story: age range,
  build, face, hair, typical clothes and one or two telling details. Only what can be seen.
  Where the story doesn't say, choose plain, believable details. Max 60 words.
- "story": who they are in the story and their relation to others, max 50 words.
For each place:
- "name", "key" as above.
- "description": what the place looks like, for the same image model: size, materials,
  light, typical objects. Only what can be seen. Max 50 words.

Write all descriptions in English, whatever the story's language. Use neutral wording:
no violence, weapons, slurs or real politicians' names in "looks" and "description".
Reply with JSON only: {"characters": [...], "places": [...]}"""


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", (text or "").lower()).strip("_")


def extract_bible(story: str, known_characters: dict | None = None, known_places: dict | None = None,
                  target: tuple[str, str, str] | None = None) -> dict:
    """Suggested characters and places from a story; nothing is saved."""
    story = (story or "").strip()
    if len(story) < 40:
        raise ProjectError("paste a bit more of the story (a few sentences at least)")
    known = ""
    if known_characters or known_places:
        known = ("\n\nAlready in the series (don't repeat them):\n"
                 + "\n".join(f"- character {k}: {v.get('name') or k}" for k, v in (known_characters or {}).items())
                 + "\n" + "\n".join(f"- place {k}: {v.get('name') or k}" for k, v in (known_places or {}).items()))
    data = parse_json(chat(EXTRACT_SYSTEM, f"Story:\n{story[:60000]}{known}", target))
    out = {"characters": [], "places": []}
    seen: set[str] = set(known_characters or {}) | set(known_places or {})
    for group, text_field in (("characters", "looks"), ("places", "description")):
        for item in data.get(group) or []:
            key = _key(item.get("key") or item.get("name"))
            if not key or key in seen:
                continue
            seen.add(key)
            entry = {"key": key, "name": str(item.get("name") or key).strip(),
                     text_field: " ".join(str(item.get(text_field) or "").split())}
            if group == "characters":
                entry["story"] = " ".join(str(item.get("story") or "").split())
            out[group].append(entry)
    return out


# -- the picture AI ----------------------------------------------------------------
def drawing_style(style: str, limit: int = 700) -> str:
    """How the series is drawn, for a picture: the style's opening sentences, without its "No ..."
    sentences (a negative prompt carries those) and without the long description of its places."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", " ".join((style or "").split())) if s]
    out = ""
    for s in sentences:
        if re.match(r"(?i)^(no|not|never)\b", s):
            continue
        if out and len(out) + len(s) > limit:
            break
        out = f"{out} {s}".strip()
        if len(out) >= 200:
            break
    return out


STYLE_LEAD = ("Draw a NEW person in exactly the same illustration style as the reference pictures: the same "
              "line work, shading, texture, colour palette and level of detail. The reference pictures only show "
              "the style: do not copy their faces, bodies, clothes or backgrounds. ")


# Wording that Alibaba's text filter ("Green net check failed for text") refused in picture prompts, and
# what passed instead. The filter judges combinations, so these are hints for after a refusal, not a ban list:
# the same word can pass in one description and fail in another (a boy's "big round belly" passed, a woman's
# "heavyset" didn't). A refused picture isn't charged.
PICTURE_RISKS = [
    (re.compile(r"(?i)\bbreasts?\b"), "the word “breast” (even in “breast pocket”)", "“shirt pocket”"),
    (re.compile(r"(?i)\b\d{1,2}[- ]years?[- ]old\s+(girl|boy)s?\b"), "an exact age together with “girl” or “boy”",
     "“a teenage student” (keep the age in the story field, which isn't sent)"),
    (re.compile(r"(?i)\b(new|little|young)\s+girl\b|\(the\s+[a-z ]*girl\)"), "“girl” in the name or as a label",
     "the name alone, or “the new student”"),
    (re.compile(r"(?i)\b(chest|hips|waist|thighs?|upper body|torso|skinny|thin legs|plump|heavyset|curvy|"
                r"overweight|cleavage|figure)\b"), "words about the shape of the body",
     "a caricature cue (“drawn as a caricature: legs twice as long as normal”), the clothes (“a tiny cropped "
     "sweatshirt over very long jeans”), or “looks just like <relative>” so their picture guides the build"),
]


def picture_risks(text: str) -> list[str]:
    """What in a picture's text Alibaba's filter has refused before, each with wording that passed."""
    return [f"{what}: try {instead}" for pattern, what, instead in PICTURE_RISKS if pattern.search(text or "")]


def refusal_message(error: str, text: str) -> str:
    """A picture refused by the content filter, explained: what to reword, or how to find it."""
    hints = picture_risks(text)
    head = "Alibaba's filter refused the wording of the description (nothing was charged)."
    if hints:
        return f"{head} Likely: " + "; ".join(hints) + "."
    return (f"{head} Try removing one sentence at a time to find the part it objects to; "
            f"body shapes, exact ages and “girl” are the usual suspects. ({error})")


PHOTO_LEAD = ("Redraw the person in the reference photo as a NEW illustration. Keep their face, features, hair and "
              "expression recognisable, but draw them in this style; never a photograph: ")


def photo_picture_prompt(style: str, name: str, looks: str) -> str:
    """A character drawn from a real person's photo, in the series' style, without the photo's background."""
    return (f"{PHOTO_LEAD}{drawing_style(style)} Character reference picture of {name}: {looks.strip()} "
            "Full figure, facing the viewer, alone, on a plain light grey background, with nothing from the "
            "photo's background and no other people.").strip()


def character_picture_prompt(style: str, name: str, looks: str, with_references: bool = False) -> str:
    lead = STYLE_LEAD if with_references else ""
    return (f"{lead}{drawing_style(style)} Character reference picture of {name}: {looks.strip()} "
            "Waist-up, facing the viewer, relaxed natural pose, alone, on a plain light grey background.").strip()


def place_picture_prompt(style: str, name: str, description: str, with_references: bool = False) -> str:
    lead = STYLE_LEAD.replace("a NEW person", "a NEW place").replace("faces, bodies, clothes or backgrounds",
                                                                       "rooms, objects or people") if with_references else ""
    return (f"{lead}{drawing_style(style)} Establishing view of {name}: {description.strip()} "
            "Empty of people, eye-level wide view, natural light for the place.").strip()


def reference_image(path: Path) -> str:
    """A picture as the image model wants it: JPEG (no transparency: cut-outs go onto light grey),
    at most 1280 px, inline as Base64."""
    import base64
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "ref.jpg"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(path), "-vf",
                        "format=rgba,split[a][b];[a]drawbox=c=0xd9d8d3:t=fill[bg];[bg][b]overlay=format=auto,"
                        "scale='min(1280,iw)':-2", "-frames:v", "1", "-q:v", "3", str(out)],
                       check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return "data:image/jpeg;base64," + base64.b64encode(out.read_bytes()).decode()


def generate_picture(prompt: str, dest: Path, portrait: bool = True, poll_seconds: float = 4,
                     max_wait: float = 300, base: str | None = None, references: list[Path] | None = None,
                     negative: str | None = None) -> Path:
    """One picture (async on Model Studio), saved to `dest`. With `references` (up to 4 pictures),
    the model that also looks at pictures draws it in their style; otherwise text-to-image."""
    key = _env("DASHSCOPE_API_KEY")
    if not key:
        raise ProjectError("no Model Studio API key yet: save it in Settings")
    base = base or alibaba_base()
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {key}"})
    refs = [reference_image(p) for p in (references or [])[:4]]
    content = [{"text": prompt[:2000]}] + [{"image": r} for r in refs]
    parameters = {"n": 1, "size": "1104*1472" if portrait else "1472*1104", "prompt_extend": False,
                  "watermark": False, "negative_prompt": PICTURE_NEGATIVE if negative is None else negative}
    if refs:
        parameters["enable_interleave"] = False  # editing mode: a new picture guided by the references
    if not parameters["negative_prompt"]:
        del parameters["negative_prompt"]
    body = {"model": _env("STORYREEL_IMAGE_MODEL", STYLE_IMAGE_MODEL if refs else IMAGE_MODEL),
            "input": {"messages": [{"role": "user", "content": content}]}, "parameters": parameters}
    try:
        r = session.post(f"{base}/api/v1/services/aigc/image-generation/generation", json=body, timeout=60,
                         headers={"X-DashScope-Async": "enable", "Content-Type": "application/json"})
    except requests.RequestException as e:
        raise ProjectError(f"couldn't reach Model Studio: {e}") from e
    data = r.json() if r.content else {}
    if r.status_code >= 400 or data.get("code"):
        raise ProjectError(f"the picture was refused: {data.get('code') or r.status_code}: {data.get('message') or r.text[:300]}")
    task = data["output"]["task_id"]
    deadline = time.time() + max_wait
    while True:
        out = session.get(f"{base}/api/v1/tasks/{task}", timeout=60).json().get("output", {})
        status = out.get("task_status")
        if status == "SUCCEEDED":
            url = next(c["image"] for c in out["choices"][0]["message"]["content"] if c.get("image"))
            break
        if status in ("FAILED", "CANCELED", "UNKNOWN"):
            raise ProjectError(f"the picture failed: {out.get('message') or out.get('code') or status}")
        if time.time() > deadline:
            raise ProjectError("the picture is taking too long; try again")
        time.sleep(poll_seconds)
    img = requests.get(url, timeout=120)
    img.raise_for_status()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(img.content)
    return dest
