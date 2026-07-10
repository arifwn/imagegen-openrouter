# CLI reference (`scripts/image_gen.py`)

The bundled CLI is the single path for image work. It calls OpenRouter's chat-completions
endpoint with `modalities: ["image", "text"]` using only the Python standard library.

## What this CLI does
- `generate`: create a new image from a prompt.
- `edit`: edit one or more existing images (input images are sent with the prompt).
- `generate-batch`: run many generation jobs concurrently from a JSONL file.

Live calls require **outbound network access** and `IMAGEGEN_OPENROUTER_API_KEY`.
`--dry-run` requires neither (it prints the request payload and computed output paths).

## Setup

Provide an OpenRouter API key (https://openrouter.ai/keys). The CLI resolves it in this order,
first match wins:

1. `--api-key` flag (explicit override; avoid on shared shells)
2. `IMAGEGEN_OPENROUTER_API_KEY` environment variable
3. `OPENROUTER_API_KEY` environment variable (OpenRouter's conventional name)
4. `.env` file (working directory, then skill root) with either key name

```bash
export IMAGEGEN_OPENROUTER_API_KEY="sk-or-..."      # or OPENROUTER_API_KEY
export IMAGEGEN_DEFAULT_MODEL="google/gemini-3.1-flash-lite-image"   # optional

# or, without touching the shell:
echo 'OPENROUTER_API_KEY=sk-or-...' > .env
```

No Python packages are required for generate/edit/batch. Pillow is optional (only for
`--downscale-max-dim` and `scripts/remove_chroma_key.py`); install with `pip install pillow`
(or `uv pip install pillow`).

Point at the script directly:

```bash
python scripts/image_gen.py generate --prompt "Test" --out output/imagegen/test.png --dry-run
```

## Quick start

Generate (requires key + network):

```bash
python scripts/image_gen.py generate \
  --prompt "A cozy alpine cabin at dawn" \
  --out output/imagegen/alpine-cabin.png
```

Edit:

```bash
python scripts/image_gen.py edit \
  --image input.png \
  --prompt "Replace only the background with a warm sunset" \
  --out output/imagegen/sunset-edit.png
```

## Models
- Default model: `$IMAGEGEN_DEFAULT_MODEL`, or `google/gemini-3.1-flash-lite-image` if unset.
- Override per call with `--model <slug>`, for example
  `--model bytedance-seed/seedream-4.5` or `--model black-forest-labs/flux.2-pro`.
- Browse image models: https://openrouter.ai/models?output_modalities=image
- Model capabilities (transparency, text rendering, max resolution) vary; pick a stronger model
  for dense text, photorealism, or identity-sensitive edits.

## Defaults
- Model: `google/gemini-3.1-flash-lite-image` (unless overridden by env or `--model`)
- Saved file format: `png` (`--output-format png|jpeg|webp`)
- Default one-off output path: `output/imagegen/output.png`
- `--n`: `1` (max `10`) — variants of a single prompt, one API call per variant
- `--max-attempts`: `3` (retries on 429/5xx/network errors with exponential backoff)

## Sizing / aspect ratio
The endpoint does not take an exact `WIDTHxHEIGHT`; carry size intent in the prompt. Use
`--aspect-ratio 16:9` (appended to the prompt as a hint) or state framing in `--composition`.
Actual output dimensions depend on the model.

## Output handling
- `--out` sets a one-off output path; `--out-dir` names files `image_1.<ext>`, `image_2.<ext>`.
- `--output-format` controls the saved file type (png/jpeg/webp); the CLI decodes the returned
  image bytes and writes them, converting for downscaled copies as needed.
- Reruns fail if a target file already exists unless you pass `--force`.
- Use `tmp/imagegen/` for scratch files and `output/imagegen/` for finals.

## Prompt augmentation flags
The CLI can assemble a structured spec from your prompt plus optional labeled hints
(`--augment` is on by default; disable with `--no-augment`):

```bash
python scripts/image_gen.py generate \
  --prompt "A minimal hero image of a ceramic coffee mug" \
  --use-case "product-mockup" \
  --style "clean product photography" \
  --composition "wide product shot with usable negative space for page copy" \
  --constraints "no logos, no text" \
  --out output/imagegen/mug-hero.png
```

Available hint flags: `--use-case`, `--scene`, `--subject`, `--style`, `--composition`,
`--lighting`, `--palette`, `--materials`, `--aspect-ratio`, `--text`, `--constraints`,
`--negative`.

## Downscaled web copy
Write an additional smaller copy for fast web loading (requires Pillow):

```bash
python scripts/image_gen.py generate \
  --prompt "A cozy alpine cabin at dawn" \
  --downscale-max-dim 1024 \
  --out output/imagegen/alpine-cabin.png
# also writes output/imagegen/alpine-cabin-web.png
```

## Editing with input images
- Pass one or more input images with repeated `--image` flags; their order is meaningful, so
  describe each image by index and role in the prompt.
- Images are embedded in the request as base64 data URLs (each under 50MB).
- Repeat invariants in the prompt (`change only the background; keep the subject unchanged`) to
  reduce drift.
- There is no separate mask parameter on this path; guide the edit with the prompt.

## Batch generation
Run many distinct prompts concurrently:

```bash
mkdir -p tmp/imagegen output/imagegen/batch
cat > tmp/imagegen/prompts.jsonl << 'EOF'
{"prompt":"Cavernous hangar interior with a compact shuttle parked near the center","use_case":"stylized-concept","composition":"wide-angle, low-angle","constraints":"no logos or trademarks; no watermark"}
{"prompt":"Gray wolf in profile in a snowy forest","use_case":"photorealistic-natural","composition":"eye-level","constraints":"no logos or trademarks; no watermark"}
EOF

python scripts/image_gen.py generate-batch \
  --input tmp/imagegen/prompts.jsonl \
  --out-dir output/imagegen/batch \
  --concurrency 5

rm -f tmp/imagegen/prompts.jsonl
```

Notes:
- `generate-batch` requires `--out-dir`.
- `--concurrency` controls parallelism (default `5`, max `25`); jobs run in a thread pool.
- Per-job overrides in JSONL: `model`, `n`, `output_format`, `out`, and prompt-augmentation
  fields (`use_case`, `scene`, `subject`, `style`, `composition`, `lighting`, `palette`,
  `materials`, `aspect_ratio`, `text`, `constraints`, `negative`).
- `--n` makes multiple variants of one prompt; `generate-batch` is for many different prompts.
- Per-job `out` is treated as a filename under `--out-dir`.
- `--fail-fast` stops the batch on the first error (best-effort; in-flight jobs finish).

## Transparent images
Native transparency support is model-dependent. The reliable cross-model path is chroma-key:
generate the subject on a flat solid `#00ff00` background, then remove it locally:

```bash
python scripts/remove_chroma_key.py \
  --input <source> --out <final.png> \
  --auto-key border --soft-matte \
  --transparent-threshold 12 --opaque-threshold 220 --despill
```

Validate alpha, transparent corners, and no key-color fringe. See `SKILL.md` for the full
prompt and validation steps.

## Guardrails
- Do not create one-off runners (for example `gen_images.py`) unless the user explicitly asks
  for a custom wrapper.
- **Never modify** `scripts/image_gen.py`. If something is missing, ask the user first.

## See also
- OpenRouter image API quick reference: `references/image-api.md`
- Prompt examples: `references/sample-prompts.md`
- Prompting principles: `references/prompting.md`
