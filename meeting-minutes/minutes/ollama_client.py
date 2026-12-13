"""Small Ollama client using only the Python standard library."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request


class OllamaError(Exception):
    pass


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

    # ------------------------------------------------------------------ helpers
    def _post(self, path: str, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise OllamaError(f"Ollama returned HTTP {exc.code}: {body}") from exc
        except urllib.error.URLError as exc:
            raise OllamaError(
                f"Could not reach Ollama at {self.base_url}. Is Ollama running? ({exc.reason})"
            ) from exc
        except TimeoutError as exc:
            raise OllamaError("Ollama took too long to respond (timed out).") from exc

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
