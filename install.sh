#!/bin/sh
# Storyreel installer for macOS and Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/sapano777/storyreel/main/install.sh | sh
#
# Everything goes into ~/.storyreel (nothing needs admin rights): a Python environment for
# Storyreel (on the computer's Python, or a private one it downloads: it asks once), ffmpeg if it's
# missing, and an "open the app" launcher. Run it again at any time to update.
set -eu

HOME_DIR="${STORYREEL_HOME:-$HOME/.storyreel}"
BIN="$HOME_DIR/bin"
VENV="$HOME_DIR/venv"
SOURCE="${STORYREEL_SOURCE:-https://github.com/sapano777/storyreel/archive/refs/heads/main.zip}"  # no git needed

say() { printf '%s\n' "$*"; }
fail() { printf '\nStoryreel installer: %s\n' "$*" >&2; exit 1; }

say "Installing Storyreel into $HOME_DIR"
mkdir -p "$BIN"

# Storyreel used to be called wanstudio. Remove that install and its Desktop icon (your settings
# and films are kept, and Storyreel picks them up), reusing its ffmpeg so it isn't downloaded again.
OLD="$HOME/.wanstudio"
if [ -d "$OLD/venv" ] && [ "$OLD" != "$HOME_DIR" ]; then
  for tool in ffmpeg ffprobe; do
    if [ -x "$OLD/bin/$tool" ] && [ ! -e "$BIN/$tool" ]; then mv "$OLD/bin/$tool" "$BIN/$tool"; fi
  done
  rm -rf "$OLD"
  rm -f "$HOME/Desktop/WanStudio.command"
  for rc in "$HOME/.zprofile" "$HOME/.bash_profile" "$HOME/.profile"; do
    if grep -qsF "$OLD/bin" "$rc"; then
      kept="$(grep -vF "$OLD/bin" "$rc" | grep -vx '# wanstudio' || true)"
      printf '%s\n' "$kept" > "$rc"
    fi
  done
  say "  removed the old wanstudio install (your settings and films are kept)"
fi

# 1. Python. Two ways, asked once and remembered (STORYREEL_PYTHON=local or private changes it):
#    - local: this computer's own Python 3.10+. Quick.
#    - private: a Python 3.13 downloaded into ~/.storyreel by uv (a small Python installer), without
#      using or changing the computer's own Python. Takes a few minutes the first time, and is the
#      way to get transcription (Whisper) where it isn't built for the computer's Python yet
#      (Python 3.14 on Intel Macs).
PYVER=3.13
UV="$HOME_DIR/uv/uv"
CHOICE_FILE="$HOME_DIR/python-choice"
export UV_PYTHON_INSTALL_DIR="$HOME_DIR/python" UV_PYTHON_BIN_DIR="$HOME_DIR/python/bin" UV_CACHE_DIR="$HOME_DIR/cache"

LOCAL_PY=""
for candidate in python3.13 python3.12 python3.11 python3.10 python3.14 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && \
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    LOCAL_PY="$candidate"; break
  fi
done
LOCAL_VER=""
[ -n "$LOCAL_PY" ] && LOCAL_VER="$("$LOCAL_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
# Whisper's parts aren't built for Python 3.14+ on Intel Macs: don't spend minutes trying there.
local_whisper=yes
if [ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = x86_64 ] && [ -n "$LOCAL_VER" ] && \
   [ "$("$LOCAL_PY" -c 'import sys; print(1 if sys.version_info >= (3, 14) else 0)')" = 1 ]; then
  local_whisper=no
fi

CHOICE="${STORYREEL_PYTHON:-}"
if [ -z "$CHOICE" ] && [ -f "$CHOICE_FILE" ]; then CHOICE="$(cat "$CHOICE_FILE")"; fi
if [ -z "$CHOICE" ]; then
  if [ -z "$LOCAL_PY" ]; then
    CHOICE=private
    say "  No Python 3.10+ on this computer: downloading a private one for Storyreel."
  else
    if [ "$local_whisper" = yes ]; then recommended=1; else recommended=2; fi
    if (exec </dev/tty) 2>/dev/null; then
      {
        say ""
        say "  How should Storyreel get Python?"
        if [ "$local_whisper" = yes ]; then
          say "    1) Use this computer's Python $LOCAL_VER: quick."
        else
          say "    1) Use this computer's Python $LOCAL_VER: quick, but without transcription (turning a"
          say "       recording into text isn't built for Python $LOCAL_VER on this Mac yet; you can split"
          say "       shots from an .srt subtitle file or add them by hand instead)."
        fi
        say "    2) Download a private Python $PYVER just for Storyreel: a few minutes the first time,"
        say "       about 150 MB, with transcription. Your own Python isn't changed."
        printf '  Choose 1 or 2 [%s]: ' "$recommended"
      } >/dev/tty
      answer=""
      read -r answer </dev/tty || answer=""
    else
      answer=""  # no one to ask (e.g. an automated install): take the recommended way
    fi
    case "${answer:-$recommended}" in 2*) CHOICE=private ;; *) CHOICE=local ;; esac
  fi
