"""Exports an FCPXML timeline for DaVinci Resolve (File > Import > Timeline).

Each shot's chosen take is placed at the shot's start time, trimmed to the
shot's length, with the narration recording underneath, so the edit starts
already in sync. An optional `music_file` becomes one continuous music track
under the whole film, cut to the film's length.
"""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

from . import media
from .project import Project, ProjectError



def clip_name(shot) -> str:
    """The shot number plus the start of its narration line, so clips are easy to find in DaVinci."""
    words = " ".join((shot.text or "").split())
    if len(words) > 40:
        words = words[:40].rsplit(" ", 1)[0] + "…"
    return f"{shot.id} {words}" if words else shot.id

def _t(frames: int, fps: int) -> str:
    return f"{frames}/{fps}s" if frames % fps else f"{frames // fps}s"


def choose_take(project: Project, shot, use: str, resolution: str | None = None,
                ratio: str | None = None) -> dict | None:
    """The take of the shot's current version to put on the timeline (final if there is one)."""
    from .render import current_choice

    for pass_name in (("final", "draft") if use == "best" else (use,)):
        job = current_choice(project, shot, pass_name, resolution, ratio)
        if job:
            return job
    return None


def _suffix(project: Project, resolution: str | None, ratio: str | None) -> str:
    suffix = ""
    if ratio and ratio != (project.config.get("ratio") or "adaptive"):
        suffix += "-" + ratio.replace(":", "x")
    if resolution:
        suffix += "-" + resolution
    return suffix


def edit_folder(project: Project, resolution: str | None = None, ratio: str | None = None) -> Path:
    """Where the timeline's clips live, one file per shot with a fixed name (S01.mp4, S02.mp4...), so a
    shot fixed later replaces its file and DaVinci shows the new take in place. One folder per format."""
    return project.path(f"edit{_suffix(project, resolution, ratio)}")


def _place(take: Path, dest: Path) -> Path:
    """Copies a take to its fixed name, unless that file already holds it."""
    if not (dest.exists() and dest.stat().st_size == take.stat().st_size
            and dest.stat().st_mtime == take.stat().st_mtime):  # copy2 keeps the take's time
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.tmp")
        shutil.copy2(take, tmp)
        tmp.replace(dest)
    return dest


def update_edit_clip(project: Project, shot_id: str, resolution: str | None = None,
                     ratio: str | None = None) -> Path | None:
    """After picking a take: put it in the edit folder as the shot's clip (S03.mp4), replacing the one
    there, so DaVinci's timeline shows it. Returns the file, or None when the shot has no take."""
    folder = edit_folder(project, resolution, ratio)
    shot = project.shot(shot_id)
    job = choose_take(project, shot, "best", resolution, ratio)
    take = project.path(job["file"]) if job and job.get("file") else None
    if not take or not take.exists():
        return None
    return _place(take, folder / f"{shot.id}.mp4")


def own_clip(project: Project, shot, folder: Path, fps: int, ratio: str | None, notes: list[str]) -> Path | None:
    """The shot's own photo or video, as its clip in the edit folder (S05.mp4, or S05.mov for a video).
    A photo becomes a clip of the shot's length with a slow push-in; it's made again only when the
    photo or the shot's length changes."""
    src = project.path(shot.own)
    if not src.exists():
        notes.append(f"{shot.id}: your own file {shot.own} isn't there, left as a gap")
        return None
    if src.suffix.lower() not in media.PHOTO_TYPES:
        return _place(src, folder / f"{shot.id}{src.suffix.lower()}")
    dest = folder / f"{shot.id}.mp4"
    want = max(1, round(shot.duration * fps))
    fresh = dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime
    if fresh:
        info = media.probe(dest)
        fresh = abs(info["duration"] * fps - want) <= 1 and (info.get("width"), info.get("height")) == \
            media.frame_size(ratio or project.config.get("ratio"))
    if not fresh:
        media.photo_clip(src, dest, shot.duration, fps, media.frame_size(ratio or project.config.get("ratio")))
    return dest


