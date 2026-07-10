#!/usr/bin/env python3
"""CLI for image generation and editing via OpenRouter.

Talks to OpenRouter's chat-completions endpoint with ``modalities: ["image", "text"]``
using only the Python standard library. Generated images are returned in the assistant
message's ``images`` array as base64 data URLs.

Configuration (environment variables):
- ``IMAGEGEN_OPENROUTER_API_KEY``  required for live calls (https://openrouter.ai/keys)
- ``IMAGEGEN_DEFAULT_MODEL``       optional; default ``google/gemini-3.1-flash-lite-image``

Subcommands: ``generate``, ``edit``, ``generate-batch``.
Every network call goes through :func:`_post_chat_completion`, the single seam that tests
monkeypatch; the rest of the module is import-safe and side-effect free.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
API_KEY_ENV = "IMAGEGEN_OPENROUTER_API_KEY"
ALT_API_KEY_ENV = "OPENROUTER_API_KEY"
DEFAULT_MODEL_ENV = "IMAGEGEN_DEFAULT_MODEL"
FALLBACK_MODEL = "google/gemini-3.1-flash-lite-image"

DEFAULT_OUTPUT_FORMAT = "png"
DEFAULT_CONCURRENCY = 5
DEFAULT_DOWNSCALE_SUFFIX = "-web"
DEFAULT_OUTPUT_PATH = "output/imagegen/output.png"
DEFAULT_MAX_ATTEMPTS = 3
REQUEST_TIMEOUT = 300  # seconds

MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_BATCH_JOBS = 500


class ApiError(Exception):
    """An error talking to OpenRouter. ``status_code`` is the HTTP status when known."""

    def __init__(self, status_code: Optional[int], message: str):
        super().__init__(message)
        self.status_code = status_code


def _die(message: str, code: int = 1) -> None:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(code)


def _warn(message: str) -> None:
    print(f"Warning: {message}", file=sys.stderr)


def _dependency_hint(package: str) -> str:
    return (
        f"Install it into the active environment, for example `pip install {package}` "
        f"(or `uv pip install {package}` in uv-managed environments)."
    )


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _resolve_model(explicit: Optional[str]) -> str:
    """Model precedence: explicit --model, then $IMAGEGEN_DEFAULT_MODEL, then fallback."""
    return explicit or os.getenv(DEFAULT_MODEL_ENV) or FALLBACK_MODEL


def _parse_env_file(path: Path) -> Dict[str, str]:
    """Parse a minimal ``.env`` file (KEY=value, optional quotes and ``export``)."""
    values: Dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _env_file_candidates() -> List[Path]:
    """`.env` locations to check: the working directory, then the skill root."""
    candidates = [Path.cwd() / ".env"]
    skill_env = Path(__file__).resolve().parent.parent / ".env"
    if skill_env not in candidates:
        candidates.append(skill_env)
    return candidates


def _dotenv_values() -> Dict[str, str]:
    merged: Dict[str, str] = {}
    for path in reversed(_env_file_candidates()):  # working-directory .env wins
        merged.update(_parse_env_file(path))
    return merged


def _resolve_api_key() -> Optional[str]:
    """Resolve the OpenRouter key.

    Precedence: real environment (``IMAGEGEN_OPENROUTER_API_KEY`` then
    ``OPENROUTER_API_KEY``), then a ``.env`` file (same name order). A ``--api-key`` flag is
    applied earlier by seeding ``IMAGEGEN_OPENROUTER_API_KEY`` in the process environment.
    """
    for name in (API_KEY_ENV, ALT_API_KEY_ENV):
        value = os.getenv(name)
        if value:
            return value
    dotenv = _dotenv_values()
    for name in (API_KEY_ENV, ALT_API_KEY_ENV):
        value = dotenv.get(name)
        if value:
            return value
    return None


def _ensure_api_key(dry_run: bool) -> None:
    if _resolve_api_key():
        return
    if dry_run:
        _warn("No OpenRouter API key found; dry-run only.")
        return
    _die(
        f"No OpenRouter API key found. Set {API_KEY_ENV} (or {ALT_API_KEY_ENV}), add it to a "
        f".env file, or pass --api-key. Create a key at https://openrouter.ai/keys."
    )


# ---------------------------------------------------------------------------
# Transport (the single network seam)
# ---------------------------------------------------------------------------


def _post_chat_completion(payload: Dict[str, Any]) -> Dict[str, Any]:
    """POST a chat-completions request to OpenRouter and return the parsed JSON.

    This is the only function that touches the network; tests monkeypatch it.
    """
    key = _resolve_api_key()
    if not key:
        raise ApiError(None, "No OpenRouter API key found.")

    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        OPENROUTER_URL,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Title": "imagegen-openrouter",
            "HTTP-Referer": "https://github.com/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise ApiError(exc.code, f"HTTP {exc.code} from OpenRouter: {detail[:500]}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(None, f"Network error contacting OpenRouter: {exc.reason}") from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise ApiError(None, f"Invalid JSON from OpenRouter: {exc}") from exc


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, ApiError):
        if exc.status_code is None:
            return True  # network-level failure or timeout: worth a retry
        return exc.status_code == 429 or 500 <= exc.status_code < 600
    return False


def _post_with_retries(payload: Dict[str, Any], *, attempts: int, job_label: str) -> Dict[str, Any]:
    last_exc: Optional[Exception] = None
    for attempt in range(1, attempts + 1):
        try:
            return _post_chat_completion(payload)
        except Exception as exc:
            last_exc = exc
            if not _is_transient_error(exc) or attempt == attempts:
                raise
            sleep_s = min(60.0, 2.0 ** attempt)
            print(
                f"{job_label} attempt {attempt}/{attempts} failed ({exc}); "
                f"retrying in {sleep_s:.1f}s",
                file=sys.stderr,
            )
            time.sleep(sleep_s)
    raise last_exc or RuntimeError("unknown error")


# ---------------------------------------------------------------------------
# Request / response mapping
# ---------------------------------------------------------------------------


def _file_to_data_url(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _build_messages(prompt: str, image_paths: Optional[List[Path]] = None) -> List[Dict[str, Any]]:
    content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for path in image_paths or []:
        content.append({"type": "image_url", "image_url": {"url": _file_to_data_url(path)}})
    return [{"role": "user", "content": content}]


def _build_payload(
    model: str, prompt: str, image_paths: Optional[List[Path]] = None
) -> Dict[str, Any]:
    return {
        "model": model,
        "modalities": ["image", "text"],
        "messages": _build_messages(prompt, image_paths),
    }


def _data_url_to_b64(url: str) -> str:
    if url.startswith("data:"):
        comma = url.find(",")
        if comma == -1:
            raise ApiError(None, "Malformed data URL in response.")
        return url[comma + 1 :]
    if url.startswith("http://") or url.startswith("https://"):
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT) as resp:
            return base64.b64encode(resp.read()).decode("ascii")
    raise ApiError(None, f"Unsupported image URL in response: {url[:80]}")


def _message_text(message: Dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict)]
        return " ".join(parts).strip()
    return ""


def _extract_images(response: Dict[str, Any]) -> List[str]:
    """Return raw base64 image strings from an OpenRouter chat-completions response.

    Generated images appear at ``choices[0].message.images[*].image_url.url`` as data URLs.
    Raises :class:`ApiError` (surfacing any assistant text) when no images are present.
    """
    choices = response.get("choices") or []
    if not choices:
        raise ApiError(None, "OpenRouter response contained no choices.")
    message = choices[0].get("message") or {}
    images = message.get("images") or []

    b64_images: List[str] = []
    for item in images:
        url = ((item or {}).get("image_url") or {}).get("url")
        if url:
            b64_images.append(_data_url_to_b64(url))

    if not b64_images:
        text = _message_text(message)
        detail = f" Model returned text instead: {text!r}" if text else ""
        raise ApiError(None, "OpenRouter response contained no images." + detail)
    return b64_images


def _generate_images(
    model: str,
    prompt: str,
    image_paths: Optional[List[Path]],
    *,
    n: int,
    attempts: int,
    job_label: str,
) -> List[str]:
    """Issue ``n`` chat calls (one variant each) and return one image per call."""
    results: List[str] = []
    for i in range(n):
        label = job_label if n == 1 else f"{job_label} [{i + 1}/{n}]"
        payload = _build_payload(model, prompt, image_paths)
        response = _post_with_retries(payload, attempts=attempts, job_label=label)
        results.append(_extract_images(response)[0])
    return results


# ---------------------------------------------------------------------------
# Input handling
# ---------------------------------------------------------------------------


def _read_prompt(prompt: Optional[str], prompt_file: Optional[str]) -> str:
    if prompt and prompt_file:
        _die("Use --prompt or --prompt-file, not both.")
    if prompt_file:
        path = Path(prompt_file)
        if not path.exists():
            _die(f"Prompt file not found: {path}")
        return path.read_text(encoding="utf-8").strip()
    if prompt:
        return prompt.strip()
    _die("Missing prompt. Use --prompt or --prompt-file.")
    return ""  # unreachable


def _check_image_paths(paths: Iterable[str]) -> List[Path]:
    resolved: List[Path] = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            _die(f"Image file not found: {path}")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            _warn(f"Image exceeds 50MB limit: {path}")
        resolved.append(path)
    return resolved


def _normalize_output_format(fmt: Optional[str]) -> str:
    if not fmt:
        return DEFAULT_OUTPUT_FORMAT
    fmt = fmt.lower()
    if fmt not in {"png", "jpeg", "jpg", "webp"}:
        _die("output-format must be png, jpeg, jpg, or webp.")
    return "jpeg" if fmt == "jpg" else fmt


# ---------------------------------------------------------------------------
# Prompt augmentation
# ---------------------------------------------------------------------------


def _augment_prompt(args: argparse.Namespace, prompt: str) -> str:
    return _augment_prompt_fields(args.augment, prompt, _fields_from_args(args))


def _augment_prompt_fields(augment: bool, prompt: str, fields: Dict[str, Optional[str]]) -> str:
    if not augment:
        return prompt

    sections: List[str] = []
    if fields.get("use_case"):
        sections.append(f"Use case: {fields['use_case']}")
    sections.append(f"Primary request: {prompt}")
    if fields.get("scene"):
        sections.append(f"Scene/background: {fields['scene']}")
    if fields.get("subject"):
        sections.append(f"Subject: {fields['subject']}")
    if fields.get("style"):
        sections.append(f"Style/medium: {fields['style']}")
    if fields.get("composition"):
        sections.append(f"Composition/framing: {fields['composition']}")
    if fields.get("lighting"):
        sections.append(f"Lighting/mood: {fields['lighting']}")
    if fields.get("palette"):
        sections.append(f"Color palette: {fields['palette']}")
    if fields.get("materials"):
        sections.append(f"Materials/textures: {fields['materials']}")
    if fields.get("aspect_ratio"):
        sections.append(f"Aspect ratio: {fields['aspect_ratio']}")
    if fields.get("text"):
        sections.append(f"Text (verbatim): \"{fields['text']}\"")
    if fields.get("constraints"):
        sections.append(f"Constraints: {fields['constraints']}")
    if fields.get("negative"):
        sections.append(f"Avoid: {fields['negative']}")

    return "\n".join(sections)


def _fields_from_args(args: argparse.Namespace) -> Dict[str, Optional[str]]:
    return {
        "use_case": getattr(args, "use_case", None),
        "scene": getattr(args, "scene", None),
        "subject": getattr(args, "subject", None),
        "style": getattr(args, "style", None),
        "composition": getattr(args, "composition", None),
        "lighting": getattr(args, "lighting", None),
        "palette": getattr(args, "palette", None),
        "materials": getattr(args, "materials", None),
        "aspect_ratio": getattr(args, "aspect_ratio", None),
        "text": getattr(args, "text", None),
        "constraints": getattr(args, "constraints", None),
        "negative": getattr(args, "negative", None),
    }


# ---------------------------------------------------------------------------
# Output paths and writing
# ---------------------------------------------------------------------------


def _print_request(payload: dict) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def _build_output_paths(
    out: str, output_format: str, count: int, out_dir: Optional[str]
) -> List[Path]:
    ext = "." + output_format

    if out_dir:
        out_base = Path(out_dir)
        out_base.mkdir(parents=True, exist_ok=True)
        return [out_base / f"image_{i}{ext}" for i in range(1, count + 1)]

    out_path = Path(out)
    if out_path.exists() and out_path.is_dir():
        out_path.mkdir(parents=True, exist_ok=True)
        return [out_path / f"image_{i}{ext}" for i in range(1, count + 1)]

    if out_path.suffix == "":
        out_path = out_path.with_suffix(ext)
    elif output_format and out_path.suffix.lstrip(".").lower() != output_format:
        _warn(f"Output extension {out_path.suffix} does not match output-format {output_format}.")

    if count == 1:
        return [out_path]
    return [
        out_path.with_name(f"{out_path.stem}-{i}{out_path.suffix}") for i in range(1, count + 1)
    ]


def _derive_downscale_path(path: Path, suffix: str) -> Path:
    if suffix and not suffix.startswith("-") and not suffix.startswith("_"):
        suffix = "-" + suffix
    return path.with_name(f"{path.stem}{suffix}{path.suffix}")


def _downscale_image_bytes(image_bytes: bytes, *, max_dim: int, output_format: str) -> bytes:
    try:
        from PIL import Image
    except Exception:
        _die(f"Downscaling requires Pillow. {_dependency_hint('pillow')}")

    if max_dim < 1:
        _die("--downscale-max-dim must be >= 1")

    with Image.open(BytesIO(image_bytes)) as img:
        img.load()
        w, h = img.size
        scale = min(1.0, float(max_dim) / float(max(w, h)))
        target = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))

        resized = img if target == (w, h) else img.resize(target, Image.Resampling.LANCZOS)

        fmt = output_format.lower()
        if fmt == "jpg":
            fmt = "jpeg"

        if fmt == "jpeg":
            if resized.mode in ("RGBA", "LA") or ("transparency" in getattr(resized, "info", {})):
                bg = Image.new("RGB", resized.size, (255, 255, 255))
                bg.paste(resized.convert("RGBA"), mask=resized.convert("RGBA").split()[-1])
                resized = bg
            else:
                resized = resized.convert("RGB")

        out = BytesIO()
        resized.save(out, format=fmt.upper())
        return out.getvalue()


def _decode_write_and_downscale(
    images: List[str],
    outputs: List[Path],
    *,
    force: bool,
    downscale_max_dim: Optional[int],
    downscale_suffix: str,
    output_format: str,
) -> None:
    for idx, image_b64 in enumerate(images):
        if idx >= len(outputs):
            break
        out_path = outputs[idx]
        if out_path.exists() and not force:
            _die(f"Output already exists: {out_path} (use --force to overwrite)")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        raw = base64.b64decode(image_b64)
        out_path.write_bytes(raw)
        print(f"Wrote {out_path}")

        if downscale_max_dim is None:
            continue

        derived = _derive_downscale_path(out_path, downscale_suffix)
        if derived.exists() and not force:
            _die(f"Output already exists: {derived} (use --force to overwrite)")
        derived.parent.mkdir(parents=True, exist_ok=True)
        resized = _downscale_image_bytes(raw, max_dim=downscale_max_dim, output_format=output_format)
        derived.write_bytes(resized)
        print(f"Wrote {derived}")


# ---------------------------------------------------------------------------
# Batch (JSONL) helpers
# ---------------------------------------------------------------------------


def _slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value[:60] if value else "job"


def _normalize_job(job: Any, idx: int) -> Dict[str, Any]:
    if isinstance(job, str):
        prompt = job.strip()
        if not prompt:
            _die(f"Empty prompt at job {idx}")
        return {"prompt": prompt}
    if isinstance(job, dict):
        if "prompt" not in job or not str(job["prompt"]).strip():
            _die(f"Missing prompt for job {idx}")
        return job
    _die(f"Invalid job at index {idx}: expected string or object.")
    return {}  # unreachable


def _read_jobs_jsonl(path: str) -> List[Dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        _die(f"Input file not found: {p}")
    jobs: List[Dict[str, Any]] = []
    for line_no, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            item: Any = json.loads(line) if line.startswith("{") else line
            jobs.append(_normalize_job(item, idx=line_no))
        except json.JSONDecodeError as exc:
            _die(f"Invalid JSON on line {line_no}: {exc}")
    if not jobs:
        _die("No jobs found in input file.")
    if len(jobs) > MAX_BATCH_JOBS:
        _die(f"Too many jobs ({len(jobs)}). Max is {MAX_BATCH_JOBS}.")
    return jobs


def _merge_non_null(dst: Dict[str, Any], src: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(dst)
    for k, v in src.items():
        if v is not None:
            merged[k] = v
    return merged


def _job_output_paths(
    *,
    out_dir: Path,
    output_format: str,
    idx: int,
    prompt: str,
    n: int,
    explicit_out: Optional[str],
) -> List[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = "." + output_format

    if explicit_out:
        base = Path(explicit_out)
        if base.suffix == "":
            base = base.with_suffix(ext)
        elif base.suffix.lstrip(".").lower() != output_format:
            _warn(
                f"Job {idx}: output extension {base.suffix} does not match "
                f"output-format {output_format}."
            )
        base = out_dir / base.name
    else:
        slug = _slugify(prompt[:80])
        base = out_dir / f"{idx:03d}-{slug}{ext}"

    if n == 1:
        return [base]
    return [base.with_name(f"{base.stem}-{i}{base.suffix}") for i in range(1, n + 1)]


# ---------------------------------------------------------------------------
# Dry-run rendering
# ---------------------------------------------------------------------------


def _dry_run_payload(
    command: str,
    model: str,
    prompt: str,
    output_paths: List[Path],
    args: argparse.Namespace,
    image_paths: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for path in image_paths or []:
        content.append({"type": "image_url", "image_url": {"url": f"<data-url:{path}>"}})

    payload: Dict[str, Any] = {
        "endpoint": OPENROUTER_URL,
        "command": command,
        "model": model,
        "modalities": ["image", "text"],
        "n": args.n,
        "messages": [{"role": "user", "content": content}],
        "outputs": [str(p) for p in output_paths],
    }
    if args.downscale_max_dim is not None:
        payload["outputs_downscaled"] = [
            str(_derive_downscale_path(p, args.downscale_suffix)) for p in output_paths
        ]
    return payload


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------


def _generate(args: argparse.Namespace) -> None:
    prompt = _augment_prompt(args, _read_prompt(args.prompt, args.prompt_file))
    model = _resolve_model(args.model)
    output_format = _normalize_output_format(args.output_format)
    output_paths = _build_output_paths(args.out, output_format, args.n, args.out_dir)

    if args.dry_run:
        _print_request(_dry_run_payload("generate", model, prompt, output_paths, args))
        return

    print("Calling OpenRouter (generation). This can take a while.", file=sys.stderr)
    started = time.time()
    images = _generate_images(
        model, prompt, None, n=args.n, attempts=args.max_attempts, job_label="generate"
    )
    print(f"Generation completed in {time.time() - started:.1f}s.", file=sys.stderr)
    _decode_write_and_downscale(
        images,
        output_paths,
        force=args.force,
        downscale_max_dim=args.downscale_max_dim,
        downscale_suffix=args.downscale_suffix,
        output_format=output_format,
    )


def _edit(args: argparse.Namespace) -> None:
    prompt = _augment_prompt(args, _read_prompt(args.prompt, args.prompt_file))
    model = _resolve_model(args.model)
    image_paths = _check_image_paths(args.image)
    output_format = _normalize_output_format(args.output_format)
    output_paths = _build_output_paths(args.out, output_format, args.n, args.out_dir)

    if args.dry_run:
        _print_request(
            _dry_run_payload("edit", model, prompt, output_paths, args, image_paths=image_paths)
        )
        return

    print(f"Calling OpenRouter (edit) with {len(image_paths)} input image(s).", file=sys.stderr)
    started = time.time()
    images = _generate_images(
        model, prompt, image_paths, n=args.n, attempts=args.max_attempts, job_label="edit"
    )
    print(f"Edit completed in {time.time() - started:.1f}s.", file=sys.stderr)
    _decode_write_and_downscale(
        images,
        output_paths,
        force=args.force,
        downscale_max_dim=args.downscale_max_dim,
        downscale_suffix=args.downscale_suffix,
        output_format=output_format,
    )


def _prepare_batch_jobs(args: argparse.Namespace) -> List[Dict[str, Any]]:
    jobs = _read_jobs_jsonl(args.input)
    out_dir = Path(args.out_dir)
    base_fields = _fields_from_args(args)
    default_model = _resolve_model(args.model)

    prepared: List[Dict[str, Any]] = []
    for i, job in enumerate(jobs, start=1):
        prompt = str(job["prompt"]).strip()
        fields = _merge_non_null(base_fields, job.get("fields", {}))
        fields = _merge_non_null(fields, {k: job.get(k) for k in base_fields})
        augmented = _augment_prompt_fields(args.augment, prompt, fields)

        model = job.get("model") or default_model
        n = int(job.get("n") or args.n)
        output_format = _normalize_output_format(job.get("output_format") or args.output_format)
        outputs = _job_output_paths(
            out_dir=out_dir,
            output_format=output_format,
            idx=i,
            prompt=prompt,
            n=n,
            explicit_out=job.get("out"),
        )
        prepared.append(
            {
                "idx": i,
                "prompt": augmented,
                "model": model,
                "n": n,
                "output_format": output_format,
                "outputs": outputs,
            }
        )
    return prepared


def _generate_batch(args: argparse.Namespace) -> None:
    prepared = _prepare_batch_jobs(args)

    if args.dry_run:
        for job in prepared:
            _print_request(
                {
                    "endpoint": OPENROUTER_URL,
                    "job": job["idx"],
                    "model": job["model"],
                    "modalities": ["image", "text"],
                    "n": job["n"],
                    "prompt": job["prompt"],
                    "outputs": [str(p) for p in job["outputs"]],
                }
            )
        return

    any_failed = False
    total = len(prepared)

    def run_job(job: Dict[str, Any]):
        nonlocal any_failed
        label = f"[job {job['idx']}/{total}]"
        try:
            print(f"{label} starting", file=sys.stderr)
            started = time.time()
            images = _generate_images(
                job["model"],
                job["prompt"],
                None,
                n=job["n"],
                attempts=args.max_attempts,
                job_label=label,
            )
            _decode_write_and_downscale(
                images,
                job["outputs"],
                force=args.force,
                downscale_max_dim=args.downscale_max_dim,
                downscale_suffix=args.downscale_suffix,
                output_format=job["output_format"],
            )
            print(f"{label} completed in {time.time() - started:.1f}s", file=sys.stderr)
            return job["idx"], None
        except Exception as exc:
            any_failed = True
            print(f"{label} failed: {exc}", file=sys.stderr)
            if args.fail_fast:
                raise
            return job["idx"], str(exc)

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(run_job, job) for job in prepared]
        for fut in as_completed(futures):
            fut.result()  # re-raise to honor --fail-fast

    if any_failed:
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def _add_shared_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=None, help="OpenRouter model slug (overrides $%s)" % DEFAULT_MODEL_ENV)
    parser.add_argument(
        "--api-key",
        help="OpenRouter API key (overrides env / .env; avoid on shared shells — it can leak "
        "into process listings and shell history)",
    )
    parser.add_argument("--prompt")
    parser.add_argument("--prompt-file")
    parser.add_argument("--n", type=int, default=1, help="Number of variants (1-10)")
    parser.add_argument("--output-format", help="Saved file format: png (default), jpeg, webp")
    parser.add_argument("--out", default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--out-dir")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    parser.add_argument("--augment", dest="augment", action="store_true")
    parser.add_argument("--no-augment", dest="augment", action="store_false")
    parser.set_defaults(augment=True)

    # Prompt augmentation hints
    parser.add_argument("--use-case")
    parser.add_argument("--scene")
    parser.add_argument("--subject")
    parser.add_argument("--style")
    parser.add_argument("--composition")
    parser.add_argument("--lighting")
    parser.add_argument("--palette")
    parser.add_argument("--materials")
    parser.add_argument("--aspect-ratio", help="Aspect-ratio hint appended to the prompt, e.g. 16:9")
    parser.add_argument("--text")
    parser.add_argument("--constraints")
    parser.add_argument("--negative")

    # Optional: also write a downscaled copy for fast web loading.
    parser.add_argument("--downscale-max-dim", type=int)
    parser.add_argument("--downscale-suffix", default=DEFAULT_DOWNSCALE_SUFFIX)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate or edit images via OpenRouter (chat-completions image models)."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    gen_parser = subparsers.add_parser("generate", help="Create a new image")
    _add_shared_args(gen_parser)
    gen_parser.set_defaults(func=_generate)

    batch_parser = subparsers.add_parser(
        "generate-batch", help="Generate multiple prompts concurrently (JSONL input)"
    )
    _add_shared_args(batch_parser)
    batch_parser.add_argument("--input", required=True, help="Path to JSONL file (one job per line)")
    batch_parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    batch_parser.add_argument("--fail-fast", action="store_true")
    batch_parser.set_defaults(func=_generate_batch)

    edit_parser = subparsers.add_parser("edit", help="Edit one or more existing images")
    _add_shared_args(edit_parser)
    edit_parser.add_argument("--image", action="append", required=True, help="Input image (repeatable)")
    edit_parser.set_defaults(func=_edit)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.n < 1 or args.n > 10:
        _die("--n must be between 1 and 10")
    if args.max_attempts < 1 or args.max_attempts > 10:
        _die("--max-attempts must be between 1 and 10")
    if getattr(args, "concurrency", 1) < 1 or getattr(args, "concurrency", 1) > 25:
        _die("--concurrency must be between 1 and 25")
    if args.command == "generate-batch" and not args.out_dir:
        _die("generate-batch requires --out-dir")
    if getattr(args, "downscale_max_dim", None) is not None and args.downscale_max_dim < 1:
        _die("--downscale-max-dim must be >= 1")

    # An explicit --api-key takes top precedence: seed it so all resolution paths see it.
    if getattr(args, "api_key", None):
        os.environ[API_KEY_ENV] = args.api_key

    _ensure_api_key(args.dry_run)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
