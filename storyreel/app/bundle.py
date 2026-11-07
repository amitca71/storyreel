"""Zip files in and out of the app, for Storyreel running on a server (e.g. a Hugging Face Space):
the project lives on the server while you work, and you keep it on your own computer.

- import_zip: a project folder you zipped on your computer becomes a folder in the workspace.
- zip_folder: a series or episode folder (with its renders and picks) as one .zip to download.
- davinci_zip: an exported timeline with every file it uses, its paths made relative, so it opens
  in DaVinci Resolve on another computer.
"""

from __future__ import annotations

import html
import io
import re
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import BinaryIO

# Already compressed: stored as they are (zipping them again only costs time).
STORED = {".mp4", ".mov", ".m4a", ".mp3", ".aac", ".wav", ".flac", ".png", ".jpg", ".jpeg", ".webp", ".zip"}
SKIP = {"__pycache__", ".DS_Store", "__MACOSX", ".git"}
MAX_UNZIPPED = 8 * 1024**3  # refuses zips that would unpack to more than this (8 GB)


class BundleError(Exception):
    """A problem with a zip, in plain words."""


def _skipped(parts) -> bool:
    return any(part in SKIP or part.startswith("._") for part in parts)


def _write(zf: zipfile.ZipFile, file: Path, arcname: str) -> None:
    kind = zipfile.ZIP_STORED if file.suffix.lower() in STORED else zipfile.ZIP_DEFLATED
    zf.write(file, arcname, compress_type=kind)


def zip_folder(folder: Path, out: BinaryIO) -> None:
    """Every file under `folder`, inside a top folder of the same name."""
    folder = Path(folder)
    with zipfile.ZipFile(out, "w", allowZip64=True) as zf:
        for file in sorted(folder.rglob("*")):
            rel = file.relative_to(folder)
            if file.is_file() and not file.is_symlink() and not _skipped(rel.parts):
                _write(zf, file, (PurePosixPath(folder.name) / rel.as_posix()).as_posix())


def import_zip(data: bytes, workspace: Path, zip_name: str) -> Path:
    """Unpacks a zipped project into a new folder of the workspace and returns that folder.

    A zip of one folder keeps that folder's name; loose files go into a folder named after the zip.
    An existing folder is never overwritten: the new one gets a number ("Name 2")."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise BundleError("that isn't a .zip file") from e
    members = []
    for info in zf.infolist():
        parts = PurePosixPath(info.filename.replace("\\", "/")).parts
        if info.is_dir() or not parts or _skipped(parts):
            continue
        if info.filename.startswith(("/", "\\")) or ".." in parts or re.match(r"^[A-Za-z]:", parts[0]):
            raise BundleError(f"the zip has an unsafe path in it: {info.filename}")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            continue  # symbolic links are left out
        members.append((info, parts))
    if not members:
        raise BundleError("the zip is empty")
    if sum(info.file_size for info, _ in members) > MAX_UNZIPPED:
        raise BundleError("the zip unpacks to more than 8 GB")
    tops = {parts[0] for _, parts in members}
    one_folder = len(tops) == 1 and all(len(parts) > 1 for _, parts in members)
    name = next(iter(tops)) if one_folder else Path(zip_name or "project").stem
    name = re.sub(r"[\\/:*?\"<>|]+", " ", name).strip(" .") or "project"
    target, n = Path(workspace) / name, 2
    while target.exists():
        target, n = Path(workspace) / f"{name} {n}", n + 1
    for info, parts in members:
        dest = target.joinpath(*(parts[1:] if one_folder else parts))
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(dest, "wb") as f:
            while chunk := src.read(1024 * 1024):
                f.write(chunk)
    return target


DAVINCI_README = """How to open this timeline in DaVinci Resolve

1. Unzip this file anywhere on your computer (keep the folder together).
2. In DaVinci Resolve: File > Import > Timeline... and choose {timeline} in this folder.
3. If clips show as offline (red), select them in the Media Pool, right-click > Relink Selected
   Clips..., and choose this folder.
"""


def davinci_zip(timeline: Path, episode: Path, out: BinaryIO) -> list[str]:
    """The exported .fcpxml and every media file it points to, in one folder named after the episode.

    Files inside the episode keep their place (edit/S01.mp4); files from elsewhere (the narration,
    the music, your own photos) go into media/. The timeline points at them by relative paths."""
    timeline, episode = Path(timeline), Path(episode).resolve()
    text = timeline.read_text(encoding="utf-8")
    top = PurePosixPath(episode.name)
    notes, places, used = [], {}, set()
    for url in dict.fromkeys(re.findall(r'src="(file:[^"]+)"', text)):
        path = Path(urllib.request.url2pathname(urllib.parse.urlparse(html.unescape(url)).path)).resolve()
        try:
            arc = path.relative_to(episode).as_posix()
        except ValueError:
            arc, n = f"media/{path.name}", 2
            while arc in used:
                arc, n = f"media/{path.stem} {n}{path.suffix}", n + 1
        used.add(arc)
        places[url] = (path, arc)
    for url, (_, arc) in places.items():
        text = text.replace(f'src="{url}"', f'src="{urllib.parse.quote(arc)}"')
    with zipfile.ZipFile(out, "w", allowZip64=True) as zf:
        zf.writestr(str(top / timeline.name), text)
        zf.writestr(str(top / "README.txt"), DAVINCI_README.format(timeline=timeline.name))
        for path, arc in places.values():
            if path.is_file():
                _write(zf, path, str(top / arc))
            else:
                notes.append(f"missing, so not in the zip: {path.name}")
    return notes
