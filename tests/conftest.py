import subprocess
from pathlib import Path

import pytest
import yaml

from storyreel.project import Project


def make_image(path: Path, color: str = "orange") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:size=320x320",
                    "-frames:v", "1", str(path)], check=True)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    import os

    saved = dict(os.environ)  # settings saved during a test also go into os.environ
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    for key in ("DASHSCOPE_API_KEY", "WAN_WORKSPACE_ID", "WAN_REGION", "OPENAI_API_KEY", "OPENAI_BASE_URL",
                "STORYREEL_LLM_PROVIDER", "STORYREEL_LLM_MODEL", "STORYREEL_WORKSPACE", "STORYREEL_IMAGE_MODEL",
                "FAL_KEY", "KLING_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    yield home
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def project_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    make_image(tmp_path / "refs/me.png")
    make_image(tmp_path / "refs/style.png", "blue")
    make_image(tmp_path / "refs/key.png", "green")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=12", "-ac", "2",
                    "-ar", "48000", str(tmp_path / "narration.wav")], check=True)
    config = {
        "title": "Test",
        "audio_file": "narration.wav",
        "wan": {"backend": "fake", "concurrency": 3},
        "budget": {"max_per_run": 0},
        "style": {"text": "Flat 2D animation.", "images": ["refs/style.png"]},
        "characters": {"me": {"name": "Me", "description": "Curly hair.", "images": ["refs/me.png"]}},
        "locations": {"street": {"description": "Night street."}},
    }
    shots = {"shots": [
        {"id": "S01", "start": 0, "end": 4.5, "characters": ["me"], "location": "street", "action": "walks"},
        {"id": "S02", "start": 4.5, "end": 8, "mode": "chain", "action": "turns"},
        {"id": "S03", "start": 8, "end": 12, "scene": 2, "keyframe": "refs/key.png", "action": "door opens"},
    ]}
    (tmp_path / "project.yaml").write_text(yaml.safe_dump(config))
    (tmp_path / "shots.yaml").write_text(yaml.safe_dump(shots))
    return tmp_path


@pytest.fixture
def project(project_dir):
    return Project(project_dir)
