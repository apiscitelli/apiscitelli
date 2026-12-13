"""Small Ollama client using only the Python standard library."""

from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request


class OllamaError(Exception):
    pass


class RequestAborted(OllamaError):
    """Raised when abort() stops a request (the user pressed Cancel)."""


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

    def _post(self, path: str, payload: dict) -> dict:
        url = urllib.parse.urlsplit(self.base_url + path)
        connection_class = (http.client.HTTPSConnection if url.scheme == "https"
                            else http.client.HTTPConnection)
        connection = connection_class(url.hostname, url.port, timeout=self.timeout)
        with self._lock:
            if self._aborted:
                raise RequestAborted("Cancelled")
            self._connection = connection
        try:
            connection.request("POST", url.path, body=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            body = response.read().decode("utf-8", errors="replace")
        except (OSError, http.client.HTTPException) as exc:
            if self._aborted:
                raise RequestAborted("Cancelled") from exc
            if isinstance(exc, TimeoutError):
                raise OllamaError("Ollama took too long to respond (timed out).") from exc
            raise OllamaError(
                f"Could not reach Ollama at {self.base_url}. Is Ollama running? ({exc})"
            ) from exc
        finally:
            with self._lock:
                self._connection = None
            connection.close()
        if self._aborted:
            raise RequestAborted("Cancelled")
        if response.status != 200:
            raise OllamaError(f"Ollama returned HTTP {response.status}: {body}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise OllamaError(f"Unexpected reply from Ollama: {body[:200]}") from exc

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
            "stream": False,
            "options": {"num_ctx": self.num_ctx, "temperature": self.temperature},
        }
        if schema is not None:
            payload["format"] = schema
        if self._send_think_flag:
            # qwen3 "thinking" is slow and not needed for this task.
            payload["think"] = False
        try:
            result = self._post("/api/chat", payload)
        except RequestAborted:
            raise
        except OllamaError as exc:
            # Older Ollama versions do not understand the "think" option.
            if self._send_think_flag and "think" in str(exc).lower():
                self._send_think_flag = False
                payload.pop("think", None)
                result = self._post("/api/chat", payload)
            else:
                raise
        content = result.get("message", {}).get("content", "")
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
