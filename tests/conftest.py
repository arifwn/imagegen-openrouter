"""Shared pytest fixtures for the imagegen CLI tests.

All tests run fully offline: the single network seam ``image_gen._post_chat_completion``
is monkeypatched, so no API key and no network are required.
"""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest

# Make ``scripts/image_gen.py`` importable as ``image_gen``.
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import image_gen  # noqa: E402


# A minimal but valid 1x1 PNG (transparent pixel).
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def png_b64() -> str:
    """Raw base64 of a valid 1x1 PNG (no data-URL prefix)."""
    return base64.b64encode(_PNG_1X1).decode("ascii")


@pytest.fixture
def fake_png_data_url(png_b64: str) -> str:
    """A valid 1x1 PNG as a data URL, as OpenRouter returns generated images."""
    return f"data:image/png;base64,{png_b64}"


@pytest.fixture
def make_response(fake_png_data_url):
    """Factory for a canned OpenRouter chat-completions response with N images."""

    def _make(count: int = 1, text: str | None = None):
        message = {"role": "assistant", "content": text or ""}
        message["images"] = [
            {"type": "image_url", "image_url": {"url": fake_png_data_url}} for _ in range(count)
        ]
        return {"choices": [{"message": message}]}

    return _make


@pytest.fixture
def mock_post(monkeypatch, make_response):
    """Patch the network seam. Records calls; returns a one-image response by default.

    Access recorded payloads via ``mock_post.calls``.
    """

    class Recorder:
        def __init__(self):
            self.calls = []
            self.response = make_response(1)

        def __call__(self, payload):
            self.calls.append(payload)
            return self.response

    recorder = Recorder()
    monkeypatch.setattr(image_gen, "_post_chat_completion", recorder)
    return recorder


@pytest.fixture
def api_key(monkeypatch):
    """Set a dummy API key so _ensure_api_key passes without a real one."""
    monkeypatch.setenv(image_gen.API_KEY_ENV, "test-key")