def export_fcpxml(project: Project, out: Path | None = None, use: str = "best", resolution: str | None = None,
                  ratio: str | None = None) -> tuple[Path, list[str]]:
    """One timeline per format: e.g. ep.fcpxml (16:9) and ep-9x16.fcpxml (vertical). The clips are
    copied to the format's edit folder under fixed names, and the timeline points at those."""
    fps = int(round(float(project.config.get("fps") or 30)))
    suffix = _suffix(project, resolution, ratio)
    out = out or project.path(f"{project.root.name}{suffix}.fcpxml")
    folder = edit_folder(project, resolution, ratio)
    notes: list[str] = []

    clips = []
    for shot in sorted(project.shots, key=lambda s: s.start):
        if shot.own:
            path = own_clip(project, shot, folder, fps, ratio, notes)
            clips.append((shot, path, media.probe(path) if path else None))
            continue
        job = choose_take(project, shot, use, resolution, ratio)
        path = project.path(job["file"]) if job and job.get("file") else None
        if not path or not path.exists():
            older = any(project.state.succeeded(shot.id, p) for p in ("draft", "final"))
            notes.append(f"{shot.id}: " + ("only older versions of this shot are rendered; render it again"
                                           if older else f"no {use} take yet") + ", left as a gap")
            clips.append((shot, None, None))
            continue
        path = _place(path, folder / f"{shot.id}.mp4")
        clips.append((shot, path, media.probe(path)))

    formats: dict[tuple[int, int], str] = {}
    resources = ET.Element("resources")

    def format_id(w: int, h: int, rate: int) -> str:
        """A format per size and frame rate: each clip's format says its real frame rate (Wan's clips
        are 30fps even on a 25fps timeline), or DaVinci may leave the clips out."""
        if (w, h, rate) not in formats:
            fid = f"r{len(formats) + 1}"
            formats[(w, h, rate)] = fid
            ET.SubElement(resources, "format", id=fid, name=f"FFVideoFormat{h}p{rate}",
                          frameDuration=f"1/{rate}s", width=str(w), height=str(h))
        return formats[(w, h, rate)]

    def rate_of(info: dict) -> int:
        return int(round(float(info.get("fps") or fps))) or fps

    sizes = [(i["width"], i["height"]) for _, _, i in clips if i and i.get("has_video")]
    seq_w, seq_h = max(sizes, key=lambda s: s[0] * s[1]) if sizes else (1920, 1080)
    seq_format = format_id(seq_w, seq_h, fps)

    asset_ids: dict[Path, tuple[str, int, str]] = {}
    for _, path, info in clips:
        if path and path not in asset_ids:
            aid = f"a{len(asset_ids) + 1}"
            frames = max(1, int(info["duration"] * fps))  # in timeline frames, for trimming
            rate = rate_of(info)
            fmt = format_id(info["width"], info["height"], rate)
            asset = ET.SubElement(
                resources, "asset", id=aid, name=path.stem, start="0s",
                duration=_t(max(1, int(info["duration"] * rate)), rate),
                hasVideo="1", hasAudio="1" if info["has_audio"] else "0", format=fmt,
            )
            ET.SubElement(asset, "media-rep", kind="original-media", src=path.resolve().as_uri())
            asset_ids[path] = (aid, frames, fmt)

    spine = ET.Element("spine")
    cursor = 0

    def gap(frames: int) -> ET.Element:
        nonlocal cursor
        el = ET.SubElement(spine, "gap", name="Gap", offset=_t(cursor, fps), start="0s", duration=_t(frames, fps))
        cursor += frames
        return el

    for shot, path, _ in clips:
        s, e = round(shot.start * fps), round(shot.end * fps)
        if s > cursor:
            gap(s - cursor)
        length = max(1, e - max(s, cursor))
        if path:
            aid, asset_frames, fmt = asset_ids[path]
            used = min(length, asset_frames)
            ET.SubElement(spine, "asset-clip", ref=aid, name=clip_name(shot), offset=_t(cursor, fps),
                          start="0s", duration=_t(used, fps), format=fmt)
            cursor += used
            if used < length:
                notes.append(f"{shot.id}: clip is shorter than the shot, padded with a gap")
                gap(length - used)
        else:
            gap(length)

    audio = project.config.get("audio_file")
    if audio:
        apath = project.path(audio)
        if not apath.exists():
            notes.append(f"audio_file not found: {audio}")
        else:
            info = media.probe(apath)
            frames = max(1, int(info["duration"] * fps))
            narration = ET.SubElement(
                resources, "asset", id="narration", name=apath.stem, start="0s", duration=_t(frames, fps),
                hasVideo="0", hasAudio="1", audioSources="1",
                audioChannels=str(info.get("audio_channels", 2)), audioRate=str(info.get("audio_rate", 48000)),
            )
            ET.SubElement(narration, "media-rep", kind="original-media", src=apath.resolve().as_uri())
            if cursor < frames:
                gap(frames - cursor)  # make the timeline at least as long as the narration
            # Attach the narration to the first element at lane -1 (below the video).
            ET.SubElement(spine[0], "asset-clip", ref="narration", lane="-1", name=apath.stem,
                          offset="0s", start="0s", duration=_t(frames, fps), audioRole="dialogue")
    music = project.config.get("music_file")
    if music and len(spine) and cursor:
        mpath = project.path(music)
        if not mpath.exists():
            notes.append(f"music_file not found: {music}")
        else:
            # One continuous track under the whole film, cut to the film's length.
            info = media.probe(mpath)
            frames = max(1, int(info["duration"] * fps))
            used = min(frames, cursor)
            if frames < cursor:
                notes.append(f"the music ({frames / fps:.0f}s) is shorter than the film ({cursor / fps:.0f}s)")
            track = ET.SubElement(
                resources, "asset", id="music", name=mpath.stem, start="0s", duration=_t(frames, fps),
                hasVideo="0", hasAudio="1", audioSources="1",
                audioChannels=str(info.get("audio_channels", 2)), audioRate=str(info.get("audio_rate", 48000)),
            )
            ET.SubElement(track, "media-rep", kind="original-media", src=mpath.resolve().as_uri())
            ET.SubElement(spine[0], "asset-clip", ref="music", lane="-2", name=mpath.stem,
                          offset="0s", start="0s", duration=_t(used, fps), audioRole="music")
    if len(spine) == 0:
        raise ProjectError("nothing to export: no shots and no audio_file")

    root = ET.Element("fcpxml", version="1.9")
    root.append(resources)
    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", name=project.config["title"])
    proj = ET.SubElement(event, "project", name=f"{project.config['title']} ({use})")
    seq = ET.SubElement(proj, "sequence", format=seq_format, duration=_t(cursor, fps),
                        tcStart="0s", tcFormat="NDF", audioLayout="stereo", audioRate="48k")
    seq.append(spine)
    ET.indent(root)
    out.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="unicode") + "\n",
                   encoding="utf-8")
    return out, notes



