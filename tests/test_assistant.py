import json
import time

import pytest

from tests.conftest import make_image
from storyreel.app.api import App, AppError
from storyreel.assistant import Assistant, _for_model
from storyreel.workspace import load_yaml, save_yaml


def call(tool, **args):
    return {"id": f"c-{tool}-{time.monotonic_ns()}", "type": "function",
            "function": {"name": tool, "arguments": json.dumps(args)}}


class Script:
    """A pretend writing AI: answers each request with the next scripted reply, and keeps what it was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def __call__(self, messages, tools):
        self.sent.append(messages)
        assert tools, "the assistant always offers its tools"
        return self.replies.pop(0)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("STORYREEL_FAKE_DELAY", "0")
    return App(tmp_path / "films")


def use(app, script, vision=None):
    app._assistant = Assistant(app, chat=script, vision=vision or (lambda path, q: "a girl with long dark curls"))
    return app._assistant


def wait(app, job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        job = app.job(job_id)
        if job["status"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("the job didn't finish")


def test_the_whole_job_from_the_chat(app, tmp_path):
    shots = [
        {"id": "S01", "start": 0, "end": 4.5, "scene": 1, "text": "פתיחה", "characters": [],
         "location": "hall", "camera": "wide shot, low angle, slow tilt up",
         "instruction": "צדפה ענקית יורדת מהתקרה",
         "action": "In the grand hall, a giant pearly seashell descends from the ceiling."},
        {"id": "S02", "start": 4.5, "end": 10, "scene": 1, "text": "רומי יוצאת", "characters": ["romi"],
         "location": "hall", "camera": "medium shot, low angle, static",
         "instruction": "רומי יוצאת מהצדפה", "action": "Romi rises out of the open shell, arms raised."},
    ]
    script = Script(
        {"content": "", "tool_calls": [call("new_series", name="Romi")]},
        {"content": "", "tool_calls": [
            call("set_style", path="Romi", text="A classic illustrated storybook."),
            call("set_character", path="Romi", key="romi", name="Romi",
                 description="A girl of 12 with long dark wavy hair.", story="The bat mitzvah girl."),
            call("set_location", path="Romi", key="hall", description="A grand party hall.")]},
        {"content": "יצרתי את הסדרה. יש לך תמונה של רומי?"},
        # the next turn: a photo
        {"content": "", "tool_calls": [call("describe_photo", file="FILE"),
                                       call("add_character_picture", path="Romi", key="romi", file="FILE", main=True)]},
        {"content": "שמתי את התמונה על רומי."},
        # the next turn: an episode, its shots, and a proposal to make the videos
        {"content": "", "tool_calls": [call("new_episode", series="Romi", name="The shell")]},
        {"content": "", "tool_calls": [call("set_shots", path="Romi/The shell", shots=shots),
                                       call("propose_render", path="Romi/The shell", **{"pass": "draft"})]},
        {"content": "הכנתי שני צילומים. לאשר?"},
    )
    a = use(app, script)
    out = app.assistant_send("סרט לבת מצווה של רומי", page="#/")
    assert out["messages"][-1] == {"role": "assistant", "text": "יצרתי את הסדרה. יש לך תמונה של רומי?"}
    assert out["changed"]
    series = app.workspace / "Romi"
    bible = load_yaml(series / "series.yaml")
    assert bible["characters"]["romi"]["description"].startswith("A girl of 12")
    assert bible["style"]["text"] == "A classic illustrated storybook."
    assert bible["locations"]["hall"]["name"] == "Hall"
    # what the model was sent: its system prompt, and the page the person is on
    assert script.sent[0][0]["role"] == "system" and "[the person is looking at: #/]" in script.sent[0][1]["content"]

    photo = tmp_path / "romi.jpg"
    make_image(photo)
    attached = app.assistant_attach("romi photo.jpg", photo.read_bytes())
    for r in script.replies[:2]:
        for c in r.get("tool_calls", []):
            c["function"]["arguments"] = c["function"]["arguments"].replace("FILE", attached["file"])
    out = app.assistant_send("הנה רומי", files=[attached["file"]])
    images = load_yaml(series / "series.yaml")["characters"]["romi"]["images"]
    assert images == ["refs/characters/romi/romi_photo.jpg"] and (series / images[0]).exists()
    assert out["messages"][-2]["files"] == [attached["file"]]  # the page shows the attachment

    # set_shots, then a proposal; nothing is made until the person approves
    data = load_yaml(series / "series.yaml")
    data["wan"]["backend"] = "fake"
    save_yaml(series / "series.yaml", data)
    out = app.assistant_send("בואי נעשה את הצדפה")
    saved = load_yaml(series / "The shell" / "shots.yaml")["shots"]
    assert [s["written_from"] for s in saved] == [s["instruction"] for s in shots]  # the actions are current
    proposal = [m for m in out["messages"] if m["role"] == "proposal"][-1]
    assert proposal["status"] == "waiting" and proposal["kind"] == "render" and "2 videos" in proposal["title"]
    assert not app.jobs  # nothing started

    done = app.assistant_approve(proposal["id"])
    assert [m for m in done["messages"] if m["role"] == "proposal"][-1]["videos"] == 2
    job = wait(app, done["job"]["id"])
    assert job["status"] == "done"
    shown = [m for m in app.assistant_history()["messages"] if m["role"] == "proposal"][-1]
    assert shown["job_status"] == "done"  # a reloaded page knows the run has ended
    assert [m for m in done["messages"] if m["role"] == "proposal"][-1]["status"] == "approved"
    with pytest.raises(AppError, match="already done"):
        app.assistant_approve(proposal["id"])  # one approval, one run


def test_a_mistake_goes_back_to_the_model_and_the_turn_goes_on(app):
    app.new_series("Film")
    app.new_episode("One", "Film")
    script = Script(
        {"content": "", "tool_calls": [call("set_shots", path="Film/One", shots=[
            {"id": "S01", "start": 0, "end": 4, "characters": ["nobody"], "action": "x"}])]},
        {"content": "אין דמות כזו, אוסיף אותה קודם."},
    )
    use(app, script)
    out = app.assistant_send("צילום אחד")
    error = json.loads(script.sent[1][-1]["content"])
    assert "no character called nobody" in error["error"]
    assert out["messages"][-1]["text"] == "אין דמות כזו, אוסיף אותה קודם."


def test_update_shots_keeps_the_others_and_drops_a_stale_action(app):
    app.new_series("Film")
    app.new_episode("One", "Film")
    app.save_shots("Film/One", [
        {"id": "S01", "start": 0, "end": 4, "instruction": "א", "action": "A.", "written_from": "א"},
        {"id": "S02", "start": 4, "end": 8, "instruction": "ב", "action": "B.", "written_from": "ב"}])
    script = Script({"content": "", "tool_calls": [call("update_shots", path="Film/One", shots=[
        {"id": "S02", "instruction": "ב חדש"}, {"id": "S03", "start": 8, "end": 12, "text": "עוד"}])]},
        {"content": "עודכן."})
    use(app, script)
    app.assistant_send("שנה את השני")
    saved = {s["id"]: s for s in app.episode("Film/One")["shots"]}
    assert list(saved) == ["S01", "S02", "S03"]
    assert saved["S01"].get("written_from") == "א"
    assert saved["S02"]["instruction"] == "ב חדש" and not saved["S02"].get("written_from")  # written again later


def test_decline_reset_and_what_the_model_is_sent(app):
    app.new_series("Film")
    script = Script({"content": "", "tool_calls": [call("set_character", path="Film", key="dad", name="Dad"),
                                                   call("suggest_picture", path="Film", kind="character", key="dad")]},
                    {"content": "לצייר?"})
    use(app, script)
    out = app.assistant_send("צייר את אבא")
    p = [m for m in out["messages"] if m["role"] == "proposal"][-1]
    assert p["kind"] == "character" and p["status"] == "waiting"
    out = app.assistant_decline(p["id"])
    assert out["messages"][-1]["text"].startswith("✗")
    assert [m["role"] for m in out["messages"]] == ["user", "assistant", "proposal", "user"]
    assert app.assistant_reset() == {"messages": []}
    # a window never starts with a tool result, and page-only entries are left out
    msgs = [{"role": "tool", "content": "x"}, {"role": "proposal", "id": "p"}, {"role": "user", "content": "hi"}]
    assert _for_model(msgs) == [{"role": "user", "content": "hi"}]


def test_attachments_are_checked(app):
    with pytest.raises(AppError, match="attach a photo"):
        app.assistant_attach("notes.exe", b"x")
    with pytest.raises(AppError, match="write something"):
        app.assistant_send("  ")


def test_the_same_proposal_shows_once_and_a_looping_model_stops(app, monkeypatch):
    app.new_series("Film")
    monkeypatch.setattr("storyreel.assistant.MAX_ROUNDS", 3)
    again = {"content": "", "tool_calls": [call("suggest_picture", path="Film", kind="character", key="dad")]}
    script = Script({"content": "", "tool_calls": [call("set_character", path="Film", key="dad", name="Dad")]},
                    again, json.loads(json.dumps(again)))
    use(app, script)
    out = app.assistant_send("צייר את אבא")
    assert sum(m["role"] == "proposal" for m in out["messages"]) == 1
    assert "what next" in [m for m in out["messages"] if m["role"] == "assistant"][-1]["text"]
    assert out["messages"][-1]["role"] == "proposal"  # shown under the answer


def test_sound_for_one_shot(app):
    app.new_series("Film")
    app.new_episode("One", "Film")
    app.save_shots("Film/One", [{"id": "S01", "start": 0, "end": 5, "instruction": "צדפה נפתחת",
                                 "action": "A giant shell opens.", "written_from": "צדפה נפתחת"}])
    script = Script({"content": "", "tool_calls": [call("update_shots", path="Film/One", shots=[
        {"id": "S01", "audio": True, "sound": "a big shell opening with a magical chime, no music"}])]},
        {"content": "הוספתי צליל לצדפה."})
    use(app, script)
    app.assistant_send("שיהיה צליל כשהצדפה נפתחת")
    shot = app.episode("Film/One")["shots"][0]
    assert shot["audio"] is True and "magical chime" in shot["sound"]
    assert shot["written_from"] == "צדפה נפתחת"  # the action is still current
    prompt = app.plan("Film/One")["items"][0]["prompt"]
    assert "Sound: a big shell opening with a magical chime" in prompt


def test_an_episode_with_a_missing_character_still_opens(app):
    app.new_series("Film")
    app.save_bible("Film", {"characters": {"romi": {"name": "Romi", "description": "A girl.", "images": []}}})
    app.new_episode("Two", "Film")
    app.save_shots("Film/Two", [{"id": "S201", "start": 0, "end": 4, "characters": ["romi"], "action": "Romi dances."}])
    data = load_yaml(app.workspace / "Film" / "series.yaml")
    del data["characters"]["romi"]  # e.g. renamed or lost in the series file
    save_yaml(app.workspace / "Film" / "series.yaml", data)

    ep = app.episode("Film/Two")  # opens, and says what's wrong
    assert ep["shots"][0]["id"] == "S201"
    assert "character 'romi' is not defined" in ep["problems"][0]
    with pytest.raises(AppError, match="character 'romi' is not defined"):
        app.plan("Film/Two")  # nothing is made until it's fixed
    app.save_shots("Film/Two", [{"id": "S201", "start": 0, "end": 4, "characters": [], "action": "An empty floor."}])
    assert app.episode("Film/Two")["problems"] == []  # fixed from the page
    assert app.plan("Film/Two")["new"] == 1


def test_the_assistant_keeps_characters_in_the_series(app):
    app.new_series("Film")
    app.new_episode("Two", "Film")
    script = Script({"content": "", "tool_calls": [call("set_character", path="Film/Two", key="ido", name="Ido")]},
                    {"content": "הוספתי את עידו."})
    use(app, script)
    app.assistant_send("תוסיף את עידו")
    assert "ido" in load_yaml(app.workspace / "Film" / "series.yaml")["characters"]
    assert "characters" not in (load_yaml(app.workspace / "Film" / "Two" / "project.yaml") or {})


def test_photos_go_on_places_and_styles_and_old_pictures_come_off(app, tmp_path):
    series = app.new_series("Film")["path"]
    app.save_bible("Film", {
        "characters": {"romi": {"name": "Romi", "description": "A girl.", "images": []}},
        "locations": {"shop": {"name": "Shop", "description": "An aisle.", "images": ["refs/locations/shop_suggested_1.png"]}},
        "styles": {"noir": {"name": "Noir", "text": "Black and white.", "images": []}}})
    photo = tmp_path / "aisle.jpg"
    make_image(photo)
    files = [app.assistant_attach(n, photo.read_bytes())["file"] for n in ("aisle.jpg", "frame.jpg", "romi.jpg")]
    script = Script(
        {"content": "", "tool_calls": [
            call("add_picture", path="Film", kind="location", key="shop", file=files[0], replace=True),
            call("add_picture", path="Film", kind="style", key="noir", file=files[1]),
            call("add_character_picture", path="Film", key="romi", file=files[2]),
            call("remove_picture", path="Film", kind="character", key="romi", picture="romi.jpg"),
            call("remove_picture", path="Film", kind="location", key="shop", picture="nothing.png")]},
        {"content": "שמתי את התמונה על החנות."})
    use(app, script)
    app.assistant_send("זו התמונה של החנות", files=files)
    bible = load_yaml(f"{series}/series.yaml")
    assert bible["locations"]["shop"]["images"] == ["refs/locations/aisle.jpg"]  # the old drawn picture replaced
    assert bible["locations"]["shop"]["description"] == "An aisle."
    assert bible["styles"]["noir"]["images"] == ["refs/style/noir/frame.jpg"]
    assert bible["characters"]["romi"]["images"] == []  # added, then taken off
    assert "no picture called nothing.png" in json.loads(script.sent[1][-1]["content"])["error"]
