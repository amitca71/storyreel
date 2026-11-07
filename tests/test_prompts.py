import pytest
import yaml

from storyreel import media

from storyreel.project import Project, ProjectError
from storyreel.prompts import build_request, request_duration


def test_refs_mode_numbers_images(project):
    req = build_request(project, project.shot("S01"), "draft", 1)
    assert req.mode == "refs"
    assert [m["type"] for m in req.body["input"]["media"]] == ["reference_image", "reference_image"]
    assert "Me: Curly hair. (as shown in Image 1)" in req.prompt
    assert "Image 2: style reference only" in req.prompt
    assert req.body["parameters"] == {
        "resolution": "480P", "ratio": "16:9", "duration": 5, "seed": req.seed,
        "audio": False, "prompt_extend": False, "watermark": False,
    }
    assert req.body["input"]["media"][0]["url"].startswith("data:image/png;base64,")


def test_takes_get_different_seeds_and_keys(project):
    a = build_request(project, project.shot("S01"), "draft", 1)
    b = build_request(project, project.shot("S01"), "draft", 2)
    assert b.seed == a.seed + 1 and a.key != b.key
    assert a.key == build_request(project, project.shot("S01"), "draft", 1).key


def test_keyframe_mode_uses_first_frame_only(project):
    req = build_request(project, project.shot("S03"), "draft", 1)
    assert req.mode == "keyframe"
    assert [m["type"] for m in req.body["input"]["media"]] == ["first_frame"]
    assert req.body["parameters"]["ratio"] == "adaptive"


def test_chain_needs_previous_frame(project, project_dir):
    with pytest.raises(ProjectError):
        build_request(project, project.shot("S02"), "draft", 1)
    req = build_request(project, project.shot("S02"), "draft", 1, first_frame="refs/key.png")
    assert req.mode == "chain"
    assert "continues directly" in req.prompt


def test_image_change_changes_cache_key(project, project_dir):
    from tests.conftest import make_image

    before = build_request(project, project.shot("S01"), "draft", 1).key
    make_image(project_dir / "refs/me.png", "red")
    assert build_request(project, project.shot("S01"), "draft", 1).key != before


def test_duration_rounds_up_within_limits(project):
    s = project.shot("S01")
    assert request_duration(s) == 5
    s.end = 0.5
    assert request_duration(s) == 2
    s.end = 45
    assert request_duration(s) == 30


def test_shot_can_generate_its_own_sound(project):
    shot = project.shot("S01")
    silent = build_request(project, shot, "draft", 1)
    assert silent.body["parameters"]["audio"] is False and "Sound:" not in silent.prompt

    shot.sound = "ecstatic Hasidic music with clarinet and clapping"
    assert build_request(project, shot, "draft", 1).warnings  # sound without audio is flagged

    shot.audio = True
    loud = build_request(project, shot, "draft", 1)
    assert loud.body["parameters"]["audio"] is True
    assert "Sound: ecstatic Hasidic music with clarinet and clapping" in loud.prompt
    assert loud.key != silent.key and not loud.warnings


def test_action_points_each_character_at_their_images(project):
    from storyreel.prompts import name_variants

    assert name_variants("Me (the narrator)")[:2] == ["Me (the narrator)", "the narrator"]
    assert "sister" in name_variants("My sister") and "Jonas" in name_variants("Uncle Jonas")
    assert "ferryman" in name_variants("The ferryman")

    shot = project.shot("S01")
    shot.action = "Me walks past a street sign."  # the bare word "me" is too common to link
    assert "Action: Me walks past a street sign." in build_request(project, shot, "draft", 1).prompt

    project.config["characters"]["me"]["name"] = "Dana"
    shot.action = "Dana waves at dana's friend, then Dana leaves."
    req = build_request(project, shot, "draft", 1)
    assert "Action: Dana (Image 1) waves at dana's friend, then Dana leaves." in req.prompt

    project.config["characters"]["me"]["name"] = "Me (the narrator)"
    shot.action = "The narrator laughs."
    assert "Action: The narrator (Image 1) laughs." in build_request(project, shot, "draft", 1).prompt


def test_warns_before_sending_words_the_content_filter_refuses(project):
    from storyreel.prompts import risky_words

    assert risky_words("Yudonazi dances") == ["nazi"]
    assert risky_words("He looks more Ashkenazi than me") == []
    assert risky_words("A violent man") == ["violent"] and risky_words("a skilled cook") == []
    project.config["characters"]["me"]["name"] = "Yudonazi"
    req = build_request(project, project.shot("S01"), "draft", 1)
    assert any("'nazi'" in w and "content filter" in w for w in req.warnings)


def test_small_images_are_enlarged_to_wans_minimum(project, project_dir):
    import base64
    import subprocess

    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:size=200x554",
                    "-frames:v", "1", str(project_dir / "refs/me.png")], check=True)
    req = build_request(project, project.shot("S01"), "draft", 1)
    data = req.body["input"]["media"][0]["url"].split(",", 1)[1]
    out = project_dir / "check.png"
    out.write_bytes(base64.b64decode(data))
    info = media.probe(out)
    assert min(info["width"], info["height"]) >= 240
    assert abs(info["width"] / info["height"] - 200 / 554) < 0.02


