"""Storyreel in a free Hugging Face Space.

The Space uses the Gradio SDK only for its free Python setup: Hugging Face installs
requirements.txt and packages.txt and runs this file, which starts Storyreel's own app (not Gradio)
on the Space's port. The app asks for the password in the STORYREEL_PASSWORD Secret.
"""

import os
import sys
from pathlib import Path

from storyreel.cli import main

port = os.environ.get("GRADIO_SERVER_PORT") or os.environ.get("PORT") or "7860"
workspace = Path.home() / "work"
# argv[0] stays this file, so ↻ Reload in the app starts this file again.
sys.argv = [os.path.abspath(__file__), "app", "--host", "0.0.0.0", "--port", port,
            "--workspace", str(workspace), "--no-browser"]
main()
