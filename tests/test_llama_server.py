"""Tests against a tiny fake llama-server, so no model or llama.cpp is needed."""

import stat
import sys

import pytest

from perch.engine.llama_server import LlamaServer

FAKE = """
import json, sys
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer

if "{mode}" == "crash":
    print("cannot load model")
    sys.exit(1)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["temperature"] == 0 and body["cache_prompt"] is False
        self.send_response(200)
        self.end_headers()
        last = body["prompt"][-1]
        for i in range(body["n_predict"]):
            self.event({{"tokens": [last + 1 + i], "stop": False}})
        if "{mode}" != "cut":
            self.event({{"tokens": [], "stop": True}})

    def event(self, data):
        self.wfile.write(b"data: " + json.dumps(data).encode() + b"\\n\\n")

    def log_message(self, *args):
        pass

port = int(sys.argv[sys.argv.index("--port") + 1])
# Not HTTPServer: it does a reverse DNS lookup before it listens, which hangs on GitHub's Macs.
TCPServer.allow_reuse_address = True
TCPServer(("127.0.0.1", port), Handler).serve_forever()
"""


@pytest.fixture
def fake(tmp_path):
    def make(mode="ok"):
        script = tmp_path / f"fake_{mode}.py"
        script.write_text(FAKE.format(mode=mode))
        # A shell wrapper, because a "#!" line cannot hold a Python path with spaces.
        path = tmp_path / f"llama-{mode}"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return LlamaServer("model.gguf", binary=str(path), start_timeout=20)
    return make


def test_returns_new_tokens_and_reports_each_one(fake):
    seen = []
    with fake() as llama:
        assert llama.greedy([3, 4, 5], 4, on_token=seen.append) == [6, 7, 8, 9]
    assert seen == [6, 7, 8, 9]


def test_stops_after_stop_token(fake):
    with fake() as llama:
        assert llama.greedy([5], 10, stop_ids={8}) == [6, 7, 8]


def test_rejects_empty_prompt(fake):
    with fake() as llama, pytest.raises(ValueError):
        llama.greedy([], 4)


def test_close_stops_the_server(fake):
    with fake() as llama:
        assert llama.process.poll() is None
    assert llama.process.poll() is not None


def test_failed_start_shows_the_server_log(fake):
    with pytest.raises(RuntimeError, match="cannot load model"):
        fake("crash")


def test_cut_off_answer_is_an_error_not_a_short_answer(fake):
    with fake("cut") as llama, pytest.raises(RuntimeError, match="ended the answer early"):
        llama.greedy([1], 3)
