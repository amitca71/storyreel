import xml.etree.ElementTree as ET

from storyreel.export import export_fcpxml
from storyreel.render import Renderer


def test_export_places_shots_on_timeline(project):
    Renderer(project, "draft", takes=1, log=lambda m: None).run()
    out, notes = export_fcpxml(project)
    assert notes == []
    root = ET.parse(out).getroot()
    spine = root.find(".//spine")
    clips = [el for el in spine if el.tag == "asset-clip"]
    assert [c.get("name") for c in clips] == ["S01", "S02", "S03"]
    assert [c.get("offset") for c in clips] == ["0s", "135/30s", "8s"]
    assert [c.get("duration") for c in clips] == ["135/30s", "105/30s", "4s"]
    narration = clips[0].find("asset-clip")
    assert narration.get("ref") == "narration" and narration.get("lane") == "-1"
    for rep in root.iter("media-rep"):
        assert rep.get("src").startswith("file://")


def test_export_leaves_gaps_for_missing_shots(project):
    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lambda m: None).run()
    out, notes = export_fcpxml(project)
    assert any("S03" in n for n in notes)
    spine = ET.parse(out).getroot().find(".//spine")
    assert [el.tag for el in spine][:2] == ["asset-clip", "gap"]


def test_music_runs_under_the_whole_film_cut_to_its_length(project, project_dir):
    import subprocess

    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=60", "-ac", "2",
                    "-ar", "48000", str(project_dir / "music.mp3")], check=True)
    project.config["music_file"] = "music.mp3"
    project.config["audio_file"] = None
    Renderer(project, "draft", takes=1, log=lambda m: None).run()
    out, notes = export_fcpxml(project)
    spine = ET.parse(out).getroot().find(".//spine")
    music = [c for c in spine[0] if c.get("ref") == "music"]
    assert len(music) == 1 and music[0].get("lane") == "-2"
    assert music[0].get("duration") == "12s"  # the shots end at 12 s; the 60 s track is cut there
    assert not any("music" in n for n in notes)


def test_export_uses_only_the_current_version_of_each_shot(project):
    import xml.etree.ElementTree as ET2

    Renderer(project, "draft", takes=2, shot_ids=["S01"], log=lambda m: None).run()
    old_take2 = [j for j in project.state.succeeded("S01", "draft") if j["take"] == 2][0]
    project.state.pick("S01", "draft", old_take2["key"])
    Renderer(project, "final", shot_ids=["S01"], log=lambda m: None).run()  # an old 1080P version too

    shot = project.shot("S01")
    shot.end = 10.0  # the shot changes: now 10 seconds
    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lambda m: None).run()

    from storyreel.export import choose_take
    job = choose_take(project, shot, "best")
    assert job["pass"] == "draft" and job["duration"] == 10 and job["take"] == 1

    out, notes = export_fcpxml(project)
    first = ET2.parse(out).getroot().find(".//spine")[0]
    assert first.get("name") == "S01" and first.get("duration") == "10s"


def test_export_finds_practice_takes_when_the_project_is_set_to_alibaba(project):
    project.config["wan"]["backend"] = "alibaba"
    Renderer(project, "draft", takes=1, shot_ids=["S01"], backend="fake", log=lambda m: None).run()
    from storyreel.export import choose_take
    assert choose_take(project, project.shot("S01"), "best") is not None


def test_clip_name_shows_the_narration_line():
    from storyreel.export import clip_name
    from storyreel.project import Shot

    assert clip_name(Shot(id="S04", start=0, end=4, text="בלילה הסערה כיבתה את האור.")) == \
        "S04 בלילה הסערה כיבתה את האור."
    long = Shot(id="S13", start=0, end=4, text="״האור הזה שלי״, אמרה מירה. ״כל ספינה שעוברת כאן רואה אותו, גם בלילה״")
    assert clip_name(long) == "S13 ״האור הזה שלי״, אמרה מירה. ״כל ספינה…"
    assert clip_name(Shot(id="S01", start=0, end=4)) == "S01"


def test_export_puts_clips_under_fixed_names_and_a_new_pick_replaces_one(project, project_dir):
    from storyreel.export import update_edit_clip

    Renderer(project, "draft", takes=2, log=lambda m: None).run()
    assert update_edit_clip(project, "S01") == project_dir / "edit" / "S01.mp4"  # works before any export too
    out, _ = export_fcpxml(project)
    xml = out.read_text()
    edit = project_dir / "edit"
    assert sorted(p.name for p in edit.glob("*.mp4")) == ["S01.mp4", "S02.mp4", "S03.mp4"]
    assert (edit / "S01.mp4").resolve().as_uri() in xml and "/renders/" not in xml  # the timeline uses the fixed names
    take1 = next(j for j in project.state.succeeded("S01", "draft") if j["take"] == 1)
    take2 = next(j for j in project.state.succeeded("S01", "draft") if j["take"] == 2)
    assert (edit / "S01.mp4").read_bytes() == project.path(take1["file"]).read_bytes()
    # The author fixes S01 by picking take 2: its clip is replaced in place, nothing else changes.
    before = (edit / "S02.mp4").stat().st_mtime_ns
    project.state.pick("S01", "draft", take2["key"])
    assert update_edit_clip(project, "S01") == edit / "S01.mp4"
    assert (edit / "S01.mp4").read_bytes() == project.path(take2["file"]).read_bytes()
    assert (edit / "S02.mp4").stat().st_mtime_ns == before
    # ...and picking take 1 again brings it back
    project.state.pick("S01", "draft", take1["key"])
    update_edit_clip(project, "S01")
    assert (edit / "S01.mp4").read_bytes() == project.path(take1["file"]).read_bytes()


