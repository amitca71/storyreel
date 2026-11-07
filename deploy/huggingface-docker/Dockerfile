# Storyreel as a Hugging Face Space (Docker, where available; the free version is in deploy/huggingface).
# Copy this file and README.md into a new Docker Space;
# see README.md for the Secrets it needs. Hugging Face builds it and runs the app on port 7860.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg git \
 && rm -rf /var/lib/apt/lists/*

# Hugging Face runs Spaces as user 1000, with its home folder writable.
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1

# The version to install: a branch or tag of github.com/sapano777/storyreel. To update the
# Space to the newest version: Settings > Factory rebuild.
ARG STORYREEL_REF=main
RUN pip install --no-cache-dir --user \
    "storyreel[whisper] @ git+https://github.com/sapano777/storyreel@${STORYREEL_REF}"

WORKDIR /home/user
EXPOSE 7860
# --host 0.0.0.0 makes the app ask for the password in the STORYREEL_PASSWORD Secret.
CMD ["storyreel", "app", "--host", "0.0.0.0", "--port", "7860", "--workspace", "/home/user/work", "--no-browser"]
