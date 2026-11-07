---
title: Storyreel
emoji: 🎬
colorFrom: indigo
colorTo: green
sdk: docker
app_port: 7860
pinned: false
short_description: Animated episodes from your own narration with Wan
---

# Storyreel on Hugging Face (Docker)

This is the Docker version, for accounts where Docker Spaces are available. The free version
(Gradio SDK) is in [deploy/huggingface](https://github.com/sapano777/storyreel/tree/main/deploy/huggingface).

[Storyreel](https://github.com/sapano777/storyreel) makes animated episodes from your own
narration with Alibaba's Wan video model. This Space runs the Storyreel app in your browser: nothing
to install. You use your own Alibaba Model Studio key and pay Alibaba for the videos you make.

## Make your own copy (once)

Don't use someone else's copy: whoever runs a copy holds its key and pays for its videos.

1. At the top right of this page: **⋮ › Duplicate this Space**. Choose **Private** (only you can open
   it) and the free CPU hardware.
2. In your copy: **Settings › Variables and secrets › New secret**, and add:

   | Secret | What it is |
   |---|---|
   | `STORYREEL_PASSWORD` | **Required.** Any password you choose; the app asks for it. |
   | `DASHSCOPE_API_KEY` | Your Model Studio API key. |
   | `WAN_WORKSPACE_ID` | Your Model Studio workspace ID (`ws-…`). |
   | `WAN_REGION` | The region of that key, e.g. `eu-central-1` or `ap-southeast-1`. |

   The last three can also be typed into the app's settings instead, but those are forgotten when the
   Space restarts; Secrets are kept, and nobody can read them back.
3. The Space restarts with the Secrets. Open it and log in with your password.

## Your files

The Space's disk is wiped when it restarts or goes to sleep (after about two days without visits),
so your projects live on your computer and come and go as .zip files:

- **Upload a project (.zip)** on the home page: a zipped series folder (with its episodes), or one
  episode folder. Or start a new series in the app.
- **Download (.zip)** next to a series or episode: everything in it, renders and picks too. Keep it,
  and upload it next time to go on where you stopped.
- In an episode, **4 · Export**: **Download for DaVinci (.zip)** (the timeline with all its clips and
  the narration; unzip and import it in DaVinci Resolve), or **Make the video file** and download it.

Videos keep being made while the browser is closed, but download before you leave the Space for
days. Splitting a recording into shots runs on the Space's CPU and downloads the speech model the
first time after each restart; an .srt subtitle file of the recording is quicker.

## Updating

**Settings › Factory rebuild** installs the newest Storyreel. To stay on one version, set the
`STORYREEL_REF` build argument in the Dockerfile to a tag.