def test_each_format_has_its_own_clip_folder(project, project_dir):
    from storyreel.export import edit_folder

    assert edit_folder(project) == project_dir / "edit"
    assert edit_folder(project, "720P", "9:16") == project_dir / "edit-9x16-720P"


def test_rendering_a_fixed_shot_updates_its_clip_once_exported(project, project_dir):
    Renderer(project, "draft", takes=1, log=lambda m: None).run()
    export_fcpxml(project)
    old = (project_dir / "edit" / "S01.mp4").read_bytes()
    project.shot("S01").action = "runs"  # the author fixes S01 and renders it again
    project.save_shots()
    from storyreel.project import Project

    fixed = Project(project_dir)
    lines = []
    Renderer(fixed, "draft", takes=1, shot_ids=["S01"], log=lines.append).run()
    new = next(j for j in fixed.state.succeeded("S01", "draft") if j["prompt"] and "runs" in j["prompt"])
    clip = project_dir / "edit" / "S01.mp4"  # practice clips are identical, so compare which file it came from
    assert clip.stat().st_mtime == fixed.path(new["file"]).stat().st_mtime and len(old) == clip.stat().st_size
    assert any("in DaVinci's folder: edit/S01.mp4" in l for l in lines)


def test_own_photo_shot_is_not_generated_and_goes_on_the_timeline(project, project_dir):
    import shutil
    import subprocess

    import yaml

    from storyreel import media
    from storyreel.project import Project

    photo = project_dir / "photos" / "grandpa.jpg"  # a portrait photo, like a phone picture
    photo.parent.mkdir()
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=c=orange:s=300x400",
                    "-frames:v", "1", str(photo)], check=True)
    data = yaml.safe_load((project_dir / "shots.yaml").read_text())
    data["shots"][1]["own"] = "photos/grandpa.jpg"
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(data))
    project = Project(project_dir)

    renderer = Renderer(project, "draft", takes=1, log=lambda m: None)
    assert [s.id for s in renderer.shots] == ["S01", "S03"]  # S02 costs nothing
    assert [s.id for s in renderer.own_shots] == ["S02"]  # and the plan says where it went
    from storyreel.app.api import App
    plan = App(project_dir.parent).plan(str(project_dir), shots=["S02"])
    assert plan["new"] == 0 and plan["own"] == 1 and [i["status"] for i in plan["items"]] == ["own"]
    renderer.run()
    out, notes = export_fcpxml(project)
    assert notes == []
    clips = [el for el in ET.parse(out).getroot().find(".//spine") if el.tag == "asset-clip"]
    assert [c.get("name") for c in clips] == ["S01", "S02", "S03"]
    assert clips[1].get("duration") == "105/30s"
    info = media.probe(project_dir / "edit" / "S02.mp4")
    assert (info["width"], info["height"]) == (1920, 1080) and abs(info["duration"] - 3.5) < 0.1
    made = (project_dir / "edit" / "S02.mp4").stat().st_mtime
    export_fcpxml(project)
    assert (project_dir / "edit" / "S02.mp4").stat().st_mtime == made  # not made again


def test_clips_keep_their_own_frame_rate_on_a_25fps_timeline(project, project_dir):
    import yaml

    from storyreel.project import Project

    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["fps"] = 25
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    project = Project(project_dir)
    Renderer(project, "draft", takes=1, log=lambda m: None).run()
    out, _ = export_fcpxml(project)
    root = ET.parse(out).getroot()
    formats = {f.get("id"): f.get("frameDuration") for f in root.iter("format")}
    seq = root.find(".//sequence")
    assert formats[seq.get("format")] == "1/25s"  # the timeline
    clip_formats = {formats[a.get("format")] for a in root.iter("asset") if a.get("format")}
    assert clip_formats == {"1/30s"}  # Wan's clips are 30fps and say so


def test_movie_joins_the_shots_with_the_narration(project, project_dir):
    from storyreel import media
    from storyreel.export import make_movie

    Renderer(project, "draft", takes=1, shot_ids=["S01", "S03"], log=lambda m: None).run()  # S02 has no take
    out, notes = make_movie(project)
    assert out == project_dir / f"{project_dir.name}.mp4"
    assert any("S02" in n for n in notes)  # black where the take is missing
    info = media.probe(out)
    narration = media.probe(project.path(project.config["audio_file"]))["duration"]
    assert info["has_video"] and info["has_audio"]
    assert abs(info["duration"] - max(narration, project.shots[-1].end)) < 0.2
