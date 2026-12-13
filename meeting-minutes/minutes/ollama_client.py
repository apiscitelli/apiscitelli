"""Small Ollama client using only the Python standard library."""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from dataclasses import dataclass
import urllib.error
import urllib.parse
import urllib.request


class OllamaError(Exception):
    pass


class RequestAborted(OllamaError):
    """Raised when abort() stops a request (the user pressed Cancel)."""


@dataclass
class Activity:
    request_started: float | None  # time.monotonic() when the current request began
    first_token_at: float | None   # when the model started writing its answer
    last_token_at: float | None    # when the model last wrote something
    tokens: int                    # pieces of text written so far in this request


class OllamaClient:
    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "qwen3:8b",
        num_ctx: int = 16384,
        temperature: float = 0.2,
        timeout: int = 900,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.timeout = timeout
        self._send_think_flag = True
        self._lock = threading.Lock()
        self._connection: http.client.HTTPConnection | None = None
        self._aborted = False
        self._request_started: float | None = None
        self._first_token_at: float | None = None
        self._last_token_at: float | None = None
        self._tokens = 0

    # ------------------------------------------------------------------ helpers
    def abort(self) -> None:
        """Stop the request in progress (safe to call from another thread).

        Closing the connection also makes Ollama stop generating."""
        with self._lock:
            self._aborted = True
            connection = self._connection
        if connection is not None and connection.sock is not None:
            try:
                connection.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def activity(self) -> "Activity":
        """A snapshot of the request in progress, for showing that work is happening."""
        with self._lock:
            return Activity(self._request_started, self._first_token_at,
                            self._last_token_at, self._tokens)

    def _stream_chat(self, payload: dict) -> str:
        """POST to /api/chat with streaming on, and return the full reply text.

        Streaming lets us count the pieces (tokens) as the model writes them,
        so the window can show the model is working, and Cancel can stop it at once."""
        url = urllib.parse.urlsplit(self.base_url + "/api/chat")
        connection_class = (http.client.HTTPSConnection if url.scheme == "https"
                            else http.client.HTTPConnection)
        connection = connection_class(url.hostname, url.port, timeout=self.timeout)
        with self._lock:
            if self._aborted:
                raise RequestAborted("Cancelled")
            self._connection = connection
            self._request_started = time.monotonic()
            self._first_token_at = self._last_token_at = None
            self._tokens = 0
        parts: list[str] = []
        try:
            connection.request("POST", url.path, body=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                body = response.read().decode("utf-8", errors="replace")
                raise OllamaError(f"Ollama returned HTTP {response.status}: {body}")
            while True:
                line = response.readline()
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("error"):
                    raise OllamaError(f"Ollama reported an error: {data['error']}")
                piece = (data.get("message") or {}).get("content", "")
                if piece:
                    parts.append(piece)
                    now = time.monotonic()
                    with self._lock:
                        self._tokens += 1
                        self._last_token_at = now
                        if self._first_token_at is None:
                            self._first_token_at = now
                if data.get("done"):
                    break
        except (OSError, http.client.HTTPException) as exc:
            if self._aborted:
                raise RequestAborted("Cancelled") from exc
            if isinstance(exc, TimeoutError):
                raise OllamaError("Ollama stopped responding (timed out).") from exc
            raise OllamaError(
                f"Could not reach Ollama at {self.base_url}. Is Ollama running? ({exc})"
            ) from exc
        finally:
            with self._lock:
                self._connection = None
                self._request_started = None
            connection.close()
        if self._aborted:
            raise RequestAborted("Cancelled")
        return "".join(parts)

    def check(self) -> str:
        """Confirm Ollama is running and the model is installed. Returns a status message."""
        request = urllib.request.Request(self.base_url + "/api/tags")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                tags = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError) as exc:
            raise OllamaError(
                f"Could not reach Ollama at {self.base_url}. Start the Ollama app and try again."
            ) from exc
        names = {m.get("name", "") for m in tags.get("models", [])}
        wanted = self.model if ":" in self.model else self.model + ":latest"
        if wanted not in names and self.model not in names:
            raise OllamaError(
                f"Ollama is running, but the model '{self.model}' is not installed.\n"
                f"Open a terminal and run:  ollama pull {self.model}"
            )
        return f"Connected to Ollama. Model '{self.model}' is available."

    # -------------------------------------------------------------- main calls
    def chat(self, system: str, user: str, schema: dict | None = None) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": True,
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperature},
        }
        if schema is not None:
            payload["format"] = schema
        if self._send_think_flag:
            # qwen3 "thinking" is slow and not needed for this task.
            payload["think"] = False
        try:
            content = self._stream_chat(payload)
        except RequestAborted:
            raise
        except OllamaError as exc:
            # Older Ollama versions do not understand the "think" option.
            if self._send_think_flag and "think" in str(exc).lower():
                self._send_think_flag = False
                payload.pop("think", None)
                content = self._stream_chat(payload)
            else:
                raise
        return strip_thinking(content)

    def chat_json(self, system: str, user: str, schema: dict) -> dict:
        """Ask for JSON that follows `schema`; retry once if the reply is not valid JSON."""
        reply = self.chat(system, user, schema)
        try:
            return parse_json(reply)
        except ValueError:
            reply = self.chat(
                system,
                user + "\n\nIMPORTANT: Reply with valid JSON only, matching the requested structure.",
                schema,
            )
            return parse_json(reply)


def strip_thinking(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    return text.strip()


def parse_json(text: str) -> dict:
    text = strip_thinking(text)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("No JSON object found in model reply")
        try:
            value = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"Model reply was not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("Model reply was not a JSON object")
    return value
