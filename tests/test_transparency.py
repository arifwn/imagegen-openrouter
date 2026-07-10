"""Tests for the transparent icon/sprite workflow.

This is a headline use case: an agent generates an asset on a flat chroma-key
background, then cuts the background out to alpha with ``remove_chroma_key.py`` so the
resulting PNG can be dropped straight into UI/game code.

These tests exercise the real chroma-key removal (no mocking of the image math) and the
end-to-end flow from ``image_gen`` generation through the cutout. They require Pillow.
"""

from __future__ import annotations

import base64

import pytest

pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

import image_gen  # noqa: E402
import remove_chroma_key  # noqa: E402

KEY_GREEN = (0, 255, 0)
SUBJECT_RED = (200, 30, 30)


def _make_icon(path, *, size=32, box=(8, 8, 24, 24), bg=KEY_GREEN, subject=SUBJECT_RED):
    """A flat chroma-key background with an opaque solid-color subject in the center."""
    img = Image.new("RGB", (size, size), bg)
    pixels = img.load()
    left, top, right, bottom = box
    for y in range(top, bottom):
        for x in range(left, right):
            pixels[x, y] = subject
    img.save(str(path), format="PNG")
    return path


def _run_removal(argv):
    """Drive remove_chroma_key exactly like its main(): parse, validate, run."""
    args = remove_chroma_key._build_parser().parse_args(argv)
    remove_chroma_key._validate_args(args)
    remove_chroma_key._remove_chroma_key(args)


def _corners(size):
    w = h = size
    return [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]


# ---------------------------------------------------------------------------
# Chroma-key removal produces a usable transparent cutout
# ---------------------------------------------------------------------------


def test_cutout_has_transparent_bg_and_opaque_subject(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    out = tmp_path / "icon.png"
    _run_removal(
        [
            "--input", str(src),
            "--out", str(out),
            "--auto-key", "border",
            "--soft-matte",
            "--transparent-threshold", "12",
            "--opaque-threshold", "220",
            "--despill",
        ]
    )

    with Image.open(out) as res:
        assert res.mode == "RGBA"  # alpha channel present
        pixels = res.load()
        # Every corner (pure background) is fully transparent.
        for corner in _corners(32):
            assert pixels[corner][3] == 0, f"corner {corner} not transparent"
        # A background pixel just outside the subject is transparent too.
        assert pixels[2, 16][3] == 0
        # The subject center is fully opaque and keeps its (reddish) color.
        r, g, b, a = pixels[16, 16]
        assert a == 255
        assert r > g and r > b


def test_cutout_actually_removes_most_of_the_background(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    out = tmp_path / "icon.png"
    _run_removal(["--input", str(src), "--out", str(out), "--auto-key", "border", "--soft-matte"])

    with Image.open(out) as res:
        total, transparent, _partial = remove_chroma_key._alpha_counts(res)
    # Subject is a 16x16 block inside 32x32, so ~75% of pixels are background.
    assert transparent > total * 0.5


def test_explicit_key_color_path(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    out = tmp_path / "icon.png"
    # No --auto-key: uses the explicit --key-color instead of sampling the border.
    _run_removal(
        ["--input", str(src), "--out", str(out), "--key-color", "#00ff00", "--soft-matte"]
    )
    with Image.open(out) as res:
        assert res.mode == "RGBA"
        assert res.load()[(0, 0)][3] == 0


def test_webp_output_preserves_alpha(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    out = tmp_path / "icon.webp"
    _run_removal(["--input", str(src), "--out", str(out), "--auto-key", "border", "--soft-matte"])
    assert out.exists()
    with Image.open(out) as res:
        assert "A" in res.convert("RGBA").getbands()


# ---------------------------------------------------------------------------
# Validation guards
# ---------------------------------------------------------------------------


def test_rejects_non_alpha_output_format(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    with pytest.raises(SystemExit):
        _run_removal(["--input", str(src), "--out", str(tmp_path / "icon.jpg")])


def test_rejects_inverted_soft_matte_thresholds(tmp_path):
    src = _make_icon(tmp_path / "icon-green.png")
    with pytest.raises(SystemExit):
        _run_removal(
            [
                "--input", str(src),
                "--out", str(tmp_path / "icon.png"),
                "--soft-matte",
                "--transparent-threshold", "200",
                "--opaque-threshold", "100",
            ]
        )


def test_rejects_missing_input(tmp_path):
    with pytest.raises(SystemExit):
        _run_removal(["--input", str(tmp_path / "nope.png"), "--out", str(tmp_path / "o.png")])


# ---------------------------------------------------------------------------
# End-to-end: generate an icon on a chroma-key background, then cut it out
# ---------------------------------------------------------------------------


def test_generate_then_cutout_transparent_sprite(tmp_path, monkeypatch):
    # The model "returns" an asset rendered on a flat green background.
    seed = _make_icon(tmp_path / "seed.png")
    data_url = "data:image/png;base64," + base64.b64encode(seed.read_bytes()).decode("ascii")
    monkeypatch.setattr(
        image_gen,
        "_post_chat_completion",
        lambda payload: {"choices": [{"message": {"images": [{"image_url": {"url": data_url}}]}}]},
    )
    monkeypatch.setenv(image_gen.API_KEY_ENV, "test-key")

    # Step 1: generate the raw asset (agent prompts for a flat #00ff00 background).
    raw = tmp_path / "coin-green.png"
    image_gen.main(
        [
            "generate",
            "--prompt", "a gold coin icon, centered, on a perfectly flat solid #00ff00 background",
            "--out", str(raw),
        ]
    )
    assert raw.exists()

    # Step 2: cut the background out to alpha for use in UI/game code.
    sprite = tmp_path / "coin.png"
    _run_removal(
        [
            "--input", str(raw),
            "--out", str(sprite),
            "--auto-key", "border",
            "--soft-matte",
            "--transparent-threshold", "12",
            "--opaque-threshold", "220",
            "--despill",
        ]
    )

    with Image.open(sprite) as res:
        assert res.mode == "RGBA"
        pixels = res.load()
        w, h = res.size
        assert pixels[0, 0][3] == 0  # transparent background
        assert pixels[w // 2, h // 2][3] == 255  # opaque subject
