# Storyreel

Make animated episodes from your own narration with AI video models. Today the videos come from
**Wan 3.0 on Alibaba Cloud Model Studio**; Storyreel isn't tied to one model, and others can be
added alongside it.

You record the episode. Storyreel splits the recording into short shots, keeps your characters,
places and style the same in every shot and every episode, shows you the price before anything is
made, generates the shots in parallel, lets you pick the best takes, and hands you a **DaVinci
Resolve timeline** with every clip in sync with your voice.

A finished minute costs about **$5 at draft quality (480P) and about $15 at 1080P**, retakes
included (Alibaba's Frankfurt and US prices, October 2026).

![The app's home page](docs/screenshots/home.png)

## Install (macOS and Linux)

Open Terminal (Applications › Utilities) and paste this one line:

```bash
curl -fsSL https://raw.githubusercontent.com/sapano777/storyreel/main/install.sh | sh
```

It installs everything into `~/.storyreel` (no admin rights needed): Storyreel with transcription
(Whisper), and ffmpeg if your computer doesn't have it. It checks the computer and puts a
**Storyreel** icon on your Mac's Desktop. Run the same line again later to update.

The first time, it asks which Python to use, and remembers the answer:

1. **This computer's Python** (3.10 or newer): quick. On an Intel Mac with Python 3.14,
   transcription isn't available yet; split recordings from an `.srt` file or add shots by hand.
2. **A private Python 3.13** downloaded just for Storyreel (through
   [uv](https://github.com/astral-sh/uv)): a few minutes the first time and about 150 MB, with
   transcription everywhere. Your own Python isn't used or changed. With no Python on the
   computer, this is what it does.

To switch later, put `STORYREEL_PYTHON=private` (or `=local`) in front of the line:
`curl -fsSL …/install.sh | STORYREEL_PYTHON=private sh`.

Used it when it was called **wanstudio**? Run the line above: it removes the old version and its
Desktop icon, and Storyreel keeps your settings, films, takes and picks.

From a clone of this repository, `STORYREEL_SOURCE="file://$PWD" sh install.sh` installs that copy
instead (useful for testing changes). To try a branch before it's merged, give its download instead,
e.g. `STORYREEL_SOURCE=https://github.com/sapano777/storyreel/archive/refs/heads/<branch>.zip`
in front of `sh`; the version next to the app's name shows which one is running.

You also need an **Alibaba Cloud Model Studio** account: create an API key and note your
workspace ID and region in the Model Studio console.
The key, the workspace and the region must all come from the same region.

## Open the app

Double-click **Storyreel** on your Desktop (or run `~/.storyreel/bin/storyreel-app`). Your browser
opens the app; keep the small Terminal window open while you work, and close it to stop.

Your films live in `~/Storyreel`. To use another folder, start once with
`storyreel app --workspace ~/Films`; it's remembered.

On the first visit, paste your API key, workspace ID and region into **Settings**, and choose the
**writing AI** (Qwen on the same Alibaba account, Claude, Gemini or OpenAI); **Test the writing AI** checks it.
The **This computer** box tells you if anything else is missing.

## Or use it on Hugging Face (nothing to install)

Storyreel also runs as a free [Hugging Face](https://huggingface.co) Space, in the browser. Each
person runs their own private copy with their own Alibaba key, and logs in with a password.

1. On huggingface.co: **New Space**, SDK **Gradio** (Hugging Face's free way to run Python;
   Storyreel runs its own app in it), hardware **CPU basic (free)**, visibility **Private**.
2. Upload the four files in [`deploy/huggingface/`](deploy/huggingface/) to it: `README.md`,
   `app.py`, `requirements.txt` and `packages.txt` (replace the README.md the Space started with).
3. In the Space's **Settings › Variables and secrets**, add the Secret `STORYREEL_PASSWORD` (any
   password you choose), and if you like `DASHSCOPE_API_KEY`, `WAN_WORKSPACE_ID` and `WAN_REGION`.

Where Docker Spaces are available, [`deploy/huggingface-docker/`](deploy/huggingface-docker/) has a
Dockerfile instead.

Once a Space like this exists, others make their own with **⋮ › Duplicate this Space** and their own
Secrets. The Space's disk is wiped when it restarts, so projects come and go as .zip files: **Upload a
project (.zip)** on the home page, **Download (.zip)** next to each series or episode, and **Download
for DaVinci (.zip)** in an episode's Export tab. [`deploy/huggingface/README.md`](deploy/huggingface/README.md)
has the details.

On any other server, `storyreel app --host 0.0.0.0 --port 7860` works the same way: it asks for the
password in the `STORYREEL_PASSWORD` environment variable and refuses to start without one.

## The assistant: make the whole film in a chat

Press **💬 Assistant** at the top of the app and talk about your film, in any language (Hebrew too).
The assistant does the work in the app as you talk: it builds the bible from your story (the style,
every character's looks and story, the places), puts the photos you attach on the characters, the
places or a style (📎, or paste a photo into the message box, or drop it on the chat; say who or what
is in each photo), takes off pictures that no longer fit, cleans a photo when you ask (e.g. takes the
shoppers out of a photo of a shop: a card with its price, about $0.03, and Approve), draws a picture of
a character or place in the series' style or in another of its styles, makes the episodes, adds a recording or a song, splits a recording into
shots, writes each shot for Wan, turns on Wan's own sound for a shot when you ask (a chime, applause:
each shot's sound is made on its own, so a song comes from your own track), shows the price and
makes the DaVinci timeline. Everything it does
appears on the app's pages, where you can change it by hand too.

It runs on the **writing AI in Settings**: by default Qwen on your own Alibaba Model Studio account
(the same key as Wan), with no outside chat. For a stronger writer and director, choose **Claude**
(an Anthropic API key from the Claude Console; `claude-sonnet-5-5` is a good start, `claude-opus-5-5`
for the hardest work) or **Gemini** (a Gemini API key, the same one as the Google video model); the
assistant, the shot writer and **From a story** all use it. **Check** still asks Qwen, because only
Alibaba's filter can say what Wan will refuse. Reading photos uses the chosen model with Claude or
Gemini, and otherwise the first of Qwen's vision models
that your account and region have (`qwen3-vl-plus`, `qwen3-vl-flash`, `qwen-vl-max`, `qwen-vl-plus`;
Frankfurt has `qwen3-vl-plus`); `STORYREEL_VISION_MODEL` chooses one.

**It never spends money by itself.** Videos and drawn pictures come back as a card with the price
and an **Approve** button: nothing is made until someone presses it, and `budget.max_per_run` in
`series.yaml` still caps every run. After Approve, the card shows the run as it goes (how many
videos are ready, how long it has taken) and then **Ready**, or what went wrong. For children, set that budget low. The conversation is kept in
the workspace (`.storyreel/assistant.json`); **New chat** starts over without touching the film.

On a server (an Alibaba Cloud machine or a Hugging Face Space) it works the same, behind the app's
password.

## Save to GitHub (one button)

When a series folder is a GitHub repository (for example one made from the
[storyreel-series](https://github.com/sapano777/storyreel-series) template), the series and
episode pages show **☁ Save to GitHub**, with how many files changed. Pressing it keeps everything
done in the app on GitHub, with no git commands:

- on **main**, it first makes a new branch (`storyreel/2026-11-07-1830`), so main changes only
  when that branch is merged on GitHub;
- on **any other branch**, it saves there (and takes in changes saved there from another computer
  first, when they don't touch the same lines).

Files git ignores (renders, takes) stay out, and so do videos (a made video file, or your own clip)
and any file over GitHub's 100 MB limit: they stay on the computer, and the message names them. Names in
Hebrew or with spaces are fine. The computer must already be logged in to GitHub (as for `git pull`); if it isn't, the button
says so and nothing is lost.

## Working with an AI agent

Start your series from the [storyreel-series](https://github.com/sapano777/storyreel-series)
template (**Use this template** on GitHub) and open it with an AI coding agent (Claude Code, Codex,
Cursor, Gemini CLI…). Its `AGENTS.md` teaches the agent the whole job: building the bible from your
story, transcribing a recording into subtitles where each line is a shot (with a Hebrew-trained
model for Hebrew), writing the shots and Wan's prompts, and showing you the price before anything
is spent.

**Reload:** after an update, or when files changed outside the app (e.g. `git pull` in a series
folder), press **↻ Reload** at the top of the page: Storyreel starts again with the newest version
and reads every file and setting afresh, then the page reloads (it waits while videos are being
made). To refresh only the page, press **Cmd+R** (Ctrl+R on Linux). The version shows next to the
name.

## Make an episode

1. **New series.** A series holds what every episode shares. Open **Characters, places and
   style**. To start from your story, paste it in **From a story** (any language): the writing AI
   suggests the characters (how they look, and who they are) and the places, and you tick which
   to add. Then, for each of them:
   - **Characters:** a name, their **looks** (face, hair, build, clothes: this is sent to Wan with
     every shot) and their **story** (only for the AI writer, never sent to Wan), plus reference
     photos: a face, a profile, the full body. The **main** photo (the first; **Make main** changes
     it) goes with every shot; a shot can choose others. No photo? **Suggest a picture from the
     description** draws one in the series' style on a plain background (about $0.03 each); keep it
     or ask again. Under it: **Draw it in** picks one of the other styles for this picture only
     (a caricature for one character, say) without changing the series; untick **match the look
     of the other characters' pictures** to draw from the text alone, so nothing of theirs (a
     pencil in the hair, a build, proportions) leaks into the new one; and **Draw from a photo of
     the person** redraws a real person's photo as the character, in the series' style, and makes
     the drawing the main picture (the photo goes to Alibaba once, so only with that person's OK;
     only the drawing goes with the shots). When Alibaba's filter refuses the wording of a
     description, the app says which words usually cause it and what passed instead: "breast"
     (even "breast pocket"), an exact age with "girl" or "boy", "girl" in a name, and words about
     the shape of the body. A refused picture isn't charged.
   - **Places:** what each place looks like, with an optional photo.
   - **Style:** the look of every shot in words, rules for every shot, and one or two style frames.
   - **Other styles to try** (Style tab, under the default): more looks for the same series, each with
     its own text, rules and style frames. An episode can use one of them instead of the default
     (**Style of this episode** at the top of its page): make a few drafts in each, compare them in
     Review, and keep the one you like. Each style keeps its own videos and picks, so switching back
     costs nothing. In files: `styles:` in `series.yaml`, and `use_style: <key>` in an episode's
     `project.yaml` (or in `series.yaml`, for the whole series).

   ![Characters](docs/screenshots/characters.png)

2. **New episode**, then **Narration and shots**: add your recording. Paste the **text you read**
   too (or load a `.txt`): the narration lines then come from your text, without transcription
   mistakes, and only their timing from the recording (by the words it hears, or, without
   transcription, by the length of each sentence). Press **Split into
   shots**. For full control, divide the recording yourself in a subtitle tool (DaVinci, TurboScribe,
   …), add the `.srt` and keep **One shot per subtitle line** ticked: each line becomes one shot,
   silences join the line before, and only lines over 10 seconds are cut.

   **Plan the shots with another AI** does the rest of the planning with any AI chat you like
   (ChatGPT, Claude, Gemini…), which is often better in Hebrew than the built-in writer: with an `.srt`
   in the episode, **Copy the instructions** (the series' characters and places, the subtitle lines
   with their times, the rules and the answer format), paste them into the chat, paste its answer
   back and press **Make the shots**. Each shot gets its lines, scene, characters, place, camera and
   an instruction; Storyreel checks the answer and notes anything it fixed. Shots break where sentences end, 4–10 seconds each. Shots are grouped by **scene**: each scene's
   header sets the **place for the whole scene** (a shot can still have its own; its scene number moves
   it to another scene). For each shot, tick who is in it,
   choose the place and the **camera** (how close, from what angle, and whether it moves: three
   dropdowns, or **Write my own**), and write an **instruction**: what happens, in any language. The writing AI
   turns it into the English **prompt for Wan**: press **Generate prompt for Wan** to read (and
   edit) it now, or leave it and the AI writes it when you render. Change the instruction later
   and the prompt is written again at the next render; a prompt you edit by hand is kept.
   **Fill empty shots with AI** drafts whole shots from the narration alone. A character with several photos shows them under the shot: the main one is used
   unless you click others (one or more) for that shot, e.g. the profile for a side view. Wan takes
   at most 10 pictures per shot, counting every character, the place and the style frames.

   ![Shots](docs/screenshots/shots.png)

3. **Price and render.** First choose the **shape** (16:9 for YouTube, 9:16 for Reels, TikTok and
   Shorts, or square) and the **size** (480P, 720P, 1080P). They belong to this run, not to the
   episode: make the same episode in several shapes, each with its own takes, picks and timeline.
   **Check the price** shows every video and its cost before anything is spent. Drafts are cheap (480P); make them first, fix what's wrong, and only then make the
   final 1080P versions of the takes you picked.

   ![Price](docs/screenshots/price.png)

   **Stop** halts a render midway: shots not sent yet aren't made, shots still waiting in Alibaba's
   queue are cancelled (not charged); shots Alibaba already started finish there and are charged,
   and the next render collects them without paying again.

4. **Review.** Watch every take with its slice of your narration and pick the best one.

   ![Review](docs/screenshots/review.png)

5. **Export.** Makes a timeline file. In DaVinci Resolve: **File › Import › Timeline…** and
   choose it. Every shot sits at its time with your narration underneath.
   The clips are copied into the episode's `edit` folder with fixed names (`S01.mp4`, `S02.mp4`…),
   and the timeline uses those: export once, then fix shots one by one. **Use this take** in Review
   saves the take there as the shot's clip (no download), so DaVinci shows the new take without
   exporting again (if it still shows the old picture: right-click the clip in the Media Pool ›
   Relink). **Show the DaVinci folder** opens it in Finder.

## Comics mode

An episode can also become a comic book. Open its **Comic** tab: each shot is drawn as one panel
(about $0.03 a panel, against a few dollars for videos), from the shot's action, with the
characters' main pictures, the place and the style frames as references, so the cast stays the same
from panel to panel. The narration of each shot is its caption, set by Storyreel in your language
(image models write Hebrew and other scripts badly), so the panels themselves have no text.
**Open the comic** shows the pages; **Print › Save as PDF** in the browser makes the PDF. A changed
shot is drawn again, the others are kept; **Draw again** redraws one panel. Shots that use your own
photo or video get no panel. On the command line: `storyreel -p <episode> comic` (it shows the price
and asks first; `--plan` only shows it). The assistant can offer it too, with the price and an
Approve button.

## Other video models

Wan on Alibaba Model Studio is the default. An episode can use another video model instead:
choose it in **Video model** at the top of the episode's page (or `wan.backend` in `series.yaml` or
`project.yaml`, or `--backend` on the command line). Each model keeps its own videos and picks, so
you can draft the same shots in two models, compare them in Review, and switch back for free. The
price shown before rendering is that model's, in its own currency.

| Video model | `wan.backend` | Key (home page › Settings) | What it uses |
|---|---|---|---|
| Wan on Model Studio | `alibaba` | `DASHSCOPE_API_KEY` | everything Storyreel sends |
| fal.ai | `fal` | `FAL_KEY` | one key for many models; `wan.fal.model` picks one: `kling/v4/reference-to-video` (default), `bytedance/seedance-2.5/reference-to-video`, `google/gemini-omni-flash/v1.1/reference-to-video` |
| Kling AI (direct) | `kling` | `KLING_API_KEY` (the new API key, not the old access/secret pair) | `wan.kling.endpoint`, default `omni-video/kling-4.0` |
| Google Gemini Omni Flash | `google` | `GEMINI_API_KEY` | `wan.google.model`, default `gemini-omni-1.2-flash` |

What changes with another model:
- **Reference pictures** go as that model's references (Kling and fal's Kling bind them in the
  prompt as @image_1, @image_2…). First and last frames are used where the model has them.
- **No negative prompt field** in these models: what must not appear is added to the prompt as
  "Avoid: …". **Seeds** only work on Seedance; elsewhere a final pass is a new take.
- **Lengths and sizes** follow each model's limits: Kling 3–30 s at 720p/1080p (a 480P draft is made
  at 720p), Seedance 4–30 s, Gemini Omni up to 10–15 s and 360p for drafts; the ratio falls back to
  the model's automatic one when it doesn't have yours.
- **Sound:** Kling and Gemini Omni make sound with the video; your narration still goes on the timeline.
- **Prices** are the services' list prices in USD per second (Kling direct: fal's price for the same
  model, since Kling's own list isn't public). Set your own under `pricing.by_backend`, e.g.
  `pricing: {by_backend: {kling: {currency: USD, 720P: 0.14, 1080P: 0.21}}}`.
- **Google's Veo** previews in the Gemini API were shut down in October 2026; Gemini Omni Flash is
  Google's video model there now. Its answers arrive in one long request, so a Google video that is
  still being made when Storyreel stops can't be collected later.

## Tips that save money and retakes

- **Write each shot like a director.** Who is in the foreground and who is behind, how they feel,
  then the action in order ("First, … Second, … Third, …") with gestures, faces and props, then
  the light and the mood. Storyreel adds the style, the place and the camera around it, and sends
  what should never appear (text, logos, deformed hands…) as a separate negative prompt
  (`wan.negative_prompt` in `series.yaml`). The AI writer follows the same structure.
- **Photos without backgrounds.** Wan copies what it sees in a reference photo: a car, a yard, a
  living room ends up in the shot. Cut people out onto a plain background, with no one else in
  the picture.
- **Style frames without people or objects.** A style frame that shows a scene (a table, a
  man reading) gets copied into every shot. Use a wall, a door, an empty corridor.
- **Say where, not only what.** "A small attic room with one bed, no table, no chairs" works better
  than "the room". Say what can't be seen too: "the window is closed by heavy shutters; nothing
  outside is visible".
- **Every character with a photo.** Characters described only in words change from shot to shot,
  and Wan may give their action to someone who has a photo.
- **The content filter.** Alibaba refuses some words (violence, politics, real politicians'
  names). A refused shot isn't charged; reword it and render again. The price table's **text sent
  to Wan** shows exactly what is sent.
- **Real people.** Don't use photos of real, recognisable people you don't have permission to
  show; describe them in words instead.

## If something goes wrong

- **"Invalid API-key"**: the key isn't from the same region and workspace as the settings.
  Create the key in the console with the right region selected, and save it again.
- **A shot comes out wrong**: render it again with more takes, or change what the shot says and
  render that shot alone (**Only these shots**). Takes you already have are never paid for twice.
- **The app closed in the middle of a render**: open it and render again. Shots that were
  already running are collected, not paid for again.
- **"Some shots name what the series doesn't have"** (a yellow box on the episode): a shot names a
  character or place that isn't in the series' Characters, places and style any more (renamed,
  removed, or the series folder is older than the episode: `git pull` it). Add it back there, or
  untick it in the shot (it shows in red, "missing") and Save. Videos wait until it's fixed.
- **Save to GitHub says to log in**: the computer isn't connected to GitHub yet. Your changes are
  kept on the computer; once `git pull` works in the series folder, the button works too.

## Command line (for technical users)

Everything the app does is also a `storyreel` command. `storyreel doctor` checks the computer;
`storyreel --help` lists the rest.

### Quick start: a series, one situation at a time

Set up the series once. Its bible (style, characters, locations, API settings) is shared by
every episode:

```bash
storyreel series ~/Films/lighthouse
```

Fill in `~/Films/lighthouse/series.yaml` (style, characters with photos). If you haven't yet, run
`storyreel setup` once to save your Alibaba key, workspace and region. Then start an episode:

```bash
storyreel init ~/Films/lighthouse/ep01 --series ~/Films/lighthouse/series.yaml
cd ~/Films/lighthouse/ep01
```

Now describe each situation in your own words, in Hebrew or English:

```bash
storyreel shot "שומרת המגדלור מוצאת על החוף בקבוק ובתוכו מכתב"
storyreel shot "the keeper watches the storm from the lamp room, smiling" --seconds 8 --characters keeper
```

For each situation, the AI (Qwen on your Alibaba account by default) writes the shot from the
series bible. You see the full Wan prompt and the cost; type `y` and Wan 3 generates it. Longer
situations (`--seconds 15`) become several shots that keep continuity. Use `--no-render` to only
write the prompt. Then:

```bash
storyreel review      # pick takes
storyreel export      # DaVinci timeline, with your narration if audio/narration.wav exists
```

Each new situation continues from the previous one, so the AI knows what just happened.

### What it does for cost

- **Draft cheap, finish once.** Drafts render at 480P (about a quarter of the 1080P price). Only the
  takes you pick get re-rendered at 1080P, with the same seed. Or skip the final pass and upscale
  in DaVinci.
- **Never pays twice.** Every result is cached under a hash of its exact request. Re-running only
  generates shots you changed.
- **Crash-safe.** Task IDs are saved the moment a task is created. If the run is interrupted, run
  the same command again and it collects the running tasks instead of starting new ones.
- **Exact durations.** It generates the shot length rounded up to the next whole second, not a
  fixed 5 or 10 seconds.
- **Budget cap and confirmation.** `plan` shows the cost before anything runs. `render` asks before
  spending and stops submitting once `budget.max_per_run` is reached.
- **Retries failed tasks only.** Alibaba doesn't bill failed tasks, so a failed task is retried
  automatically, up to `max_retries` times.
- **Free test mode.** `--fake` makes placeholder clips locally, so you can practise the whole
  workflow without spending anything.

### Install from source

You need Python 3.10+ and ffmpeg (with ffprobe).

- **Apple Silicon Mac:** `brew install python ffmpeg`
- **Intel Mac** (current Homebrew doesn't support it): install Python from the python.org macOS
  installer, and get ffmpeg + ffprobe from https://ffmpeg.martin-riedl.de (macOS amd64 release
  zips). Unzip them and move both files to `/usr/local/bin`.
- **Windows:** `winget install ffmpeg` plus Python from python.org. (The one-line installer is for
  macOS and Linux; on Windows, install from source.)

macOS's built-in `python3` (3.9) is too old. Create the environment with the new one, e.g.
`python3.14 -m venv .venv`.

```bash
git clone https://github.com/sapano777/storyreel.git
cd storyreel
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
# optional, to transcribe audio directly instead of using an .srt:
pip install -e '.[whisper]'
```

### Alibaba Cloud setup (once per computer)

1. In the Model Studio console, create an **API key** and note your **workspace ID** and
   **region**. The model, endpoint and key must all be in the same region.
2. Save them once:

   ```bash
   storyreel setup
   ```

   They're stored in `~/.storyreel.env` (readable only by you) and every project uses them.
   A project can still override them in its own `project.yaml` (`wan.workspace_id`,
   `wan.region`) or `.env`.

Requests go to `https://{workspace_id}.{region}.maas.aliyuncs.com`. If your account uses a
different host, set `wan.base_url`.

### Workflow

```bash
storyreel init my-film && cd my-film
```

**1. Write the bible.** Edit `project.yaml` (each character can also have a `story`: who they
are and what happened to them. Only the AI that writes the scenes reads it; Wan only sees
the `description` of how they look):
- `style.text` and `style.images`: your look, as text plus one or two style frames.
- `characters`: one per person, including you. Give each a fixed description and reference
  images in `refs/characters/`. The first image is the main one, sent with every shot;
  `character_pictures: all` sends every image instead. A shot can choose others by file name:
  `pictures: {mira: [profile.png, full_body.png]}` in `shots.yaml`.
- `locations`: a description and an optional image for each.
  A location can also set `style_images:` to replace the style frames there (use `[]` for none),
  when a style frame shows something Wan keeps copying into that place.

**2. Make the shot list from your recording.** Put the recording at `audio/narration.wav`, then
either:

```bash
storyreel split narration.srt --per-line   # one shot per subtitle line, as you divided them
storyreel split narration.srt      # from subtitles (DaVinci Resolve Studio: Timeline > Create Subtitles from Audio)
storyreel split audio/narration.wav --language he   # or transcribe locally (needs the whisper extra)
storyreel split audio/narration.wav --script script.txt --language he   # your text, timed by the recording
```

Shots break on sentence ends, run 4–10 seconds (set this under `split`), and cover the whole
timeline with no holes.

**3. Describe each shot.** Edit `shots.yaml` by hand, or let an LLM draft it with the whole film in
view:

```bash
storyreel direct      # uses the `llm:` settings: Qwen on your Alibaba account by default, or GPT
```

It only fills in empty fields. `--overwrite` rewrites everything.

Or direct each shot in your own words, in any language, with `instruction:` in `shots.yaml`.
`storyreel render` has the AI turn instructions into Wan's prompts (`action`) first, for shots that
have none yet or whose instruction changed; `storyreel prompts` does it right away so you can read
them first (`--again` rewrites them). `written_from:` records which instruction a prompt came from.

**4. Choose a mode for each shot** (`mode:` in `shots.yaml`):

| mode | what Wan gets | use it when |
|---|---|---|
| `refs` | character, location and style images as numbered references ("Image 1", ...) | best character consistency, the default when images exist |
| `keyframe` | your own reference picture as the first frame (`keyframe: refs/shots/S07.png`) | you made the scene picture with GPT, e.g. with you added in |
| `chain` | the last frame of the previous shot in the same `scene` | one continuous moment across several shots |
| `text` | the prompt only | no images |

Wan can't mix a first frame with reference images in one call, so `keyframe` and `chain` shots get
the characters as text instead.

**One music track for the whole film.** Wan makes sound separately for each shot, so its
music changes at every cut. For continuous music, put one track in the project and set
`music_file: audio/music.mp3` in `project.yaml`: `storyreel export` lays it under all the
shots in DaVinci, cut to the film's length. (Then ask Wan for sound effects and voices only,
"no music", in each shot's `sound`.)

**Sound for a single shot.** Shots are silent by default (you add your own recording). To let Wan
invent sound or music for one shot, at no extra cost, add to it:

```yaml
    audio: true
    sound: "ecstatic Hasidic celebration music: fast klezmer clarinet, violin and hand claps"
```

**5. Check the cost, then render the drafts:**

```bash
storyreel plan                     # what would be generated and what it costs
storyreel render                   # 480P, 1 take per shot, 4 at a time
storyreel render --shots S03,S07 --takes 3   # more takes of just these shots
storyreel render --fake            # free practice run
```

Shots generate in parallel. A `chain` shot waits only for the shot before it.

**6. Pick takes:**

```bash
storyreel review                   # opens http://localhost:8765
```

You can watch every take, play it with its slice of the narration, and click **pick**. If you
don't pick, take 1 is used. `storyreel pick S03 2` does the same from the terminal.

**7. Final pass (optional):**

```bash
storyreel render --pass final      # 1080P re-render of the picked shots, using the picked seed
```

The same seed at a higher resolution looks close to the draft, but not identical. If you want the
draft exactly as picked, skip this and upscale in DaVinci (Super Scale) instead.

**8. Export to DaVinci:**

```bash
storyreel export                   # writes my-film.fcpxml (final takes where they exist, else drafts)
```

In DaVinci Resolve: **File > Import > Timeline…**, then choose the file. Each shot sits at its start
time, trimmed to its length, with the narration on the audio track underneath.

`storyreel status` shows the takes, picks and spending for every shot.
After changing the bible (a description, a photo, the style), every shot it touches counts as
changed. `storyreel keep --all --except S03,S08` keeps the takes you have for all shots but the
ones you list, so only those render again.

`storyreel show S08` shows one shot: its narration line, action, camera, takes and last error.
Add `--prompt` to see the exact text sent to Wan (`storyreel plan --prompts` does it for many shots).

### Project folder

```
my-film/
  project.yaml        show bible + settings
  shots.yaml          the shot list
  .env                API keys (stays on your computer)
  audio/              your recording
  refs/               characters/, locations/, style/, shots/ (keyframes)
  renders/draft/      generated takes (+ last frames used for chaining)
  renders/final/
  .storyreel/state.json   jobs, task IDs, picks, spend (don't delete while a render is running)
```

### Notes

- Prices in `project.yaml` are estimates you can edit. Check Model Studio's pricing page for your
  region. The cost shown is the generated seconds times that price.
- Alibaba keeps video URLs for 24 hours. Storyreel downloads each video as soon as it's ready.
- **A finished video without DaVinci.** `storyreel -p <episode> movie` (or **Export › Make the video
  file** in the app) joins the takes, your own photos and the narration (and the music) into one
  `.mp4` (`--out film.mov` for a .mov), black where a shot has no take yet. `--subtitles` adds the
  narration's .srt as subtitles viewers can switch on. For titles, colour or a sound mix, use the
  DaVinci timeline.
- **Takes after renumbering.** `storyreel keep S13 --from S09` gives S13 the take S09 has (when
  shots were added and a scene moved to another number), and `storyreel keep S09 --undo` undoes a
  keep so the shot renders again.
- **Your own photos and videos.** A shot can use a real photo or video instead of generating one:
  `own: ../01_Photos/grandpa.jpg` in `shots.yaml` (or the field at the top of the shot in the app).
  It isn't rendered and costs nothing; `export` puts it on the DaVinci timeline at the shot's time.
  A photo becomes a clip of the shot's length: the whole photo over a blurred copy of itself (so
  portrait photos fill a wide frame) with a slow push-in.
- `prompt_format: prose` (the default for new series) sends each shot as flowing paragraphs:
  style and place, who is in the shot, the action, then camera and rules. "No …" sentences in
  the style and rules move into the negative prompt. `prompt_format: labelled` keeps the older
  "Style: … Location: …" layout; set it in an episode's `project.yaml` to keep that episode's
  existing takes.
- `prompt_extend` is off by default, so Wan uses your prompt exactly as written. That keeps shots
  more consistent. Turn it on if you'd rather Wan rewrite prompts.
- Generated sound is off (`generate_audio: false`) because you use your own recording. Turning it
  on doesn't change the price.

## Made for Katlot

Storyreel was built to make **Katlot** (קטלות), an animated series made with Wan from its
creator's own narration. Watch the episodes at [katlot.vercel.app](https://katlot.vercel.app/).

## Development

```bash
pip install -e '.[dev]'
pytest
```

The tests cover the shot splitter, the prompt builder, the parallel renderer (fake backend and a
local mock of the Model Studio API, including retries and resume), the LLM director and the FCPXML
export.

## License

Apache License 2.0, see [LICENSE](LICENSE).
