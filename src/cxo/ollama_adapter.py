"""Small loopback-only Ollama HTTP adapter; no cloud fallback exists here."""

from __future__ import annotations

import json
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class OllamaError(RuntimeError):
    def __init__(self, category: str, detail: str) -> None:
        super().__init__(detail)
        self.category = category


def validate_loopback_endpoint(endpoint: str) -> str:
    parsed = urlparse(endpoint)
    if parsed.scheme != "http" or not parsed.hostname or parsed.username or parsed.password:
        raise OllamaError("unsafe_endpoint", "Ollama endpoint must be a plain loopback HTTP URL.")
    host = parsed.hostname
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host.casefold() == "localhost"
    if not local:
        raise OllamaError("unsafe_endpoint", "P5B supports loopback Ollama endpoints only.")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise OllamaError("unsafe_endpoint", "Ollama endpoint must not include a path or query.")
    return endpoint.rstrip("/")


@dataclass(frozen=True)
class OllamaStatus:
    reachable: bool
    model_available: bool | None
    error_category: str | None = None
    error: str | None = None


class OllamaAdapter:
    def __init__(self, endpoint: str, timeout_seconds: float = 30.0) -> None:
        self.endpoint = validate_loopback_endpoint(endpoint)
        self.timeout_seconds = timeout_seconds

    def _request(self, path: str, body: dict[str, object] | None = None) -> dict[str, object]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = Request(f"{self.endpoint}{path}", data=data,
                          headers={"Content-Type": "application/json"} if data else {},
                          method="POST" if data else "GET")
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:  # noqa: S310 local endpoint validated
                raw = response.read().decode("utf-8")
        except HTTPError as exc:
            raise OllamaError("http_error", f"Ollama returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError) as exc:
            raise OllamaError("unavailable", "Ollama is unavailable or timed out.") from exc
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise OllamaError("malformed_response", "Ollama returned malformed JSON.") from exc
        if not isinstance(decoded, dict):
            raise OllamaError("malformed_response", "Ollama returned an unexpected response shape.")
        return decoded

    def status(self, model: str) -> OllamaStatus:
        try:
            data = self._request("/api/tags")
            models = data.get("models")
            if not isinstance(models, list):
                raise OllamaError("malformed_response", "Ollama tags response has no models list.")
            names = {item.get("name") for item in models if isinstance(item, dict)}
            return OllamaStatus(True, model in names)
        except OllamaError as exc:
            return OllamaStatus(False, None, exc.category, str(exc))

    def generate(self, model: str, system: str, prompt: str) -> dict[str, object]:
        data = self._request(
            "/api/generate", {"model": model, "system": system, "prompt": prompt, "stream": False}
        )
        if not isinstance(data.get("response"), str) or not data.get("done", False):
            raise OllamaError("malformed_response", "Ollama generation response is incomplete.")
        return data
