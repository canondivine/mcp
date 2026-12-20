"""imagine_api.py against a local mock of the xAI video API (no network, no spending)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "skills" / "video-creation" / "scripts" / "imagine_api.py"
KEY = "xai-test-secret-123"
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048


class Mock:
    def __init__(self):
        self.requests = []
        self.polls = 0
        self.final = "done"


@pytest.fixture()
def server():
    state = Mock()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n))
            state.requests.append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                return self._json(401, {"error": "bad key"})
            self._json(200, {"request_id": "req-1"})

        def do_GET(self):
            state.requests.append(("GET", self.path, self.headers.get("Authorization"), None))
            if self.path.startswith("/files/"):
                self.send_response(200)
                self.send_header("Content-Length", str(len(FAKE_MP4)))
                self.end_headers()
                self.wfile.write(FAKE_MP4)
                return
            state.polls += 1
            if state.polls < 3:
                return self._json(200, {"status": "pending", "progress": 30 * state.polls})
            if state.final == "failed":
                return self._json(200, {"status": "failed", "error": {"code": "invalid_argument", "message": "nope"}})
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            self._json(200, {"status": "done", "model": "grok-imagine-video-1.5", "usage": {"cost_in_usd_ticks": 1},
                             "video": {"url": f"{host}/files/out.mp4", "duration": 8, "respect_moderation": True}})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    state.url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    yield state
    srv.shutdown()


def run(*args, key=KEY):
    env = dict(os.environ)
    env.pop("XAI_API_KEY", None)
    if key:
        env["XAI_API_KEY"] = key
    return subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, env=env)


@pytest.fixture()
def still(tmp_path):
    p = tmp_path / "still.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    return p


def test_estimate_lists_models():
    p = run("estimate", "--duration", "8", "--count", "14", key=None)
    assert p.returncode == 0
    assert "grok-imagine-video-1.5: 14 x 8 s = about $8.96" in p.stdout


def test_nothing_is_sent_without_yes(server, still, tmp_path):
    p = run("video", "--image", still, "--loop", "--prompt", "mist", "--out", tmp_path / "c.mp4",
            "--base-url", server.url)
    assert p.returncode == 2 and "--yes" in p.stdout
    assert server.requests == []


def test_dry_run_shows_request_without_key(server, still, tmp_path):
    p = run("video", "--image", still, "--loop", "--duration", "10", "--resolution", "1080p", "--out",
            tmp_path / "c.mp4", "--dry-run", "--base-url", server.url, key=None)
    assert p.returncode == 0, p.stderr
    assert '"last_frame"' in p.stdout and "data:image/png;base64," in p.stdout
    assert server.requests == []


def test_loop_generation_downloads_clip_and_sidecar(server, still, tmp_path):
    out = tmp_path / "clips" / "C_take1.mp4"
    p = run("video", "--image", still, "--loop", "--duration", "10", "--resolution", "1080p", "--silent",
            "--prompt", "Slow push in. Sound: low wind.", "--out", out, "--yes", "--poll", "0.05",
            "--base-url", server.url)
    assert p.returncode == 0, p.stdout + p.stderr
    method, path, auth, body = server.requests[0]
    assert (method, path, auth) == ("POST", "/v1/videos/generations", f"Bearer {KEY}")
    assert body["model"] == "grok-imagine-video-1.5" and body["duration"] == 10 and body["resolution"] == "1080p"
    assert body["image"] == body["last_frame"] and body["image"]["url"].startswith("data:image/png;base64,")
    assert body["generate_audio"] is False and "aspect_ratio" not in body
    assert out.read_bytes() == FAKE_MP4
    side = json.loads(Path(str(out) + ".json").read_text())
    assert side["request_id"] == "req-1" and side["duration"] == 8
    # images are shortened in the sidecar, never copied whole
    assert all(len(v) < 80 for v in json.dumps(side).split('"') if v.startswith("data:"))
    assert KEY not in p.stdout + p.stderr + json.dumps(side)


def test_failed_generation_exits_1(server, tmp_path):
    server.final = "failed"
    p = run("video", "--prompt", "x", "--out", tmp_path / "f.mp4", "--yes", "--poll", "0.05", "--base-url", server.url)
    assert p.returncode == 1 and "invalid_argument" in p.stderr
    assert not (tmp_path / "f.mp4").exists()


def test_missing_key_is_explained(tmp_path):
    p = run("video", "--prompt", "x", "--out", tmp_path / "f.mp4", "--yes", key=None)
    assert p.returncode == 2 and "Vault" in p.stderr


@pytest.mark.parametrize("args, msg", [
    (["--model", "grok-imagine-video", "--image", "IMG", "--loop"], "classic"),
    (["--resolution", "1080p", "--ref", "IMG"], "720p"),
    (["--keyframe", "9=IMG", "--duration", "8"], "inside the clip"),
    (["--duration", "20"], "1-15"),
])
def test_invalid_requests_are_refused_locally(args, msg, still, tmp_path, server):
    args = [str(still) if x == "IMG" else x.replace("IMG", str(still)) for x in args]
    p = run("video", "--prompt", "x", *args, "--out", tmp_path / "x.mp4", "--yes", "--base-url", server.url)
    assert p.returncode == 2 and msg in p.stderr, p.stderr
    assert server.requests == []


def test_extend_uses_sidecar_url(server, tmp_path):
    src = tmp_path / "s04_take1.mp4"
    src.write_bytes(FAKE_MP4)
    Path(str(src) + ".json").write_text(json.dumps({"source_url_temporary": "https://vidgen.example/abc.mp4"}))
    out = tmp_path / "s04_ext.mp4"
    p = run("extend", "--video", src, "--duration", "6", "--prompt", "continue", "--out", out, "--yes",
            "--poll", "0.05", "--base-url", server.url)
    assert p.returncode == 0, p.stderr
    _m, path, _a, body = server.requests[0]
    assert path == "/v1/videos/extensions"
    assert body == {"model": "grok-imagine-video", "duration": 6, "video": {"url": "https://vidgen.example/abc.mp4"},
                    "prompt": "continue"}
    assert out.exists()
