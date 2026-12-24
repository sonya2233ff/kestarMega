"""Local Ollama vision fallback for Kijiji posting.

Playwright selectors stay the primary path. This module is used only after a
required click or field is missing. Screenshots go to a loopback Ollama server
and are never sent to a paid cloud API.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger("poster.vision")

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_VISION_MODEL = "moondream"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
GENERATE_TIMEOUT_SEC = 120
PROBE_TIMEOUT_SEC = 3

JSON_BLOCK = re.compile(r"\{[^{}]*\}", re.S)
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


class VisionFallbackError(RuntimeError):
    """Raised when the local vision fallback cannot run or cannot find a control."""


def ollama_base_url() -> str:
    """Return the configured Ollama URL after rejecting non-local hosts."""
    raw = (os.environ.get("KESTAR_OLLAMA_URL") or DEFAULT_OLLAMA_URL).strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in LOOPBACK_HOSTS:
        raise VisionFallbackError(
            "Local vision fallback only talks to Ollama on this machine "
            f"(http://127.0.0.1:11434). Refusing non-local URL {raw!r}."
        )
    return raw.rstrip("/")


def vision_model_name() -> str:
    """Return the local Ollama vision model name."""
    name = (os.environ.get("KESTAR_VISION_MODEL") or DEFAULT_VISION_MODEL).strip()
    return name or DEFAULT_VISION_MODEL


def ollama_not_running_message(url: str | None = None, model: str | None = None) -> str:
    """Clear operator error when Ollama is not listening."""
    target = url or DEFAULT_OLLAMA_URL
    model_name = model or vision_model_name()
    return (
        f"Local vision fallback needs Ollama at {target}, but it is not running. "
        f"Install Ollama, run `ollama pull {model_name}`, leave Ollama running, then retry. "
        "Playwright selectors remain the primary path; this check runs only after a "
        "required click or field was missing."
    )


def ollama_model_missing_message(url: str, model: str) -> str:
    return (
        f"Ollama is running at {url} but the local vision model {model!r} is not available. "
        f"Run `ollama pull {model}` and leave Ollama running, then retry."
    )


def _request_json(
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = PROBE_TIMEOUT_SEC,
) -> dict[str, Any]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="GET" if payload is None else "POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:240]
        raise VisionFallbackError(
            f"Local Ollama at {url} returned HTTP {exc.code}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        raise VisionFallbackError(ollama_not_running_message(ollama_base_url())) from exc
    except TimeoutError as exc:
        raise VisionFallbackError(
            f"Local Ollama at {url} did not respond in time."
        ) from exc
    try:
        parsed = json.loads(body) if body else {}
    except json.JSONDecodeError as exc:
        raise VisionFallbackError(
            f"Local Ollama at {url} returned a non-JSON response."
        ) from exc
    if not isinstance(parsed, dict):
        raise VisionFallbackError(f"Local Ollama at {url} returned an unexpected payload.")
    return parsed


def ensure_ollama_ready() -> tuple[str, str]:
    """Confirm loopback Ollama is up and the vision model is present.

    Call this only after Playwright selectors have already failed.
    """
    url = ollama_base_url()
    model = vision_model_name()
    try:
        tags = _request_json(f"{url}/api/tags", timeout=PROBE_TIMEOUT_SEC)
    except VisionFallbackError as exc:
        if "not running" in str(exc) or "did not respond" in str(exc):
            raise VisionFallbackError(ollama_not_running_message(url, model)) from exc
        raise
    names: set[str] = set()
    for item in tags.get("models") or []:
        if not isinstance(item, dict):
            continue
        for key in ("name", "model"):
            value = str(item.get(key) or "").strip()
            if value:
                names.add(value)
                names.add(value.split(":")[0])
    if model not in names and model.split(":")[0] not in names:
        raise VisionFallbackError(ollama_model_missing_message(url, model))
    return url, model


def _parse_model_target(text: str, width: int, height: int) -> dict[str, Any]:
    """Extract click coordinates and an optional label from a vision reply."""
    blob = text.strip()
    match = JSON_BLOCK.search(blob)
    data: dict[str, Any] = {}
    if match:
        try:
            loaded = json.loads(match.group(0))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}

    label = str(data.get("label") or data.get("text") or data.get("name") or "").strip()
    x = data.get("x", data.get("cx"))
    y = data.get("y", data.get("cy"))
    if x is None or y is None:
        numbers = [float(n) for n in NUMBER.findall(blob)]
        if len(numbers) >= 2:
            x, y = numbers[0], numbers[1]
    try:
        x_val = float(x)
        y_val = float(y)
    except (TypeError, ValueError) as exc:
        raise VisionFallbackError(
            "Local vision model did not return click coordinates. "
            f"Reply was: {blob[:240]}"
        ) from exc

    if 0.0 <= x_val <= 1.0 and 0.0 <= y_val <= 1.0:
        x_val *= width
        y_val *= height

    x_px = int(round(min(max(x_val, 0), max(width - 1, 0))))
    y_px = int(round(min(max(y_val, 0), max(height - 1, 0))))
    return {"x": x_px, "y": y_px, "label": label, "raw": blob}


def locate_control(
    screenshot_png: bytes,
    instruction: str,
    width: int,
    height: int,
) -> dict[str, Any]:
    """Ask the local Ollama vision model where to click on a screenshot."""
    url, model = ensure_ollama_ready()
    prompt = (
        "You are looking at a browser screenshot of a Kijiji page. "
        f"The image is {width} by {height} pixels. Origin is the top-left corner. "
        f"Find this control: {instruction}. "
        "Reply with JSON only, no markdown: "
        '{"x": <center x pixel>, "y": <center y pixel>, "label": "<visible text>"}. '
        "Do not include passwords, emails, or any other personal data."
    )
    payload = {
        "model": model,
        "prompt": prompt,
        "images": [base64.b64encode(screenshot_png).decode("ascii")],
        "stream": False,
    }
    logger.info("Asking local Ollama model %s where to %s", model, instruction)
    result = _request_json(
        f"{url}/api/generate",
        payload=payload,
        timeout=GENERATE_TIMEOUT_SEC,
    )
    reply = str(result.get("response") or "").strip()
    if not reply:
        raise VisionFallbackError(
            f"Local vision model {model!r} returned an empty reply for: {instruction}"
        )
    target = _parse_model_target(reply, width, height)
    logger.info(
        "Local vision chose (%s, %s) label=%r for %s",
        target["x"],
        target["y"],
        target["label"],
        instruction,
    )
    return target
