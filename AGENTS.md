# AGENTS.md

This file provides guidance to AI Agents when working with code in this repository.

## What this repo is

This is a **packaged skill**, not an application. It bundles a self-contained CLI (`scripts/image_gen.py`) that generates and edits raster images through [OpenRouter](https://openrouter.ai)'s chat-completions endpoint (`modalities: ["image", "text"]`). `SKILL.md` is the agent-facing operating manual; the Python is the single execution path. It is a fork of OpenAI Codex's `imagegen` skill, re-targeted from the OpenAI platform to OpenRouter.

Two audiences consume this repo:
- **An agent using the skill at runtime** — driven by `SKILL.md` (decision tree, use-case taxonomy, prompt schema, transparent-background workflow).
- **A developer maintaining the CLI** — this file.

## Commands

```bash
# Run the offline test suite (network is mocked; no API key needed)
pip install -r requirements-dev.txt
pytest                          # or: pytest -q  (same as the CI workflow)

# Run a single test
pytest tests/test_image_gen.py::test_name -q

# Exercise the CLI without hitting the API (no key required)
python scripts/image_gen.py generate --prompt "test" --out out.png --dry-run
```

CI (`.github/workflows/test.yml`) runs `pytest -q` on Python 3.9 and 3.12. Automatic runs on push/PR are disabled; it runs only when triggered manually (`workflow_dispatch`), so run `pytest` locally before pushing. **Keep the CLI stdlib-only and 3.9-compatible** for the `generate`/`edit`/`generate-batch` paths — Pillow is imported lazily and only for `--downscale-max-dim` and `scripts/remove_chroma_key.py`.

## Architecture

`scripts/image_gen.py` is one module with a deliberate single network seam:

- **`_post_chat_completion(payload)` is the only function that touches the network.** Everything else is import-safe and side-effect free. Tests monkeypatch this one function (see `tests/conftest.py::mock_post`); preserve that seam when refactoring.
- **Data flow:** `_build_payload` → `_post_with_retries` (exponential backoff on 429/5xx/network errors via `_is_transient_error`) → `_extract_images` pulls base64 data URLs from `choices[0].message.images[*].image_url.url` → `_decode_write_and_downscale` writes files. `--n` variants are *separate* API calls (`_generate_images` loops), not one multi-image request.
- **Three subcommands** share `_add_shared_args`: `generate`, `edit` (adds `--image`, repeatable), `generate-batch` (JSONL input, `ThreadPoolExecutor` with `--concurrency`, `--fail-fast`).
- **Prompt augmentation** (`_augment_prompt_fields`) assembles the labeled spec from `SKILL.md` (Use case / Subject / Style / …) out of the `--use-case`, `--scene`, etc. flags. On by default; `--no-augment` disables. The field labels here must stay in sync with the schema documented in `SKILL.md`.
- **API key resolution** (`_resolve_api_key`, precedence order): `--api-key` flag (seeds `IMAGEGEN_OPENROUTER_API_KEY` in `os.environ`) → `IMAGEGEN_OPENROUTER_API_KEY` env → `OPENROUTER_API_KEY` env → `.env` file (cwd first, then skill root). Default model is `google/gemini-nano-banana-3`, overridable via `IMAGEGEN_DEFAULT_MODEL` or `--model`.

## Conventions specific to this repo

- **`SKILL.md` instructs agents never to modify `scripts/image_gen.py`.** As a maintainer you may, but any change to CLI flags, the prompt-augmentation schema, save-path policy, or the transparent-background workflow must be mirrored in `SKILL.md` and `references/cli.md` — those docs are the contract the runtime agent follows.
- **Save-path policy** (enforced by convention, documented in `SKILL.md`): scratch → `tmp/imagegen/`, final artifacts → `output/imagegen/`. Both are gitignored. The CLI refuses to overwrite without `--force`.
- **Transparent backgrounds** are a two-step workflow, not a model flag: generate on a flat chroma-key background, then run `scripts/remove_chroma_key.py` to key it out to alpha.

## Reference docs

`references/cli.md` (full flag reference), `references/image-api.md` (OpenRouter request/response shape), `references/prompting.md`, `references/sample-prompts.md`.
