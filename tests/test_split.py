from storyreel.split import Cue, group, parse_subtitles, to_shots

SRT = """1
00:00:00,500 --> 00:00:02,000
First line.

2
00:00:02,000 --> 00:00:03,000
short

3
00:00:03,000 --> 00:00:06,000
second sentence ends here.

4
00:00:09,000 --> 00:00:30,000
a very long cue that has to be split into several shots because it is too long
"""


def test_parse_srt_and_vtt():
    cues = parse_subtitles(SRT)
    assert [round(c.start, 1) for c in cues] == [0.5, 2.0, 3.0, 9.0]
    vtt = "WEBVTT\n\n00:01.000 --> 00:02.500\n<i>hello</i>\n"
    assert parse_subtitles(vtt)[0].text == "hello"
    assert parse_subtitles(vtt)[0].end == 2.5


def test_group_covers_timeline_without_holes():
    groups = group(parse_subtitles(SRT), min_s=4, max_s=10)
    assert groups[0].start == 0
    for a, b in zip(groups, groups[1:]):
        assert abs(a.end - b.start) < 1e-6
    assert all(g.duration <= 10 + 1e-6 for g in groups)
    # sentence end after >= 4s closes the first shot
    assert groups[0].text.endswith("ends here.")


def test_long_cue_is_split():
    groups = group([Cue(0, 25, "one two three four five six")], min_s=4, max_s=10)
    assert len(groups) == 3
    assert " ".join(g.text for g in groups) == "one two three four five six"


def test_shot_ids():
    shots = to_shots([Cue(0, 5, "a"), Cue(5, 9, "b")])
    assert [s.id for s in shots] == ["S01", "S02"]


def test_transcribing_reports_progress(monkeypatch, tmp_path):
    import sys
    import types

    from storyreel import split

    class Model:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, audio, language=None, vad_filter=True):
            seg = lambda a, b, t: types.SimpleNamespace(start=a, end=b, text=t)  # noqa: E731
            return iter([seg(0, 4, " one "), seg(4, 70, "two"), seg(70, 72, " ")]), types.SimpleNamespace(duration=90.0)

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr(split, "_decode", lambda path: None)
    seen = []
    cues = split.transcribe(tmp_path / "x.m4a", progress=seen.append)
    assert [c.text for c in cues] == ["one", "two"]
    assert "speech model" in seen[0] and seen[-2:] == ["Transcribed 1:10 of 1:30", "Transcribed 1:12 of 1:30"]


TEXT = "חזרתי לתא. היום חקירות!\nעל אמת שלי, רבת׳ סמישו… פניתי בנימוס"
HEARD = [(0.5, 1.0, "חזרתי"), (1.0, 1.6, "לתח"), (2.0, 2.6, "היום"), (2.6, 3.3, "חקירות"), (4.0, 4.4, "על"),
         (4.4, 5.0, "אמיתה"), (5.0, 5.4, "שלי"), (5.6, 6.4, "רבת"), (6.4, 7.0, "סמישו"), (7.5, 8.2, "פניתי"),
         (8.2, 9.0, "בנימוס")]


def test_your_text_is_timed_from_the_recording_even_where_it_was_misheard():
    from storyreel.split import align_script, script_sentences

    sentences = script_sentences(TEXT)
    assert sentences == ["חזרתי לתא.", "היום חקירות!", "על אמת שלי, רבת׳ סמישו…", "פניתי בנימוס"]
    cues = align_script(sentences, HEARD)
    assert [c.text for c in cues] == sentences  # the lines are your text, not what was heard
    assert [round(c.start) for c in cues] == [1, 2, 4, 8] and all(a.end <= b.start for a, b in zip(cues, cues[1:]))


def test_without_transcription_the_text_is_spread_by_length(monkeypatch, tmp_path):
    from storyreel import split

    def missing(*args, **kwargs):
        raise split.WhisperMissing("not installed")
        yield  # noqa: unreachable: makes this a generator, like the real one

    monkeypatch.setattr(split, "_whisper", missing)
    monkeypatch.setattr("storyreel.media.probe", lambda path: {"duration": 9.0})
    seen = []
    cues = split.split_script(TEXT, tmp_path / "x.m4a", progress=seen.append)
    assert len(cues) == 4 and cues[0].start == 0 and abs(cues[-1].end - 9.0) < 1e-9
    assert "by its length" in seen[0]


def test_split_script_uses_the_word_timings(monkeypatch, tmp_path):
    import types

    from storyreel import split

    def heard(audio, model_size, language, progress, **options):
        assert options["word_timestamps"] and "initial_prompt" not in options  # a text hint makes Whisper skip the opening
        words = [types.SimpleNamespace(start=a, end=b, word=w) for a, b, w in HEARD]
        yield types.SimpleNamespace(start=0.5, end=9.0, text="", words=words)

    monkeypatch.setattr(split, "_whisper", heard)
    monkeypatch.setattr("storyreel.media.probe", lambda path: {"duration": 9.5})
    cues = split.split_script(TEXT, tmp_path / "x.m4a", language="he")
    assert [round(c.start) for c in cues] == [1, 2, 4, 8]


def test_whisper_numbers_save_as_plain_numbers(project_dir):
    import pytest

    np = pytest.importorskip("numpy")  # installed with transcription

    from storyreel.project import Project
    from storyreel.split import align_script, group, to_shots

    heard = [(np.float64(a), np.float64(b), w) for a, b, w in HEARD]  # what Whisper really returns
    project = Project(project_dir)
    project.shots = to_shots(group(align_script(["חזרתי לתא.", "היום חקירות!"], heard)))
    project.save_shots()  # numpy numbers here used to fail: "truth value of an empty array is ambiguous"
    assert all(type(s.start) is float for s in Project(project_dir).shots)


def test_nothing_heard_shares_the_recording_by_length():
    from storyreel.split import align_script

    cues = align_script(["one two three.", "four five six."], [], duration=10.0)
    assert [(c.start, round(c.end, 3)) for c in cues] == [(0.0, 5.0), (5.0, 10.0)]


def test_one_shot_per_subtitle_line():
    from storyreel.split import per_line

    cues = [Cue(1.2, 3.0, "שורה ראשונה"), Cue(4.0, 5.0, "קצרה"), Cue(5.0, 27.0, " ".join(f"w{i}" for i in range(30))),
            Cue(30.0, 33.0, "אחרונה"), Cue(33.0, 34.0, "  ")]
    shots, long_lines = per_line(cues, max_s=10.0)
    # nothing joined; silences go to the line before; the first starts at 0; the 22 s line is cut in three
    assert [(round(s.start, 2), round(s.end, 2)) for s in shots] == \
        [(0.0, 4.0), (4.0, 5.0), (5.0, 13.33), (13.33, 21.67), (21.67, 30.0), (30.0, 33.5)]
    assert shots[1].text == "קצרה" and long_lines == [3] and all(s.text for s in shots)
