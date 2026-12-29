"""Runs llama.cpp as a local server, behind the same greedy call as our own loops.

llama.cpp is a separate program. We start `llama-server` on 127.0.0.1, send it
token ids, and read tokens back as they are made. Nothing leaves the laptop.

    with LlamaServer("model.gguf", device="mps") as llama:
        tokens = llama.greedy([1, 2, 3], max_new_tokens=20)
"""

import http.client
import json
import re
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Collection, Sequence


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LlamaServer:
    def __init__(self, gguf_path, device: str = "mps", context: int = 8192,
                 binary: str = "llama-server", start_timeout: float = 180):
        self.binary = binary
        self.port = _free_port()
        self._log = tempfile.TemporaryFile()
        gpu = ["--n-gpu-layers", "all"] if device == "mps" else ["--device", "none"]
        self.process = subprocess.Popen(
            [binary, "--model", str(gguf_path), "--host", "127.0.0.1", "--port", str(self.port),
             "--offline", "--ctx-size", str(context), "--parallel", "1", "--fit", "off",
             # Load the weights into real memory. With mmap they would not be counted.
             "--load-mode", "none", *gpu],
            stdout=self._log, stderr=subprocess.STDOUT)
        try:
            self._wait_until_ready(start_timeout)
        except BaseException:
            self.close()
            raise

    def _wait_until_ready(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"llama-server stopped while loading:\n{self.log_tail()}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    return
            except OSError:
                pass  # not listening yet
            finally:
                conn.close()
            time.sleep(0.05)
        raise TimeoutError(f"llama-server not ready after {timeout}s:\n{self.log_tail()}")

    def version(self) -> str:
        out = subprocess.run([self.binary, "--version"], capture_output=True, text=True)
        return re.search(r"version: (\S+)", out.stdout + out.stderr)[1]

    def log_tail(self, size: int = 2000) -> str:
        self._log.seek(0)
        return self._log.read()[-size:].decode(errors="replace")

    def greedy(
        self,
        prompt_ids: Sequence[int],
        max_new_tokens: int,
        stop_ids: Collection[int] = (),
        on_token: Callable[[int], None] | None = None,
        ignore_eos: bool = False,
    ) -> list[int]:
        """Like generate.greedy_cached. Every call reads its prompt from scratch.

        llama.cpp also stops by itself right after the model's end token
        (included). ignore_eos=True turns this off.
        Raises RuntimeError if the context fills up before the answer is done.
        """
        if not prompt_ids:
            raise ValueError("expected a non-empty prompt")
        body = json.dumps({
            "prompt": list(prompt_ids), "n_predict": max_new_tokens, "stream": True,
            "temperature": 0, "cache_prompt": False, "return_tokens": True,
            "ignore_eos": ignore_eos,
        })
        new: list[int] = []
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=600)
        try:
            conn.request("POST", "/completion", body, {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"llama-server error {response.status}: {response.read()[:500]!r}")
            for line in response:
                if line.startswith(b"error:"):
                    raise RuntimeError(f"llama-server error: {line[:500]!r}")
                if not line.startswith(b"data: ") or line.startswith(b"data: [DONE]"):
                    continue
                event = json.loads(line[6:])
                if "error" in event:
                    raise RuntimeError(f"llama-server error: {event['error']}")
                if event.get("stop"):
                    # "limit" means max_new_tokens or a full context. Only the first is a whole answer.
                    if event["stop_type"] == "limit" and event["tokens_predicted"] < max_new_tokens:
                        raise RuntimeError(
                            f"llama-server context is full: {len(prompt_ids)} prompt tokens left room "
                            f"for {event['tokens_predicted']} of {max_new_tokens} new tokens")
                    return new
                for token in event["tokens"]:
                    new.append(token)
                    if on_token:
                        on_token(token)
                    if token in stop_ids:
                        return new  # closing the connection makes the server stop too
        finally:
            conn.close()
        raise RuntimeError(f"llama-server ended the answer early:\n{self.log_tail()}")

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self._log.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