def make_movie(project: Project, out: Path | None = None, use: str = "best", resolution: str | None = None,
               ratio: str | None = None, subtitles: bool = False, log=lambda m: None) -> tuple[Path, list[str]]:
    """A finished video file, without DaVinci: every shot's take (or your own photo or video) at its
    time, trimmed to the shot, black where a shot has no take yet, with the narration and the music
    under it. `subtitles` adds the narration's .srt as a subtitle track that can be switched on and off."""
    import tempfile

    fps = int(round(float(project.config.get("fps") or 30)))
    suffix = _suffix(project, resolution, ratio)
    out = Path(out) if out else project.path(f"{project.root.name}{suffix}.mp4")
    folder = edit_folder(project, resolution, ratio)
    notes: list[str] = []

    clips = []
    for shot in sorted(project.shots, key=lambda s: s.start):
        if shot.own:
            clips.append((shot, own_clip(project, shot, folder, fps, ratio, notes)))
            continue
        job = choose_take(project, shot, use, resolution, ratio)
        path = project.path(job["file"]) if job and job.get("file") else None
        if not path or not path.exists():
            notes.append(f"{shot.id}: no {use} take yet, black in the video")
            path = None
        clips.append((shot, path))

    sizes = [(i["width"], i["height"]) for _, p in clips if p for i in [media.probe(p)] if i.get("has_video")]
    w, h = max(sizes, key=lambda s: s[0] * s[1]) if sizes else media.frame_size(ratio or project.config.get("ratio"))
    w, h = w - w % 2, h - h % 2

    audio = project.config.get("audio_file")
    apath = project.path(audio) if audio else None
    if apath and not apath.exists():
        notes.append(f"audio_file not found: {audio}")
        apath = None
    music = project.config.get("music_file")
    mpath = project.path(music) if music else None
    if mpath and not mpath.exists():
        notes.append(f"music_file not found: {music}")
        mpath = None

    ffmpeg = media.require("ffmpeg")
    look = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps={fps},format=yuv420p")
    enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        parts: list[Path] = []

        def segment(src: Path | None, frames: int) -> None:
            if frames <= 0:
                return
            part = tmp / f"{len(parts):04d}.mp4"
            if src:  # a short clip holds its last frame to the end of the shot
                cmd = [ffmpeg, "-nostdin", "-y", "-v", "error", "-i", str(src),
                       "-vf", f"{look},tpad=stop_mode=clone:stop={frames}"]
            else:
                cmd = [ffmpeg, "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r={fps}",
                       "-vf", look]
            result = media._run(cmd + ["-frames:v", str(frames)] + enc + [str(part)])
            if result.returncode != 0:
                raise ProjectError(f"could not prepare {src.name if src else 'a black gap'}: {result.stderr.strip()[-300:]}")
            parts.append(part)

        cursor = 0
        for i, (shot, path) in enumerate(clips):
            s, e = round(shot.start * fps), round(shot.end * fps)
            if s > cursor:
                segment(None, s - cursor)
                cursor = s
            log(f"{shot.id}…")
            segment(path, e - cursor)
            cursor = max(cursor, e)
        total = cursor
        if apath:
            narration = round(media.probe(apath)["duration"] * fps)
            if narration > total:
                segment(None, narration - total)
                total = narration
        if not parts:
            raise ProjectError("nothing to put in the video: no shots and no audio_file")
        (tmp / "list.txt").write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
        video = tmp / "video.mp4"
        r = media._run([ffmpeg, "-nostdin", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i",
                        str(tmp / "list.txt"), "-c", "copy", str(video)])
        if r.returncode != 0:
            raise ProjectError(f"could not join the shots: {r.stderr.strip()[-300:]}")

        log("Adding the sound…")
        cmd = [ffmpeg, "-nostdin", "-y", "-v", "error", "-i", str(video)]
        sound = []
        if apath:
            cmd += ["-i", str(apath)]
            sound.append(f"[{len(sound) + 1}:a]aresample=48000[n]")
        if mpath:
            cmd += ["-stream_loop", "-1", "-i", str(mpath)]
            sound.append(f"[{len(sound) + 1}:a]aresample=48000,volume=0.3[m]")
        srt = apath.with_suffix(".srt") if (subtitles and apath) else None
        if subtitles and not (srt and srt.exists()):
            notes.append("no .srt next to the narration, so no subtitles")
            srt = None
        if srt:
            cmd += ["-i", str(srt)]
        maps = ["-map", "0:v"]
        if apath and mpath:
            cmd += ["-filter_complex", ";".join(sound) + ";[n][m]amix=inputs=2:duration=first:normalize=0[a]"]
            maps += ["-map", "[a]"]
        elif sound:
            cmd += ["-filter_complex", sound[0]]
            maps += ["-map", "[n]" if apath else "[m]"]
        if srt:
            maps += ["-map", f"{1 + bool(apath) + bool(mpath)}:s"]
        cmd += maps + ["-c:v", "copy"]
        if sound:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
        if srt:
            cmd += ["-c:s", "mov_text"]
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["-t", f"{total / fps:.3f}", "-movflags", "+faststart", str(out)]
        r = media._run(cmd)
        if r.returncode != 0:
            raise ProjectError(f"could not make the video: {r.stderr.strip()[-300:]}")
    return out, notes
