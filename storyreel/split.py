"""Turns a timed transcript of the recording into a shot list.

Input is an .srt or .vtt file (DaVinci Resolve Studio can make one with
"Create Subtitles from Audio", or use Whisper), or the audio itself when the
optional faster-whisper package is installed. Shots break on sentence ends,
stay between min_seconds and max_seconds where possible, and cover the
timeline with no holes so the edit lines up with the narration.
"""

from __future__ import annotations

import bisect
import difflib
import math
import re
from dataclasses import dataclass
from pathlib import Path

from .project import Shot

TIMESTAMP = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")
SENTENCE_END = re.compile(r"[.!?…。！？:;\"”»]\s*$")


@dataclass
class Cue:
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return self.end - self.start


def _seconds(stamp: str) -> float:
    m = TIMESTAMP.search(stamp)
    if not m:
        raise ValueError(f"bad timestamp: {stamp}")
    h, mnt, s, ms = m.groups()
    return int(h or 0) * 3600 + int(mnt) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_subtitles(text: str) -> list[Cue]:
    cues: list[Cue] = []
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if "-->" in line:
            left, right = line.split("-->", 1)
            start, end = _seconds(left), _seconds(right.strip().split(" ")[0])
            i += 1
            body = []
            while i < len(lines) and lines[i].strip():
                body.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
                i += 1
            words = " ".join(b for b in body if b)
            if words and end > start:
                cues.append(Cue(start, end, words))
        i += 1
    cues.sort(key=lambda c: c.start)
    return cues


def _decode(audio: Path):
    """16 kHz mono samples via ffmpeg, which reads any format (Whisper's own decoder fails on some m4a files)."""
    import subprocess

    import numpy as np

    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "16000",
                          "-f", "f32le", "-"], capture_output=True, check=True, stdin=subprocess.DEVNULL).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{int(seconds % 60):02d}"


class WhisperMissing(RuntimeError):
    """Transcription isn't installed on this computer."""


def _whisper(audio: Path, model_size: str, language: str | None, progress, **options):
    """Whisper's segments of the recording, as they're transcribed. `progress` receives short updates."""
    say = progress or (lambda msg: None)
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:
        raise WhisperMissing(
            "This computer can't turn a recording into text: the transcription part (Whisper) isn't "
            "installed. Add an .srt subtitle file of the recording instead and split from it, or add the "
            "shots by hand with Add a shot. (Technical: pip install 'storyreel[whisper]')"
        ) from e
    say("Loading the speech model (the first time, it's downloaded: a few hundred MB)…")
    model = WhisperModel(model_size, compute_type="int8")
    say("Reading the recording…")
    segments, info = model.transcribe(_decode(audio), language=language, vad_filter=True, **options)
    total = float(getattr(info, "duration", 0) or 0)
    for s in segments:  # transcribed as this loop runs
        yield s
        say(f"Transcribed {_clock(s.end)} of {_clock(total)}" if total else f"Transcribed {_clock(s.end)}")


def transcribe(audio: Path, model_size: str = "small", language: str | None = None, progress=None) -> list[Cue]:
    """The recording as timed lines of text. `progress` (if given) receives short updates."""
    return [Cue(float(s.start), float(s.end), s.text.strip()) for s in _whisper(audio, model_size, language, progress)
            if s.text.strip()]


# -- your own text, timed by the recording ----------------------------------------
# Transcription gets many words wrong (especially in Hebrew), but where they're said is reliable.
# So the narration lines come from the text you read, and the recording only gives their timing.
SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+|\n+")
NIQQUD = re.compile(r"[\u0591-\u05C7]")
FINAL_LETTERS = str.maketrans("ךםןףץ", "כמנפצ")


def script_sentences(text: str) -> list[str]:
    """The text split where sentences end and at line breaks."""
    parts = (" ".join(p.split()) for p in SENTENCE_BREAK.split(text or ""))
    return [p for p in parts if re.search(r"\w", p)]


def _letters(text: str) -> str:
    """Only letters and digits, without vowel marks and with final letters as regular ones, so
    your text and what the transcription heard can be compared letter by letter."""
    return "".join(ch for ch in NIQQUD.sub("", text).lower().translate(FINAL_LETTERS) if ch.isalnum())


def align_script(sentences: list[str], words: list[tuple[float, float, str]], duration: float = 0.0) -> list[Cue]:
    """Times each sentence of your text from the words the transcription heard (start, end, text).

    Runs of letters that match pin your text to moments in the recording; misheard stretches are
    filled in evenly between them. With nothing to match (no speech heard), the sentences share the
    recording by length instead."""
    words = [(float(a), float(b), str(w)) for a, b, w in words]  # Whisper gives numpy numbers
    script, bounds = "", []
    for s in sentences:
        start = len(script)
        script += _letters(s)
        bounds.append((start, len(script)))
    heard, times = "", []
    for start, end, text in words:
        letters = _letters(text)
        times += [start + (end - start) * (k + 0.5) / len(letters) for k in range(len(letters))]
        heard += letters
    first = words[0][0] if words else 0.0
    last = words[-1][1] if words else 0.0
    anchors: list[tuple[int, float]] = []
    if script and heard:
        matcher = difflib.SequenceMatcher(None, script, heard, autojunk=False)
        for a, b, size in matcher.get_matching_blocks():
            if size >= 3:  # shorter matches are often chance
                anchors += [(a + k, times[b + k]) for k in range(size)]
    if not anchors:
        return spread_script(sentences, duration or last)
    anchors = [(0, min([first] + [t for _, t in anchors[:1]]))] + anchors + \
              [(max(len(script), 1), max([last] + [t for _, t in anchors[-1:]]))]
    positions = [pos for pos, _ in anchors]

    def time_at(pos: int) -> float:
        i = bisect.bisect_right(positions, pos)
        (p0, t0), (p1, t1) = anchors[max(i - 1, 0)], anchors[min(i, len(anchors) - 1)]
        return t0 if p1 == p0 else t0 + (t1 - t0) * (pos - p0) / (p1 - p0)

    cues = []
    for sentence, (a, b) in zip(sentences, bounds):
        start, end = float(time_at(a)), float(time_at(max(b - 1, a)))
        cues.append(Cue(start, max(end, start + 0.3), sentence))
    return cues