def test_location_can_replace_style_frames(project):
    from storyreel.prompts import reference_images

    shot = project.shots[0]
    loc = shot.location
    before = [l for l, _ in reference_images(project, shot)]
    assert "style" in before
    project.config["locations"][loc]["style_images"] = []
    assert "style" not in [l for l, _ in reference_images(project, shot)]


def _two_pictures(project_dir, setting=None, pictures=None):
    from tests.conftest import make_image

    make_image(project_dir / "refs/me_profile.png", "red")
    make_image(project_dir / "refs/me_body.png", "purple")
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["characters"]["me"]["images"] = ["refs/me.png", "refs/me_profile.png", "refs/me_body.png"]
    if setting:
        cfg["character_pictures"] = setting
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    if pictures is not None:
        shots = yaml.safe_load((project_dir / "shots.yaml").read_text())
        shots["shots"][0]["pictures"] = pictures
        (project_dir / "shots.yaml").write_text(yaml.safe_dump(shots))
    return Project(project_dir)


def _sent(project):
    return [p for p in build_request(project, project.shot("S01"), "draft", 1).images if "/me" in p or p.startswith("refs/me")]


def test_only_the_main_picture_goes_by_default(project_dir):
    assert _sent(_two_pictures(project_dir)) == ["refs/me.png"]


def test_every_picture_goes_with_character_pictures_all(project_dir):
    assert _sent(_two_pictures(project_dir, "all")) == ["refs/me.png", "refs/me_profile.png", "refs/me_body.png"]


def test_a_shot_chooses_its_own_pictures(project_dir):
    project = _two_pictures(project_dir, pictures={"me": ["me_body.png", "refs/me_profile.png"]})
    assert _sent(project) == ["refs/me_body.png", "refs/me_profile.png"]
    assert project.shot("S01").to_dict()["pictures"] == {"me": ["me_body.png", "refs/me_profile.png"]}
    assert "pictures" not in project.shot("S02").to_dict()


def test_a_missing_picture_is_named(project_dir):
    with pytest.raises(ProjectError, match="me has no picture called nope.png"):
        _two_pictures(project_dir, pictures={"me": ["nope.png"]})
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["character_pictures"] = "some"
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    shots = yaml.safe_load((project_dir / "shots.yaml").read_text())
    shots["shots"][0].pop("pictures")
    (project_dir / "shots.yaml").write_text(yaml.safe_dump(shots))
    with pytest.raises(ProjectError, match="character_pictures must be main"):
        Project(project_dir)


def test_prose_prompt_reads_like_a_shot_description(project_dir):
    cfg = yaml.safe_load((project_dir / "project.yaml").read_text())
    cfg["prompt_format"] = "prose"
    cfg["style"]["text"] = "Hand-inked comic. Muted colours. No photorealism, no 3D."
    cfg["style"]["rules"] = "Keep everyone on-model. No captions or logos."
    cfg["wan"]["negative_prompt"] = "blurry face, 3D"
    (project_dir / "project.yaml").write_text(yaml.safe_dump(cfg))
    project = Project(project_dir)
    project.shot("S02").action = "Something else entirely."
    shot = project.shot("S03")
    shot.characters, shot.location, shot.mode, shot.keyframe = ["me"], "street", "refs", None
    shot.action, shot.camera = "Me waves. Action, in order. First, she turns. Second, she smiles.", "medium shot, eye level, static"
    req = build_request(project, shot, "draft", 1)
    paragraphs = req.prompt.split("\n\n")
    assert paragraphs[0] == "Hand-inked comic. Muted colours. Night street."
    assert paragraphs[1].startswith("In the shot: Me: Curly hair. (As in Image 1.)")
    assert paragraphs[-2].startswith("Me waves. Action, in order.")
    assert paragraphs[-1] == "Medium shot, eye level, static. Keep everyone on-model."
    assert "Style:" not in req.prompt and "Continuity" not in req.prompt and "Something else" not in req.prompt
    assert "photorealism" not in req.prompt and "No " not in req.prompt
    assert req.body["input"]["negative_prompt"] == "blurry face, 3D, photorealism, captions, logos"


def test_labelled_prompts_stay_as_they_were(project):
    req = build_request(project, project.shot("S01"), "draft", 1)
    assert req.prompt.startswith("Style: ") and "\nAction: " in req.prompt and "negative_prompt" not in req.body["input"]


def test_a_no_sentence_keeps_what_comes_after_its_semicolon():
    from storyreel.prompts import split_negatives

    text, items = split_negatives("Keep Dror on-model. No captions or writing on screen; book pages show only symbols.")
    assert items == ["captions", "writing on screen"]
    assert text == "Keep Dror on-model. Book pages show only symbols."
