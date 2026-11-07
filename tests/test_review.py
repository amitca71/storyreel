import socket
import threading
import urllib.request

from storyreel.render import Renderer
from storyreel.review import RANGE_CHUNK, QuietServer, make_handler


def start(project):
    server = QuietServer(("127.0.0.1", 0), make_handler(project))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_review_serves_video_ranges_and_survives_hangups(project, capsys):
    Renderer(project, "draft", takes=1, shot_ids=["S01"], log=lambda m: None).run()
    video = project.state.chosen("S01", "draft")["file"]
    server, base = start(project)
    try:
        assert "S01" in urllib.request.urlopen(base + "/").read().decode()
        req = urllib.request.Request(f"{base}/media/{video}", headers={"Range": "bytes=0-"})
        with urllib.request.urlopen(req) as r:
            assert r.status == 206
            assert len(r.read()) <= RANGE_CHUNK
        # A browser that asks for the file and hangs up straight away.
        for _ in range(5):
            s = socket.create_connection(server.server_address)
            s.sendall(f"GET /media/{video} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            s.close()
        assert urllib.request.urlopen(base + "/").status == 200
    finally:
        server.shutdown()
    assert "Traceback" not in capsys.readouterr().err


def test_parse_range():
    from storyreel.review import RANGE_CHUNK, parse_range

    assert parse_range("bytes=0-99", 1000) == (0, 99)
    assert parse_range("bytes=-100", 1000) == (900, 999)
    assert parse_range("bytes=10-", 1000) == (10, min(999, 10 + RANGE_CHUNK - 1))
    assert parse_range("bytes=5000-", 1000) is None
    assert parse_range("bytes=50-10", 1000) is None
    assert parse_range("bytes=abc-", 1000) is None
