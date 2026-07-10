"""Offline unit tests for the OpenRouter imagegen CLI.

No network, no API key: the transport seam is mocked via the ``mock_post`` fixture.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

import image_gen


# ---------------------------------------------------------------------------
# Configuration / model resolution
# ---------------------------------------------------------------------------


def test_resolve_model_precedence(monkeypatch):
    monkeypatch.delenv(image_gen.DEFAULT_MODEL_ENV, raising=False)
    assert image_gen._resolve_model(None) == image_gen.FALLBACK_MODEL
    assert image_gen._resolve_model("acme/model") == "acme/model"

    monkeypatch.setenv(image_gen.DEFAULT_MODEL_ENV, "env/model")
    assert image_gen._resolve_model(None) == "env/model"
    # Explicit flag still wins over the env default.
    assert image_gen._resolve_model("acme/model") == "acme/model"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_augment_prompt_fields_builds_spec():
    out = image_gen._augment_prompt_fields(
        True,
        "a mug",
        {"use_case": "product-mockup", "style": "studio photo", "aspect_ratio": "16:9"},
    )
    assert "Use case: product-mockup" in out
    assert "Primary request: a mug" in out
    assert "Style/medium: studio photo" in out
    assert "Aspect ratio: 16:9" in out


def test_augment_prompt_fields_disabled_returns_prompt():
    assert image_gen._augment_prompt_fields(False, "a mug", {"style": "x"}) == "a mug"


def test_normalize_output_format():
    assert image_gen._normalize_output_format(None) == "png"
    assert image_gen._normalize_output_format("JPG") == "jpeg"
    assert image_gen._normalize_output_format("webp") == "webp"
    with pytest.raises(SystemExit):
        image_gen._normalize_output_format("gif")


def test_slugify():
    assert image_gen._slugify("A Red Panda!") == "a-red-panda"
    assert image_gen._slugify("   ") == "job"


def test_build_output_paths_single_and_multi(tmp_path):
    single = image_gen._build_output_paths(str(tmp_path / "x.png"), "png", 1, None)
    assert single == [tmp_path / "x.png"]

    multi = image_gen._build_output_paths(str(tmp_path / "x.png"), "png", 3, None)
    assert [p.name for p in multi] == ["x-1.png", "x-2.png", "x-3.png"]

    out_dir = image_gen._build_output_paths("", "webp", 2, str(tmp_path / "d"))
    assert [p.name for p in out_dir] == ["image_1.webp", "image_2.webp"]


def test_job_output_paths_slug_and_explicit(tmp_path):
    auto = image_gen._job_output_paths(
        out_dir=tmp_path, output_format="png", idx=2, prompt="Red Panda", n=1, explicit_out=None
    )
    assert auto[0].name == "002-red-panda.png"

    explicit = image_gen._job_output_paths(
        out_dir=tmp_path, output_format="png", idx=1, prompt="x", n=1, explicit_out="hero"
    )
    assert explicit[0] == tmp_path / "hero.png"


def test_file_to_data_url(tmp_path, png_b64):
    img = tmp_path / "in.png"
    img.write_bytes(base64.b64decode(png_b64))
    url = image_gen._file_to_data_url(img)
    assert url.startswith("data:image/png;base64,")
    assert url.split(",", 1)[1] == png_b64


def test_read_jobs_jsonl(tmp_path):
    p = tmp_path / "jobs.jsonl"
    p.write_text(
        '# comment\n'
        'a plain prompt\n'
        '{"prompt": "an object", "size": "ignored", "model": "acme/m"}\n',
        encoding="utf-8",
    )
    jobs = image_gen._read_jobs_jsonl(str(p))
    assert jobs[0] == {"prompt": "a plain prompt"}
    assert jobs[1]["model"] == "acme/m"


def test_read_jobs_jsonl_empty(tmp_path):
    p = tmp_path / "empty.jsonl"
    p.write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        image_gen._read_jobs_jsonl(str(p))


# ---------------------------------------------------------------------------
# Request / response mapping
# ---------------------------------------------------------------------------


def test_build_payload_shape():
    payload = image_gen._build_payload("acme/m", "hello")
    assert payload["model"] == "acme/m"
    assert payload["modalities"] == ["image", "text"]
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "hello"}


def test_build_payload_embeds_input_images(tmp_path, png_b64):
    img = tmp_path / "in.png"
    img.write_bytes(base64.b64decode(png_b64))
    payload = image_gen._build_payload("acme/m", "edit this", [img])
    parts = payload["messages"][0]["content"]
    assert parts[0]["type"] == "text"
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_extract_images_happy(make_response, png_b64):
    images = image_gen._extract_images(make_response(2))
    assert images == [png_b64, png_b64]


def test_extract_images_text_only_raises(png_b64):
    resp = {"choices": [{"message": {"content": "I can't do that.", "images": []}}]}
    with pytest.raises(image_gen.ApiError) as exc:
        image_gen._extract_images(resp)
    assert "no images" in str(exc.value).lower()
    assert "can't do that" in str(exc.value)


def test_extract_images_no_choices_raises():
    with pytest.raises(image_gen.ApiError):
        image_gen._extract_images({"choices": []})


def test_data_url_to_b64_roundtrip(png_b64):
    assert image_gen._data_url_to_b64(f"data:image/png;base64,{png_b64}") == png_b64
    with pytest.raises(image_gen.ApiError):
        image_gen._data_url_to_b64("ftp://nope")


def test_is_transient_error():
    assert image_gen._is_transient_error(image_gen.ApiError(429, "rate"))
    assert image_gen._is_transient_error(image_gen.ApiError(503, "down"))
    assert image_gen._is_transient_error(image_gen.ApiError(None, "network"))
    assert not image_gen._is_transient_error(image_gen.ApiError(400, "bad request"))
    assert not image_gen._is_transient_error(ValueError("nope"))


# ---------------------------------------------------------------------------
# generate / edit end-to-end (mocked transport)
# ---------------------------------------------------------------------------


def test_generate_writes_file(tmp_path, mock_post, api_key):
    out = tmp_path / "panda.png"
    image_gen.main(["generate", "--prompt", "a red panda", "--out", str(out)])
    assert out.exists() and out.read_bytes()
    assert len(mock_post.calls) == 1
    assert mock_post.calls[0]["modalities"] == ["image", "text"]


def test_generate_n_issues_n_calls(tmp_path, mock_post, api_key):
    out = tmp_path / "v.png"
    image_gen.main(["generate", "--prompt", "x", "--n", "3", "--out", str(out)])
    assert len(mock_post.calls) == 3
    assert {(tmp_path / f"v-{i}.png").exists() for i in (1, 2, 3)} == {True}


def test_generate_default_model_env(tmp_path, mock_post, api_key, monkeypatch):
    monkeypatch.setenv(image_gen.DEFAULT_MODEL_ENV, "env/model")
    image_gen.main(["generate", "--prompt", "x", "--out", str(tmp_path / "a.png")])
    assert mock_post.calls[0]["model"] == "env/model"


def test_generate_no_overwrite_without_force(tmp_path, mock_post, api_key):
    out = tmp_path / "a.png"
    out.write_bytes(b"existing")
    with pytest.raises(SystemExit):
        image_gen.main(["generate", "--prompt", "x", "--out", str(out)])
    assert out.read_bytes() == b"existing"

    image_gen.main(["generate", "--prompt", "x", "--out", str(out), "--force"])
    assert out.read_bytes() != b"existing"


def test_generate_errors_when_no_images(tmp_path, monkeypatch, api_key):
    def _no_images(payload):
        return {"choices": [{"message": {"content": "refused", "images": []}}]}

    monkeypatch.setattr(image_gen, "_post_chat_completion", _no_images)
    with pytest.raises(image_gen.ApiError):
        image_gen.main(["generate", "--prompt", "x", "--out", str(tmp_path / "a.png")])


def test_edit_embeds_input_image(tmp_path, mock_post, api_key, png_b64):
    src = tmp_path / "src.png"
    src.write_bytes(base64.b64decode(png_b64))
    out = tmp_path / "edited.png"
    image_gen.main(["edit", "--image", str(src), "--prompt", "watercolor", "--out", str(out)])
    assert out.exists()
    parts = mock_post.calls[0]["messages"][0]["content"]
    assert any(p.get("type") == "image_url" for p in parts)


# ---------------------------------------------------------------------------
# dry-run
# ---------------------------------------------------------------------------


def test_dry_run_makes_no_call(tmp_path, mock_post, capsys, monkeypatch):
    monkeypatch.delenv(image_gen.API_KEY_ENV, raising=False)  # dry-run needs no key
    image_gen.main(["generate", "--prompt", "x", "--out", str(tmp_path / "a.png"), "--dry-run"])
    assert mock_post.calls == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["modalities"] == ["image", "text"]
    assert payload["command"] == "generate"
    assert not (tmp_path / "a.png").exists()


# ---------------------------------------------------------------------------
# batch
# ---------------------------------------------------------------------------


def test_generate_batch_writes_all(tmp_path, mock_post, api_key):
    jobs = tmp_path / "jobs.jsonl"
    jobs.write_text(
        '{"prompt": "first thing"}\n{"prompt": "second thing", "model": "acme/other"}\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    image_gen.main(
        [
            "generate-batch",
            "--input",
            str(jobs),
            "--out-dir",
            str(out_dir),
            "--concurrency",
            "2",
        ]
    )
    written = sorted(p.name for p in out_dir.glob("*.png"))
    assert written == ["001-first-thing.png", "002-second-thing.png"]
    # Per-job model override applied.
    models = {c["model"] for c in mock_post.calls}
    assert "acme/other" in models


def test_generate_batch_requires_out_dir(tmp_path, mock_post, api_key):
    jobs = tmp_path / "jobs.jsonl"
    jobs.write_text('{"prompt": "x"}\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        image_gen.main(["generate-batch", "--input", str(jobs)])


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def test_n_out_of_range(tmp_path, api_key):
    with pytest.raises(SystemExit):
        image_gen.main(["generate", "--prompt", "x", "--n", "0", "--out", str(tmp_path / "a.png")])


def test_missing_api_key_errors(tmp_path, monkeypatch):
    monkeypatch.delenv(image_gen.API_KEY_ENV, raising=False)
    monkeypatch.delenv(image_gen.ALT_API_KEY_ENV, raising=False)
    monkeypatch.setattr(image_gen, "_env_file_candidates", list)  # ignore any real .env
    with pytest.raises(SystemExit):
        image_gen.main(["generate", "--prompt", "x", "--out", str(tmp_path / "a.png")])


# ---------------------------------------------------------------------------
# API key resolution chain
# ---------------------------------------------------------------------------


@pytest.fixture
def no_key_env(monkeypatch):
    """Clear both key env vars and ignore any real .env on disk."""
    monkeypatch.delenv(image_gen.API_KEY_ENV, raising=False)
    monkeypatch.delenv(image_gen.ALT_API_KEY_ENV, raising=False)
    monkeypatch.setattr(image_gen, "_env_file_candidates", list)


def test_resolve_prefers_prefixed_env(monkeypatch, no_key_env):
    monkeypatch.setenv(image_gen.ALT_API_KEY_ENV, "k-openrouter")
    monkeypatch.setenv(image_gen.API_KEY_ENV, "k-imagegen")
    assert image_gen._resolve_api_key() == "k-imagegen"


def test_resolve_falls_back_to_openrouter_env(monkeypatch, no_key_env):
    monkeypatch.setenv(image_gen.ALT_API_KEY_ENV, "k-openrouter")
    assert image_gen._resolve_api_key() == "k-openrouter"


def test_resolve_from_dotenv(tmp_path, monkeypatch, no_key_env):
    (tmp_path / ".env").write_text('OPENROUTER_API_KEY="k-fromfile"\n', encoding="utf-8")
    monkeypatch.setattr(image_gen, "_env_file_candidates", lambda: [tmp_path / ".env"])
    assert image_gen._resolve_api_key() == "k-fromfile"


def test_real_env_beats_dotenv(tmp_path, monkeypatch, no_key_env):
    (tmp_path / ".env").write_text("IMAGEGEN_OPENROUTER_API_KEY=k-file\n", encoding="utf-8")
    monkeypatch.setattr(image_gen, "_env_file_candidates", lambda: [tmp_path / ".env"])
    monkeypatch.setenv(image_gen.API_KEY_ENV, "k-env")
    assert image_gen._resolve_api_key() == "k-env"


def test_parse_env_file_handles_export_quotes_comments(tmp_path):
    p = tmp_path / ".env"
    p.write_text(
        "# a comment\n"
        'export IMAGEGEN_OPENROUTER_API_KEY = "abc123"\n'
        "OPENROUTER_API_KEY='xyz'\n"
        "OTHER=plain\n"
        "novalue\n",
        encoding="utf-8",
    )
    vals = image_gen._parse_env_file(p)
    assert vals[image_gen.API_KEY_ENV] == "abc123"
    assert vals[image_gen.ALT_API_KEY_ENV] == "xyz"
    assert vals["OTHER"] == "plain"
    assert "novalue" not in vals


def test_api_key_flag_lets_generate_run(tmp_path, mock_post, monkeypatch, no_key_env):
    out = tmp_path / "a.png"
    image_gen.main(["generate", "--prompt", "x", "--out", str(out), "--api-key", "k-flag"])
    assert out.exists()
    assert os.environ.get(image_gen.API_KEY_ENV) == "k-flag"


# ---------------------------------------------------------------------------
# downscaling (needs Pillow)
# ---------------------------------------------------------------------------


def test_downscale_writes_web_copy(tmp_path, mock_post, api_key):
    pytest.importorskip("PIL")
    out = tmp_path / "a.png"
    image_gen.main(
        ["generate", "--prompt", "x", "--out", str(out), "--downscale-max-dim", "1"]
    )
    assert out.exists()
    assert (tmp_path / "a-web.png").exists()
