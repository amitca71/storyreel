"""Command line: storyreel <command> [options]. Run `storyreel -h` for the list."""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
from importlib import resources
from pathlib import Path

from .project import SHOTS_FILE, Project, ProjectError
from .prompts import resolve_mode


def _ids(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _write_env(root: Path) -> Path:
    env = root / ".env"
    if not env.exists():
        env.write_text("# API keys (this file stays on your computer)\nDASHSCOPE_API_KEY=\nOPENAI_API_KEY=\n", encoding="utf-8")
    return env


def cmd_init(args) -> None:
    from .workspace import create_episode

    root = Path(args.dir).expanduser()
    existed = {name: (root / name).exists() for name in ("project.yaml", "shots.yaml")}
    if args.series and not Path(args.series).expanduser().exists():
        raise ProjectError(f"series file not found: {Path(args.series).expanduser().resolve()} "
                           "(create it with `storyreel series <folder>`)")
    create_episode(root, Path(args.series) if args.series else None)
    for name, was in existed.items():
        print(f"{'kept existing' if was else 'wrote'} {root / name}")
    if args.series:
        print(f"\nNext: cd {root} and run `storyreel shot \"<describe the situation>\"`.")
    else:
        _write_env(root)
        print(f"\nNext: edit {root / 'project.yaml'} (run `storyreel setup` once if you haven't saved your API key yet), then run `storyreel split` or edit shots.yaml.")


def cmd_setup(args) -> None:
    """Saves the Alibaba settings once for this computer, so no project needs them."""
    import getpass

    from .project import user_env_file

    from .workspace import read_settings, save_settings

    path = user_env_file()
    current = read_settings()

    def ask(key: str, question: str, secret: bool = False, default: str = "") -> str:
        old = current.get(key) or default
        shown = (old[:4] + "…" + old[-4:] if len(old) > 10 else "set") if secret and old else old
        prompt = f"{question}" + (f" [{shown}]" if shown else "") + ": "
        value = getpass.getpass(prompt).strip() if secret else read_line(prompt)
        return value or old

    print(f"Saving your Alibaba Model Studio settings in {path} (only on this computer).")
    print("Press Enter to keep a value in [brackets].\n")
    values = {
        "DASHSCOPE_API_KEY": ask("DASHSCOPE_API_KEY", "API key (typing is hidden)", secret=True),
        "WAN_WORKSPACE_ID": ask("WAN_WORKSPACE_ID", "Workspace ID"),
        "WAN_REGION": ask("WAN_REGION", "Region", default="ap-southeast-1"),
    }
    save_settings(values)
    missing = [k for k in ("DASHSCOPE_API_KEY", "WAN_WORKSPACE_ID") if not values.get(k)]
    print(f"\nSaved. Every project on this computer now uses these settings."
          + (f" Still missing: {', '.join(missing)}." if missing else ""))


def cmd_series(args) -> None:
    from .workspace import create_series

    root = Path(args.dir).expanduser()
    existed = (root / "series.yaml").exists()
    dest = create_series(root)
    print(f"{'kept existing' if existed else 'wrote'} {dest}")
    _write_env(root)
    print(f"\nNext: fill in {dest} (style, characters). If you haven't yet, run `storyreel setup` once\n"
          f"to save your API key and workspace. Then start an episode: storyreel init {root / 'ep01'} --series {dest}")


def cmd_split(args) -> None:
    from . import split

    project = Project(args.project)
    if project.shots and not args.force:
        raise ProjectError(f"{SHOTS_FILE} already has {len(project.shots)} shots; pass --force to replace them")
    src = Path(args.source)
    if src.suffix.lower() in (".srt", ".vtt"):
        cues = split.parse_subtitles(src.read_text(encoding="utf-8-sig"))
    elif args.script:
        print("using the text for the narration lines, and the recording for their timing")
        cues = split.split_script(Path(args.script).read_text(encoding="utf-8"), src, args.whisper_model,
                                  args.language, progress=print)
    else:
        print(f"transcribing {src} with Whisper ({args.whisper_model})...")
        cues = split.transcribe(src, args.whisper_model, args.language, progress=print)
    cfg = project.config["split"]
    if args.per_line and src.suffix.lower() in (".srt", ".vtt"):
        groups, long_lines = split.per_line(cues, float(args.max or cfg["max_seconds"]))
        if long_lines:
            print(f"subtitle line(s) {', '.join(map(str, long_lines))} were too long and were cut into parts")
    else:
        groups = split.group(cues, float(args.min or cfg["min_seconds"]), float(args.max or cfg["max_seconds"]))
    project.shots = split.to_shots(groups)
    project.save_shots()
    for s in project.shots:
        print(f"{s.id}  {s.start:7.2f}–{s.end:7.2f}  ({s.duration:4.1f}s)  {s.text[:70]}")
    print(f"\n{len(project.shots)} shots written to {SHOTS_FILE}. Next: `storyreel direct` or edit the shots by hand.")


def cmd_direct(args) -> None:
    from .director import direct

    project = Project(args.project)
    changed = direct(project, overwrite=args.overwrite, shot_ids=_ids(args.shots))
    print(f"updated {len(changed)} shot(s): {', '.join(changed) or 'none'}. Review {SHOTS_FILE} before rendering.")


def cmd_prompts(args) -> None:
    from .director import write_prompts

    project = Project(args.project)
    ids = _ids(args.shots) or ([s.id for s in project.shots] if args.again else None)
    done = write_prompts(project, ids, again=args.again, log=print)
    if not done:
        print("every shot's prompt is up to date with its instruction (use --again to write them anew)")
        return
    for shot in project.select(done):
        print(f"\n{shot.id}  {shot.instruction or shot.text}\n  → {shot.action}" + (f"\n  camera: {shot.camera}" if shot.camera else ""))
    print(f"\nsaved to {SHOTS_FILE}; edit a prompt there if you like.")


def _renderer(args, project: Project):
    from .render import Renderer

    return Renderer(
        project, args.pass_name, takes=args.takes, shot_ids=_ids(args.shots),
        backend=_backend(args), budget=args.budget,
        resolution=args.resolution, ratio=args.ratio,
    )


def _print_plan(renderer) -> tuple[int, float]:
    from .prompts import request_duration

    items = renderer.plan()
    print(f"{'shot':6} {'take':>4}  {'mode':8} {'secs':>4} {'res':6} {'status':8} {'estimate':>9}  note")
    new, total = 0, 0.0
    for it in items:
        req = it.request
        mode = req.mode if req else ("ai" if it.shot.needs_prompt else "chain")
        secs = req.duration if req else request_duration(it.shot, float(renderer.wan_cfg.get("duration_pad") or 0))
        res = req.resolution if req else renderer.pass_cfg["resolution"]
        print(f"{it.shot.id:6} {it.take:>4}  {mode:8} {secs!s:>4} {res:6} {it.status:8} {it.estimate:9.2f}  {it.note}")
        if it.status in ("new", "waits"):
            new += 1
            total += it.estimate
    for shot in renderer.own_shots:
        print(f"{shot.id:6} {'':>4}  {'own':8} {shot.duration!s:>4} {'':6} {'own':8} {0:9.2f}  "
              f"your own photo or video: not generated, it goes on the timeline at Export ({shot.own})")
    cur = renderer.currency
    print(f"\n{new} new video(s), estimated {total:.2f} {cur}" + (" (simulated: fake backend)" if renderer.backend == "fake" else ""))
    if renderer.budget.limit:
        print(f"budget for this run: {renderer.budget.limit:.2f} {cur}")
    return new, total


def cmd_plan(args) -> None:
    project = Project(args.project)
    renderer = _renderer(args, project)
    _print_plan(renderer)
    if args.prompts:
        for shot in renderer.shots:
            try:
                prompt = renderer.requests_for(shot)[0].prompt
            except ProjectError as e:
                prompt = f"(not ready: {e})"
            if shot.needs_prompt:
                prompt = ("(the AI writes Wan's prompt from the shot's instruction when you render; "
                          "`storyreel prompts` writes it now so you can read it)")
            print(f"\n===== {shot.id}: the exact text sent to Wan =====\n{prompt}")


YES = ("y", "yes", "ט", "כן")  # ט is the y key on a Hebrew keyboard


def read_line(prompt: str) -> str:
    """Like input(), but text that isn't valid UTF-8 (e.g. half a Hebrew letter) doesn't crash."""
    print(prompt, end="", flush=True)
    line = sys.stdin.buffer.readline()
    if not line:
        raise EOFError
    return line.decode("utf-8", errors="replace").strip()


def ask_yes(prompt: str) -> bool:
    answer = read_line(prompt).lower()
    if answer and answer not in YES and answer not in ("n", "no", "מ", "לא"):
        print(f"(didn't understand {answer!r}; type y to go ahead)")
    return answer in YES


def _confirm_and_run(renderer, yes: bool) -> None:
    new, total = _print_plan(renderer)
    if new == 0:
        print("everything is already rendered. For another take of the same text: --takes 2 (or 3...).")
        return
    elif renderer.backend != "fake" and not yes:
        if not ask_yes("\nGenerate these videos? [y/N] "):
            print("cancelled")
            return
    print()
    result = renderer.run()
    print(f"\n{result['ok']} ready, {result['failed']} failed or skipped. Spent this run: {result['spent']:.2f} {result['currency']}"
          + (" (simulated)" if renderer.backend == "fake" else ""))
    if result["ok"]:
        print("Next: `storyreel review` to pick takes.")


def cmd_render(args) -> None:
    project = Project(args.project)
    renderer = _renderer(args, project)
    if not renderer.shots and renderer.own_shots:
        print(f"nothing to render: {', '.join(s.id for s in renderer.own_shots)} use your own photos or videos; "
              "`storyreel export` puts them on the timeline")
        return
    if not renderer.shots:
        print("nothing to render" + (" (the final pass needs picked draft takes first)" if renderer.seed_from else ""))
        return
    _confirm_and_run(renderer, args.yes)


def _next_ids(project: Project, n: int) -> list[str]:
    nums = [int(m.group(1)) for s in project.shots if (m := re.fullmatch(r"S(\d+)", s.id))]
    first = max(nums, default=0) + 1
    width = max(2, len(str(first + n - 1)))
    return [f"S{str(first + i).zfill(width)}" for i in range(n)]


def cmd_shot(args) -> None:
    from .director import write_shots
    from .project import Shot
    from .prompts import build_request
    from .render import Renderer

    project = Project(args.project)
    must = _ids(args.characters) or []
    unknown = [c for c in must if c not in project.config["characters"]]
    if unknown:
        raise ProjectError(f"unknown character(s) {unknown}; defined: {', '.join(project.config['characters']) or 'none'}")
    max_s = float(project.config["split"]["max_seconds"])
    count = max(1, math.ceil(args.seconds / max_s - 1e-9))
    print(f"writing {count} shot(s) with {project.config['llm'].get('model')}...")
    rows = write_shots(project, args.situation, count, must)

    start = max((s.end for s in project.shots), default=0.0)
    scenes = [s.scene for s in project.shots if isinstance(s.scene, int)]
    scene = max(scenes, default=0) + 1
    length = round(args.seconds / len(rows), 3)
    new = []
    for shot_id, row in zip(_next_ids(project, len(rows)), rows):
        shot = Shot(id=shot_id, start=round(start, 3), end=round(start + length, 3), scene=scene, text=args.situation, **row)
        start += length
        new.append(shot)
    project.shots.extend(new)
    project.save_shots()

    for shot in new:
        req = build_request(project, shot, args.pass_name, 1, backend=_backend(args))
        print(f"\n── {shot.id} ({shot.duration:.1f}s, {req.mode} mode, {len(req.images)} reference image(s)) ──\n{req.prompt}")
    ids = ",".join(s.id for s in new)
    print(f"\nsaved to {SHOTS_FILE}. To change it, edit the shot there and run `storyreel render --shots {ids}`.")
    if args.no_render:
        return
    print()
    renderer = Renderer(project, args.pass_name, takes=args.takes, shot_ids=[s.id for s in new],
                        backend=_backend(args), budget=args.budget)
    _confirm_and_run(renderer, args.yes)


def cmd_check(args) -> None:
    from .check import check_shot

    project = Project(args.project)
    shots = project.select(_ids(args.shots))
    print("Checking each shot's text with Alibaba's content filter (via the prompt-writing AI; costs almost nothing)...\n")
    bad = 0
    for shot in shots:
        result = check_shot(project, shot, args.pass_name)
        if result is None:
            print(f"{shot.id}  ok")
            continue
        bad += 1
        print(f"{shot.id}  REFUSED")
        if result:
            for part in result:
                print(f"      refused: {part[:220]}{'…' if len(part) > 220 else ''}")
        else:
            print("      no single part is refused on its own; it's the combination. Try removing one character.")
    print("\nAll clear." if not bad else
          f"\n{bad} shot(s) would be refused. Reword the parts above (in shots.yaml, or the character's "
          "name/description in series.yaml), then check again.")
    print("This filter is close to Wan's but not identical, so a shot marked ok can still, rarely, be refused.")


def cmd_review(args) -> None:
    from .review import serve

    serve(Project(args.project), port=args.port, open_browser=not args.no_browser)


def cmd_pick(args) -> None:
    project = Project(args.project)
    project.shot(args.shot)
    takes = [j for j in project.state.succeeded(args.shot, args.pass_name) if j.get("take") == args.take]
    if not takes:
        raise ProjectError(f"no finished {args.pass_name} take {args.take} for {args.shot}")
    job = max(takes, key=lambda j: j.get("created", 0))
    from .export import update_edit_clip

    project.state.pick(args.shot, args.pass_name, job["key"])
    print(f"{args.shot}: picked {args.pass_name} take {args.take} ({job['file']})")
    edit = update_edit_clip(project, args.shot)
    if edit:
        print(f"put it in {project.rel(edit)}: DaVinci's timeline shows the new take")


def cmd_status(args) -> None:
    from .render import current_choice, current_takes

    project = Project(args.project)
    state = project.state
    passes = list(project.config["passes"])
    print(f"{'shot':6} {'time':>15}  {'mode':8} " + " ".join(f"{p + ' (takes/using)':>20}" for p in passes))
    for s in project.shots:
        cols = []
        for p in passes:
            # Only takes of the shot as it is now, the same ones review and export use.
            done = current_takes(project, s, p)
            chosen = current_choice(project, s, p)
            mark = "*" if chosen and state.picked_key(s.id, p) == chosen["key"] else ""
            using = f"t{chosen['take']}{mark}" if chosen else "-"
            cols.append(f"{len(done)} / {using}".rjust(20))
        print(f"{s.id:6} {s.start:7.2f}–{s.end:7.2f}  {resolve_mode(project, s):8} " + " ".join(cols))
    totals: dict[tuple[str, str], float] = {}
    for j in state.jobs.values():
        if j.get("status") == "SUCCEEDED":
            k = (j.get("pass", "?"), j.get("backend", "?"))
            totals[k] = totals.get(k, 0) + float(j.get("cost") or 0)
    print("\n* = picked by you; otherwise take 1 is used. Takes of earlier versions of a shot aren't counted.")
    for (p, b), v in sorted(totals.items()):
        cur = project.currency(b if b != "?" else None)
        print(f"spent on {p} ({b}): {v:.2f} {cur}" + (" (simulated)" if b == "fake" else ""))


def cmd_show(args) -> None:
    from .render import Renderer, current_choice, current_takes

    project = Project(args.project)
    shot = project.shot(args.shot.upper())
    names = [project.config["characters"].get(k, {}).get("name", k) for k in shot.characters]
    print(f"{shot.id}  {shot.start:.2f}–{shot.end:.2f} ({shot.end - shot.start:.1f}s)  scene {shot.scene}  "
          f"mode {resolve_mode(project, shot)}")
    for label, value in (("Narration", shot.text), ("Characters", ", ".join(names) or "none"),
                         ("Location", shot.location), ("Action", " ".join((shot.action or "").split())),
                         ("Camera", shot.camera), ("Notes", shot.notes)):
        if value:
            print(f"{label + ':':12}{value}")
    for pass_name in project.config["passes"]:
        takes = current_takes(project, shot, pass_name)
        using = current_choice(project, shot, pass_name)
        older = len(project.state.succeeded(shot.id, pass_name)) - len(takes)
        if not takes and not older:
            continue
        print(f"\n{pass_name} takes of this version:" + ("" if takes else " none yet"))
        for j in takes:
            print(f"  t{j['take']}  {j.get('file')}" + ("   <- used" if using and j["key"] == using["key"] else ""))
        if older:
            print(f"  ({older} take(s) of earlier versions stay on disk, unused)")
    jobs = [j for j in project.state.jobs.values() if j.get("shot") == shot.id]
    last = max(jobs, key=lambda j: j.get("submitted") or j.get("finished") or 0, default=None)
    if last and last.get("status") not in ("SUCCEEDED", "PENDING", "RUNNING"):
        print(f"\nlast attempt: {last.get('status')}: {last.get('message') or 'no reason given'}")
    if args.prompt:
        try:
            prompt = Renderer(project, "draft", shot_ids=[shot.id], log=lambda m: None).requests_for(shot)[0].prompt
        except ProjectError as e:
            prompt = f"(not ready: {e})"
        print(f"\n===== the exact text sent to Wan =====\n{prompt}")


def cmd_keep(args) -> None:
    from .render import keep_take, undo_keep

    project = Project(args.project)
    if args.undo or args.source:
        if not args.shots:
            raise ProjectError("name the shots, e.g. `storyreel keep S09,S10 --undo` or `storyreel keep S13 --from S09`")
        shots = project.select([s.strip().upper() for s in args.shots.split(",") if s.strip()])
        if args.undo:
            for shot in shots:
                gone = undo_keep(project, shot, args.pass_name)
                print(f"{shot.id}: " + ("keep undone; it will render again" if gone else "nothing kept to undo"))
            return
        source = args.source.strip().upper()
        project.select([source])  # an unknown id fails here
        for shot in shots:
            job = keep_take(project, shot, args.pass_name, source=source)
            print(f"{shot.id}: " + (f"keeping {source}'s take ({job['file']})" if job else
                                    f"not kept: {shot.id} already has a current take, or {source} has no take"))
        return
    if args.all:
        skip = {s.strip().upper() for s in (args.exclude or "").split(",") if s.strip()}
        unknown = skip - {s.id for s in project.shots}
        if unknown:
            raise ProjectError(f"--except names shots that don't exist: {', '.join(sorted(unknown))} "
                               "(nothing was kept; check the shot ids with `storyreel status`)")
        shots = [s for s in project.shots if s.id not in skip]
    elif args.shots:
        shots = project.select([s.strip().upper() for s in args.shots.split(",") if s.strip()])
    else:
        raise ProjectError("name the shots to keep (e.g. `storyreel keep S01,S02`) or use --all")
    kept = []
    for shot in shots:
        job = keep_take(project, shot, args.pass_name)
        if job:
            kept.append(shot.id)
            print(f"{shot.id}: keeping t{project.state.get_job(job['kept_from'])['take']} ({job['file']})")
    print(f"\nkept {len(kept)} shot(s) as they are; `storyreel plan` now shows them as cached."
          if kept else "nothing to keep: those shots are already current or have no take yet.")


def cmd_doctor(args) -> None:
    from .workspace import doctor

    checks = doctor()
    for c in checks:
        print(f"{'ok ' if c['ok'] else 'NO '} {c['name']:14} {c['detail']}" + (f"\n     → {c['fix']}" if c["fix"] else ""))
    needed = [c for c in checks if not c["ok"] and c["name"] != "Transcription"]
    print("\nEverything needed is in place." if not needed else f"\n{len(needed)} thing(s) to fix before rendering.")


def cmd_app(args) -> None:
    from .app.server import serve
    from .workspace import read_settings, save_settings

    if args.workspace:
        workspace = Path(args.workspace).expanduser().resolve()
        save_settings({"STORYREEL_WORKSPACE": str(workspace)})  # remembered for next time
    else:
        default = Path.home() / "Storyreel"
        if not default.exists() and (Path.home() / "WanStudio").is_dir():
            default = Path.home() / "WanStudio"  # the folder used before the tool was called Storyreel
        workspace = Path(read_settings().get("STORYREEL_WORKSPACE") or default)
    # On a server (--host 0.0.0.0) the page asks for this password; it's read from the environment
    # (a Hugging Face Space's Secret), never from the command line, where others could see it.
    password = os.environ.get("STORYREEL_PASSWORD") or None
    serve(workspace, port=args.port, open_browser=not args.no_browser, host=args.host, password=password)


def cmd_movie(args) -> None:
    from .export import make_movie

    project = Project(args.project)
    out, notes = make_movie(project, Path(args.out) if args.out else None, use=args.use, resolution=args.resolution,
                            ratio=args.ratio, subtitles=args.subtitles, log=print)
    for n in notes:
        print(f"note: {n}")
    print(f"wrote {out}")


def cmd_export(args) -> None:
    from .export import export_fcpxml

    project = Project(args.project)
    out, notes = export_fcpxml(project, Path(args.out) if args.out else None, use=args.use,
                               resolution=args.resolution, ratio=args.ratio)
    for n in notes:
        print(f"note: {n}")
    print(f"wrote {out}\nIn DaVinci Resolve: File > Import > Timeline… and pick this file.")


def cmd_comic(args) -> None:
    """The episode as a comic book: one drawn panel per shot, captions from the narration, a page to print."""
    from .comic import Comic

    project = Project(args.project)
    comic = Comic(project)
    shots = [x.strip() for x in args.shots.split(",")] if args.shots else None
    plan = comic.plan(shots, args.again)
    print(f"{len(plan['kept'])} panel(s) up to date, {len(plan['draw'])} to draw: about {plan['total']:.2f} USD")
    if plan["draw"] and not args.plan:
        if not (args.yes or ask_yes(f"Draw {len(plan['draw'])} panel(s) for about {plan['total']:.2f} USD? [y/N] ")):
            print("nothing drawn")
            return
        out = comic.draw(shots, args.again, log=print)
        print(f"{len(out['made'])} drawn, {len(out['failed'])} not: {out['spent']:.2f} USD")
    if not args.plan and any(comic.panel_file(s).exists() for s in comic.shots()):
        print(f"wrote {comic.build_page()}  (open it in a browser; Print > Save as PDF)")


RESOLUTIONS = ("480P", "720P", "1080P")
RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4")


def _format_args(s) -> None:
    """The format is chosen per run, so one episode can be made in several shapes and sizes."""
    s.add_argument("--resolution", choices=RESOLUTIONS, help="480P, 720P or 1080P (default: the pass's own)")
    s.add_argument("--ratio", choices=RATIOS, help="frame shape, e.g. 16:9 or 9:16 (default: the project's)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="storyreel", description="Make animated episodes from your own narration with AI video models (today: Wan on Alibaba Cloud).")
    from . import __version__

    p.add_argument("--version", action="version", version=f"Storyreel {__version__}")
    p.add_argument("-p", "--project", default=".", help="project folder (default: current folder)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("app", help="open the Storyreel app in your browser (everything without the terminal)")
    s.add_argument("--workspace", help="the folder that holds your series and episodes (remembered; default ~/Storyreel)")
    s.add_argument("--port", type=int, default=8770)
    s.add_argument("--host", default="127.0.0.1",
                   help="where to listen (default: this computer only). 0.0.0.0 runs it on a server, e.g. a "
                        "Hugging Face Space: it then asks for the password in STORYREEL_PASSWORD")
    s.add_argument("--no-browser", action="store_true", help="don't open the browser")
    s.set_defaults(func=cmd_app)

    s = sub.add_parser("doctor", help="check that this computer has everything Storyreel needs")
    s.set_defaults(func=cmd_doctor)

    s = sub.add_parser("setup", help="save your Alibaba API key, workspace and region once for this computer")
    s.set_defaults(func=cmd_setup)

    s = sub.add_parser("series", help="create a series folder with a shared bible (style, characters, settings)")
    s.add_argument("dir")
    s.set_defaults(func=cmd_series)

    s = sub.add_parser("init", help="create a new project (film or episode) folder")
    s.add_argument("dir")
    s.add_argument("--series", help="path to a series.yaml to build this episode on")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("shot", help="describe a situation; the AI writes the prompt and Wan generates it")
    s.add_argument("situation", help='what happens, in any language, e.g. "the keeper finds a bottle on the beach"')
    s.add_argument("--seconds", type=float, default=5, help="length (default 5); longer becomes several shots")
    s.add_argument("--characters", help="comma-separated character keys that must appear")
    s.add_argument("--takes", type=int, help="takes per shot (default: the pass setting)")
    s.add_argument("--pass", dest="pass_name", default="draft")
    s.add_argument("--budget", type=float, help="spending cap for this run")
    s.add_argument("--no-render", action="store_true", help="only write the prompt, don't generate")
    s.add_argument("--fake", action="store_true", help="free local placeholder clips instead of Wan")
    s.add_argument("--backend", choices=["alibaba", "fal", "kling", "google", "fake"],
                   help="video service (default: wan.backend in the series or project file)")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    s.set_defaults(func=cmd_shot)

    s = sub.add_parser("split", help="make shots.yaml from an .srt/.vtt (or audio, with faster-whisper)")
    s.add_argument("source")
    s.add_argument("--min", type=float, help="shortest shot in seconds")
    s.add_argument("--max", type=float, help="longest shot in seconds")
    s.add_argument("--force", action="store_true", help="replace existing shots")
    s.add_argument("--whisper-model", default="small")
    s.add_argument("--language", help="e.g. he, en (default: detect)")
    s.add_argument("--per-line", action="store_true",
                   help="with an .srt/.vtt: one shot per subtitle line, exactly as you divided them")
    s.add_argument("--script", help="a .txt of the text read in the recording: the narration lines come from it, "
                                    "and only their timing from the recording")
    s.set_defaults(func=cmd_split)

    s = sub.add_parser("direct", help="fill in action/camera for every shot with an LLM that sees the whole film")
    s.add_argument("--overwrite", action="store_true", help="rewrite fields that are already filled")
    s.add_argument("--shots", help="comma-separated shot ids")
    s.set_defaults(func=cmd_direct)

    s = sub.add_parser("prompts", help="write Wan's prompt from each shot's instruction (any language) now, "
                                       "instead of at render time")
    s.add_argument("--shots", help="comma-separated shot ids (default: shots whose prompt is missing or out of date)")
    s.add_argument("--again", action="store_true", help="write the prompts anew even if they're up to date")
    s.set_defaults(func=cmd_prompts)

    for name, func, helptext in (("plan", cmd_plan, "show what would be generated and what it costs"),
                                 ("render", cmd_render, "generate videos in parallel")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--pass", dest="pass_name", default="draft", help="draft (default) or final")
        s.add_argument("--takes", type=int, help="takes per shot (overrides the pass setting)")
        s.add_argument("--shots", help="comma-separated shot ids (default: all)")
        s.add_argument("--budget", type=float, help="spending cap for this run (overrides budget.max_per_run)")
        s.add_argument("--fake", action="store_true", help="free local placeholder clips instead of Wan")
        s.add_argument("--backend", choices=["alibaba", "fal", "kling", "google", "fake"],
                       help="video service for this run (default: wan.backend in the series or project file)")
        _format_args(s)
        if name == "plan":
            s.add_argument("--prompts", action="store_true", help="also print the exact text sent to Wan for each shot")
        if name == "render":
            s.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
        s.set_defaults(func=func)

    s = sub.add_parser("check", help="find words Alibaba's content filter refuses, before rendering (almost free)")
    s.add_argument("--shots", help="comma-separated shot ids (default: all)")
    s.add_argument("--pass", dest="pass_name", default="draft")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("review", help="open the review page to watch takes and pick")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("pick", help="pick a take from the command line")
    s.add_argument("shot")
    s.add_argument("take", type=int)
    s.add_argument("--pass", dest="pass_name", default="draft")
    s.set_defaults(func=cmd_pick)

    s = sub.add_parser("show", help="everything about one shot: narration, action, takes, last error")
    s.add_argument("shot", help="shot id, e.g. S08")
    s.add_argument("--prompt", action="store_true", help="also print the exact text sent to Wan")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("keep", help="keep the take you have for shots that changed, instead of rendering them again")
    s.add_argument("shots", nargs="?", help="comma-separated shot ids, e.g. S01,S02")
    s.add_argument("--all", action="store_true", help="every shot that has a take")
    s.add_argument("--except", dest="exclude", help="with --all: shots to leave out (they will render again)")
    s.add_argument("--from", dest="source", help="keep the take of this other shot (e.g. after shots were renumbered)")
    s.add_argument("--undo", action="store_true", help="undo keep for these shots, so they render again")
    s.add_argument("--pass", dest="pass_name", default="draft", help="draft (default) or final")
    s.set_defaults(func=cmd_keep)

    s = sub.add_parser("status", help="takes, picks and spend per shot")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("export", help="write an FCPXML timeline for DaVinci Resolve")
    s.add_argument("--use", default="best", choices=["best", "draft", "final"],
                   help="best = final take where there is one, else the draft")
    s.add_argument("--out", help="output file (default: <project>.fcpxml)")
    _format_args(s)
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("movie", help="make a finished video file (no DaVinci): the takes, the narration and the music")
    s.add_argument("--use", default="best", choices=["best", "draft", "final"],
                   help="best = final take where there is one, else the draft")
    s.add_argument("--out", help="output file, .mp4 or .mov (default: <project>.mp4)")
    s.add_argument("--subtitles", action="store_true", help="add the narration's .srt as subtitles you can switch on")
    _format_args(s)
    s.set_defaults(func=cmd_movie)

    s = sub.add_parser("comic", help="the episode as a comic book: a drawn panel per shot (~$0.03 each), printable page")
    s.add_argument("--plan", action="store_true", help="only show what would be drawn and what it costs")
    s.add_argument("--shots", help="comma-separated shot ids (default: all that are new or changed)")
    s.add_argument("--again", action="store_true", help="draw the named shots again even if unchanged")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    s.set_defaults(func=cmd_comic)
    return p


def _backend(args) -> str | None:
    """The video service a command uses: --fake, else --backend, else the project's wan.backend."""
    return "fake" if getattr(args, "fake", False) else getattr(args, "backend", None)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ProjectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # show a readable message, not a traceback, for API/media errors
        from .media import MediaError
        from .wan import WanError

        if isinstance(e, (WanError, MediaError, RuntimeError)):
            print(f"error: {e}", file=sys.stderr)
            return 1
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