fi
case "$CHOICE" in local|private) ;; *) fail "STORYREEL_PYTHON must be local or private" ;; esac
if [ "$CHOICE" = local ] && [ -z "$LOCAL_PY" ]; then
  say "  No Python 3.10+ on this computer: downloading a private one instead."
  CHOICE=private
fi

if [ "$CHOICE" = private ] && [ ! -x "$UV" ]; then
  case "$(uname -s)" in Darwin) uvos=apple-darwin ;; Linux) uvos=unknown-linux-gnu ;; *) uvos="" ;; esac
  case "$(uname -m)" in arm64|aarch64) uvarch=aarch64 ;; x86_64|amd64) uvarch=x86_64 ;; *) uvarch="" ;; esac
  say "  Downloading a private Python $PYVER for Storyreel (a few minutes)…"
  tmp="$(mktemp -d)"
  if [ -n "$uvos" ] && [ -n "$uvarch" ] && \
     curl -fsSL "https://github.com/astral-sh/uv/releases/latest/download/uv-$uvarch-$uvos.tar.gz" | tar xz -C "$tmp"; then
    mkdir -p "$HOME_DIR/uv" && mv "$tmp"/uv-*/uv "$UV" && chmod +x "$UV"
  fi
  rm -rf "$tmp"
  if [ ! -x "$UV" ]; then
    [ -n "$LOCAL_PY" ] || fail "couldn't download Python. Check the internet connection and run this again, or install Python from https://www.python.org/downloads/ first."
    say "  Couldn't download Python: using this computer's Python $LOCAL_VER for now."
    CHOICE=local
  fi
fi
if [ "$CHOICE" = private ]; then want="$PYVER"; else want="$LOCAL_VER"; fi

# 2. A private environment with Storyreel (and Whisper, to split a recording into shots).
# An environment made with another Python (e.g. before switching) is replaced: it only holds what
# this installer put there.
venv_matches() {
  # The right version, and from the right place: the private Python lives in $HOME_DIR/python.
  WANT="$want" PRIVATE="$([ "$CHOICE" = private ] && echo 1 || echo 0)" PYDIR="$HOME_DIR/python" \
    "$VENV/bin/python" -c 'import os, sys
v = "%d.%d" % sys.version_info[:2]
private = os.path.realpath(sys.base_prefix).startswith(os.path.realpath(os.environ["PYDIR"]) + os.sep)
sys.exit(0 if v == os.environ["WANT"] and private == (os.environ["PRIVATE"] == "1") else 1)' 2>/dev/null
}
if [ -d "$VENV" ] && ! venv_matches; then
  rm -rf "$VENV"
fi
if [ ! -x "$VENV/bin/python" ]; then
  if [ "$CHOICE" = private ]; then
    "$UV" venv --quiet --seed --python "$PYVER" --python-preference only-managed "$VENV" || fail "couldn't set up the private Python"
  else
    "$LOCAL_PY" -m venv "$VENV" || fail "couldn't create a Python environment (on Linux: sudo apt install python3-venv)"
  fi
fi
printf '%s\n' "$CHOICE" > "$CHOICE_FILE"
if [ "$CHOICE" = private ]; then
  say "  Python: $("$VENV/bin/python" --version 2>&1), private to Storyreel (to switch to this computer's own: STORYREEL_PYTHON=local in front of the install line)"
else
  say "  Python: $("$VENV/bin/python" --version 2>&1), this computer's own (to switch to a private one: STORYREEL_PYTHON=private in front of the install line)"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
