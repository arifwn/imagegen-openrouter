ImageGen Skill (OpenRouter)
===========================

An image generation skill that generates and edits images from text prompts using image models
on [OpenRouter](https://openrouter.ai). It can also produce transparent-background assets such
as icons and sprites via a local chroma-key workflow.

This is a fork of OpenAI Codex's `imagegen` skill, re-worked to run on OpenRouter (a single,
open ecosystem of many image models) instead of the OpenAI platform. Support for additional
platforms, including local models, is planned.

## Setup

You need an OpenRouter API key. Sign up at https://openrouter.ai and create a key at
https://openrouter.ai/keys.

Provide the key any of these ways (the CLI checks them in this order, first match wins):

```bash
# 1. Environment variable (canonical, namespaced)
export IMAGEGEN_OPENROUTER_API_KEY="sk-or-..."

# 2. Or OpenRouter's conventional name — handy if you already use it elsewhere
export OPENROUTER_API_KEY="sk-or-..."

# 3. Or a .env file in the project (or skill) directory — no shell setup needed
echo 'OPENROUTER_API_KEY=sk-or-...' > .env

# 4. Or a one-off flag (avoid on shared machines: it can leak into shell history)
python scripts/image_gen.py generate --api-key "sk-or-..." --prompt "..." --out out.png
```

A `--api-key` flag, if given, overrides all of the above.

Optionally set a default model (otherwise `google/gemini-nano-banana-3` is used):

```bash
export IMAGEGEN_DEFAULT_MODEL="google/gemini-nano-banana-3"
```

Browse available image models at https://openrouter.ai/models?output_modalities=image.

No Python packages are required for `generate`/`edit`/`generate-batch` (standard library only).
[Pillow](https://python-pillow.org/) is optional and only needed for `--downscale-max-dim` and
the transparent-background helper (`scripts/remove_chroma_key.py`): `pip install pillow`.

## Usage

```bash
# Generate
python scripts/image_gen.py generate \
  --prompt "A cozy alpine cabin at dawn" \
  --out output/imagegen/alpine-cabin.png

# Edit an existing image
python scripts/image_gen.py edit \
  --image input.png \
  --prompt "Replace only the background with a warm sunset" \
  --out output/imagegen/sunset-edit.png

# Preview the request without calling the API (no key needed)
python scripts/image_gen.py generate --prompt "test" --out out.png --dry-run
```

See `references/cli.md` for the full command reference and `SKILL.md` for how an agent should
use the skill.

## Options

Common options (shared by `generate`, `edit`, and `generate-batch`):

- `--prompt` / `--prompt-file`: the text prompt (one is required).
- `--model`: OpenRouter model slug; overrides `IMAGEGEN_DEFAULT_MODEL`.
- `--api-key`: OpenRouter key; overrides the env vars and `.env` file.
- `--n`: number of variants of one prompt (1–10; one API call per variant).
- `--out` / `--out-dir`: output file or directory.
- `--output-format`: saved file format — `png` (default), `jpeg`, or `webp`.
- `--aspect-ratio`: aspect-ratio hint appended to the prompt, e.g. `16:9`.
- `--force`: overwrite existing files.
- `--dry-run`: print the request payload and output paths without calling the API.
- `--downscale-max-dim`: also write a smaller `-web` copy (requires Pillow).
- Prompt hints: `--use-case`, `--scene`, `--subject`, `--style`, `--composition`, `--lighting`,
  `--palette`, `--materials`, `--text`, `--constraints`, `--negative` (`--no-augment` disables).

Subcommand-specific:

- `edit`: `--image` (repeatable) — input image(s) to edit.
- `generate-batch`: `--input <jsonl>` (required), `--out-dir` (required), `--concurrency`,
  `--fail-fast`.

## Publishing

To package the skill for distribution to a skills repository, use `scripts/publish.sh`. It
builds the archive with `git archive`, so only **committed** files are included — untracked and
gitignored files (`.env`, `.envrc`, `tmp/`, `output/`, `.venv/`, `__pycache__/`) can never end
up in the package. On top of that, it scans the file list and packaged text and **refuses to
publish** if anything sensitive slips through (a force-added `.env`, `*.pem`/`*.key`, or a real
`sk-or-v1-...` key).

```bash
# Preview exactly what would be packaged, without writing anything
scripts/publish.sh --list

# Build the package -> dist/imagegen-openrouter.zip
scripts/publish.sh

# Package a specific tag/branch/commit, or use tar.gz
scripts/publish.sh --ref v1.0.0
scripts/publish.sh --format tar.gz

# Build a .skill file for uploading to claude.ai -> dist/imagegen-openrouter.skill
scripts/publish.sh --format skill
```

claude.ai's skill upload accepts `.skill` files rather than `.zip`. A `.skill` file is the same
zip archive with a different extension.

Every package includes an `imagegen-openrouter/.env` template with the key left blank
(`IMAGEGEN_OPENROUTER_API_KEY=`), so users know where to put their key. The script generates it
from fixed text at build time; your local `.env` is never read or packaged.

The archive nests everything under an `imagegen-openrouter/` directory (as most skills
registries expect) and is written to `dist/` (gitignored). Because the package is built from a
committed ref, commit your changes before publishing — uncommitted edits are not included.

## Running tests

The test suite runs fully offline (the network layer is mocked — no API key needed):

```bash
pip install -r requirements-dev.txt
pytest
```

Credits and license
====================

Forked from OpenAI Codex's `imagegen` skill:
https://github.com/openai/codex/tree/main/codex-rs/skills/src/assets/samples/imagegen

Licensed under the Apache License 2.0 — see `LICENSE.txt` and `NOTICE`.