def spread_script(sentences: list[str], duration: float) -> list[Cue]:
    """Without transcription: each sentence gets a share of the recording by its length."""
    lengths = [max(len(_letters(s)), 1) for s in sentences]
    total, cues, at = sum(lengths), [], 0.0
    for sentence, n in zip(sentences, lengths):
        span = duration * n / total
        cues.append(Cue(at, at + span, sentence))
        at += span
    return cues


def split_script(text: str, audio: Path, model_size: str = "small", language: str | None = None,
                 progress=None) -> list[Cue]:
    """Your text as timed lines: timed from the recording's words, or by length without transcription."""
    from .media import probe

    say = progress or (lambda msg: None)
    sentences = script_sentences(text)
    if not sentences:
        raise ValueError("the text is empty")
    try:
        words = [(w.start, w.end, w.word)
                 # no initial_prompt: given the text as a hint, Whisper sometimes skips the opening
                 for s in _whisper(audio, model_size, language, progress, word_timestamps=True)
                 for w in (s.words or [])]
    except WhisperMissing:
        say("Transcription isn't installed on this computer: timing your text by its length over the recording.")
        return spread_script(sentences, probe(audio)["duration"])
    say("Matching your text to the recording…")
    return align_script(sentences, words, probe(audio)["duration"])


def _split_long(cue: Cue, max_s: float) -> list[Cue]:
    if cue.duration <= max_s:
        return [cue]
    n = math.ceil(cue.duration / max_s)
    words = cue.text.split()
    step = cue.duration / n
    out = []
    for k in range(n):
        chunk = words[round(k * len(words) / n): round((k + 1) * len(words) / n)]
        out.append(Cue(cue.start + k * step, cue.start + (k + 1) * step, " ".join(chunk)))
    return out


def group(cues: list[Cue], min_s: float = 4.0, max_s: float = 10.0, tail: float = 0.5) -> list[Cue]:
    pieces = [p for c in cues for p in _split_long(c, max_s)]
    groups: list[Cue] = []
    cur: Cue | None = None
    for cue in pieces:
        if cur is None:
            cur = Cue(cue.start, cue.end, cue.text)
            continue
        merged = cue.end - cur.start
        sentence_done = bool(SENTENCE_END.search(cur.text))
        if merged > max_s or (cur.duration >= min_s and sentence_done):
            groups.append(cur)
            cur = Cue(cue.start, cue.end, cue.text)
        else:
            cur = Cue(cur.start, cue.end, f"{cur.text} {cue.text}".strip())
    if cur:
        groups.append(cur)
    if not groups:
        return []

    # Close the holes: silences join the shot before them, or become their own
    # "pause" shots when that would make the shot too long.
    out: list[Cue] = []
    if groups[0].start > 0:
        if groups[0].end - 0 <= max_s:
            groups[0].start = 0.0
        else:
            out.extend(_pauses(0.0, groups[0].start, max_s))
    for i, g in enumerate(groups):
        out.append(g)
        nxt = groups[i + 1].start if i + 1 < len(groups) else g.end + tail
        if nxt > g.end:
            if nxt - g.start <= max_s:
                g.end = nxt
            else:
                out.extend(_pauses(g.end, nxt, max_s))
    return out


def per_line(cues: list[Cue], max_s: float = 10.0, tail: float = 0.5) -> tuple[list[Cue], list[int]]:
    """One shot per subtitle line, for subtitles you divided yourself: nothing is joined. A silence
    belongs to the line before it (the first line starts at 0:00), so there are no empty shots.
    Lines longer than `max_s` are cut into equal parts; their numbers (from 1) are returned too."""
    cues = sorted((c for c in cues if c.text.strip()), key=lambda c: c.start)
    out, long_lines = [], []
    for i, cue in enumerate(cues):
        start = 0.0 if i == 0 else out[-1].end
        end = cues[i + 1].start if i + 1 < len(cues) else cue.end + tail
        end = max(end, start + 0.5)
        line = Cue(start, end, cue.text)
        if line.duration > max_s + 1e-9:
            long_lines.append(i + 1)
            n = math.ceil(line.duration / max_s - 1e-9)
            words, step = line.text.split(), line.duration / n
            out += [Cue(start + k * step, start + (k + 1) * step,
                        " ".join(words[round(k * len(words) / n): round((k + 1) * len(words) / n)])) for k in range(n)]
        else:
            out.append(line)
    return out, long_lines


def _pauses(start: float, end: float, max_s: float) -> list[Cue]:
    n = max(1, math.ceil((end - start) / max_s - 1e-9))
    step = (end - start) / n
    return [Cue(start + k * step, start + (k + 1) * step, "") for k in range(n)]


def to_shots(groups: list[Cue]) -> list[Shot]:
    width = max(2, len(str(len(groups))))
    return [
        Shot(id=f"S{str(i + 1).zfill(width)}", start=round(float(g.start), 3), end=round(float(g.end), 3), text=g.text)
        for i, g in enumerate(groups)
    ]
