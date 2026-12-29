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
        # Like the real server: a full context ends the answer with "limit" too.
        count = min(body["n_predict"], context - len(body["prompt"]))
        tokens = [last + 1 + i for i in range(count)]
        final = {{"tokens": [], "stop": True, "tokens_predicted": count,
                 "stop_type": "eos" if "{mode}" == "eos" else "limit"}}
        if not body["stream"]:
            if "{mode}" == "differs":
                tokens[0] += 100
            self.wfile.write(json.dumps({{**final, "tokens": tokens}}).encode())
            return
        for i, token in enumerate(tokens):
            # Like the real server: tokens 2 and 3 only start a character, so they are never streamed.
            if "{mode}" in ("split", "differs") and i in (1, 2):
                continue
            self.event({{"tokens": [token], "stop": False, "tokens_predicted": i + 1}})
        if "{mode}" != "cut":
            self.event(final)

    def event(self, data):
        self.wfile.write(b"data: " + json.dumps(data).encode() + b"\\n\\n")

    def log_message(self, *args):
        pass

port = int(sys.argv[sys.argv.index("--port") + 1])
context = int(sys.argv[sys.argv.index("--ctx-size") + 1])
# Not HTTPServer: it does a reverse DNS lookup before it listens, which hangs on GitHub's Macs.
TCPServer.allow_reuse_address = True
TCPServer(("127.0.0.1", port), Handler).serve_forever()
"""


@pytest.fixture
def fake(tmp_path):
    def make(mode="ok", context=8192):
        script = tmp_path / f"fake_{mode}.py"
        script.write_text(FAKE.format(mode=mode))
        # A shell wrapper, because a "#!" line cannot hold a Python path with spaces.
        path = tmp_path / f"llama-{mode}"
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return LlamaServer("model.gguf", context=context, binary=str(path), start_timeout=20)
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


def test_full_context_is_an_error_not_a_short_answer(fake):
    with fake(context=6) as llama, pytest.raises(RuntimeError, match="context is full"):
        llama.greedy([1, 2, 3], 4)


def test_answer_that_just_fits_the_context_is_fine(fake):
    with fake(context=6) as llama:
        assert llama.greedy([1, 2, 3], 3) == [4, 5, 6]


def test_end_token_in_the_last_context_slot_is_a_whole_answer(fake):
    with fake("eos", context=6) as llama:
        assert llama.greedy([1, 2, 3], 4) == [4, 5, 6]


def test_character_split_over_tokens_keeps_every_token(fake):
    seen = []
    with fake("split") as llama:
        assert llama.greedy([5], 5, on_token=seen.append) == [6, 7, 8, 9, 10]
    assert seen == [6, 7, 8, 9, 10]


def test_answer_that_ends_inside_a_character_keeps_every_token(fake):
    with fake("split") as llama:
        assert llama.greedy([5], 3) == [6, 7, 8]


def test_split_character_still_stops_after_stop_token(fake):
    seen = []
    with fake("split") as llama:
        assert llama.greedy([5], 10, stop_ids={9}, on_token=seen.append) == [6, 7, 8, 9]
    assert seen == [6, 7, 8, 9]


def test_split_character_and_full_context_is_an_error(fake):
    with fake("split", context=6) as llama, pytest.raises(RuntimeError, match="context is full"):
        llama.greedy([5], 10)


def test_second_answer_that_differs_is_an_error(fake):
    with fake("differs") as llama, pytest.raises(RuntimeError, match="different answer"):
        llama.greedy([5], 5)


def test_says_if_the_whole_answer_was_streamed(fake):
    with fake("split") as llama:
        llama.greedy([5], 5)
        assert not llama.streamed
        llama.greedy([5], 1)
        assert llama.streamed


def test_server_keeps_no_old_prompts_in_memory(fake):
    with fake() as llama:
        args = llama.process.args
    assert args[args.index("--cache-ram") + 1] == "0"