# Whisper is optional, and has no ready-made build for some computers: keep its errors in a log.
if [ "$CHOICE" = local ] && [ "$local_whisper" = no ]; then
  "$VENV/bin/python" -m pip install --quiet --upgrade "storyreel @ $SOURCE" || fail "couldn't install Storyreel"
  say "  Transcription: skipped on this Python (for it, run this again with STORYREEL_PYTHON=private in front)"
elif ! "$VENV/bin/python" -m pip install --quiet --upgrade "storyreel[whisper] @ $SOURCE" >"$HOME_DIR/whisper-install.log" 2>&1; then
  say "  Transcription (Whisper) isn't available for this computer's Python, so it was skipped."
  say "  That's fine: split a recording into shots from an .srt file instead (details: $HOME_DIR/whisper-install.log)."
  "$VENV/bin/python" -m pip install --quiet --upgrade "storyreel @ $SOURCE" || fail "couldn't install Storyreel"
fi
# pip skips a package whose version and address haven't changed, so an update would keep the old
# code: put the latest Storyreel in place whatever is installed (its libraries are in place already).
# --no-cache-dir: pip keeps the build of a download whose name looks like name-version (a branch such
# as claude/some-name), and would install that old build again instead of the branch's newest code.
"$VENV/bin/python" -m pip install --quiet --force-reinstall --no-deps --no-cache-dir "storyreel @ $SOURCE" || fail "couldn't update Storyreel"
ln -sf "$VENV/bin/storyreel" "$BIN/storyreel"
say "  Storyreel: installed"

# 3. ffmpeg and ffprobe (used to read, trim and check videos)
if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  say "  ffmpeg: already on this computer"
elif [ -x "$BIN/ffmpeg" ] && [ -x "$BIN/ffprobe" ]; then
  say "  ffmpeg: already installed"
else
  case "$(uname -s)" in Darwin) os=macos ;; Linux) os=linux ;; *) fail "unsupported system $(uname -s)" ;; esac
  case "$(uname -m)" in arm64|aarch64) arch=arm64 ;; x86_64|amd64) arch=amd64 ;; *) fail "unsupported processor $(uname -m)" ;; esac
  tmp="$(mktemp -d)"
  for tool in ffmpeg ffprobe; do
    say "  downloading $tool ($os $arch)..."
    curl -fsSL -o "$tmp/$tool.zip" "https://ffmpeg.martin-riedl.de/redirect/latest/$os/$arch/release/$tool.zip" \
      || fail "couldn't download $tool; install ffmpeg yourself and run this again"
    (cd "$tmp" && unzip -oq "$tool.zip")
    mv "$tmp/$tool" "$BIN/$tool"
    chmod +x "$BIN/$tool"
    [ "$os" = macos ] && xattr -d com.apple.quarantine "$BIN/$tool" 2>/dev/null || true
  done
  rm -rf "$tmp"
  say "  ffmpeg: installed"
fi

# 4. A launcher that opens the app (double-click on a Mac)
cat > "$BIN/storyreel-app" <<EOF
#!/bin/sh
export PATH="$BIN:\$PATH"
exec "$BIN/storyreel" app "\$@"
EOF
chmod +x "$BIN/storyreel-app"
if [ "$(uname -s)" = Darwin ]; then
  launcher="$HOME/Desktop/Storyreel.command"
  printf '#!/bin/sh\nexec "%s"\n' "$BIN/storyreel-app" > "$launcher"
  chmod +x "$launcher"
  say "  launcher: double-click Storyreel on your Desktop"
fi

# 5. Make `storyreel` available in new terminal windows
line="export PATH=\"$BIN:\$PATH\""
for rc in "$HOME/.zprofile" "$HOME/.bash_profile" "$HOME/.profile"; do
  add=no
  [ -f "$rc" ] && add=yes
  # macOS uses zsh: create ~/.zprofile if it isn't there yet
  [ "$rc" = "$HOME/.zprofile" ] && [ "$(uname -s)" = Darwin ] && add=yes
  if [ "$add" = yes ] && ! grep -qsF "$BIN" "$rc"; then
    printf '\n# storyreel\n%s\n' "$line" >> "$rc"
  fi
done

say ""
PATH="$BIN:$PATH" "$BIN/storyreel" doctor || true
say ""
say "Done. To start: $( [ "$(uname -s)" = Darwin ] && echo 'double-click Storyreel on your Desktop, or ' )run: $BIN/storyreel-app"
say "Already open? Press ↻ Reload at the top of Storyreel's page to switch to this version."
