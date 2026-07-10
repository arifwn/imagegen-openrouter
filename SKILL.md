---
name: "imagegen-openrouter"
description: "Generate or edit raster images via OpenRouter when the task benefits from AI-created bitmap visuals such as photos, illustrations, textures, sprites, mockups, or transparent-background cutouts. Use when the assistant should create a brand-new image, transform an existing image, or derive visual variants from references, and the output should be a bitmap asset rather than repo-native code or vector. Do not use when the task is better handled by editing existing SVG/vector/code-native assets, extending an established icon or logo system, or building the visual directly in HTML/CSS/canvas."
---

# Image Generation Skill (OpenRouter)

Generates or edits images for the current project (for example website assets, game assets,
UI mockups, product mockups, wireframes, logo design, photorealistic images, or infographics)
using image models on [OpenRouter](https://openrouter.ai).

All work goes through one tool: the bundled `scripts/image_gen.py` CLI, which calls
OpenRouter's chat-completions endpoint with `modalities: ["image", "text"]`. There is no
separate "built-in" image tool — the CLI is the single path for generate, edit, and batch.

## Setup

Requires an OpenRouter API key. Never ask the user to paste the key into chat — ask them to
provide it via one of the mechanisms below and confirm when ready. Create a key at
https://openrouter.ai/keys.

The CLI resolves the key in this order (first match wins):
1. `--api-key` flag (explicit override; avoid on shared shells — it can leak into process
   listings and shell history).
2. `IMAGEGEN_OPENROUTER_API_KEY` environment variable (canonical, namespaced).
3. `OPENROUTER_API_KEY` environment variable (OpenRouter's conventional name — used if already
   set for other tools).
4. A `.env` file (in the working directory, then the skill root) containing either of the above
   names, e.g. `OPENROUTER_API_KEY=sk-or-...`.

Prefer setting an environment variable or a `.env` file so the key is not passed on the command
line. Other config:

- `IMAGEGEN_DEFAULT_MODEL` (optional) — the default model slug. If unset, the CLI uses
  `google/gemini-3.1-flash-lite-image`. Override per-call with `--model`.

No Python packages are required for `generate`/`edit`/`generate-batch` (standard library only).
Pillow is optional and only needed for `--downscale-max-dim` and the chroma-key helper
(`scripts/remove_chroma_key.py`).

Browse available image models at https://openrouter.ai/models?output_modalities=image.

## Rules

- Use `scripts/image_gen.py` for all generation, editing, and batch requests. Do not write
  one-off SDK runners.
- Never modify `scripts/image_gen.py`. If something is missing, ask the user first.
- The word "batch" alone is not a special mode: if the user asks for many assets, issue one
  job per asset (via `--n` for variants of one prompt, or `generate-batch` for distinct
  prompts). `--n` is for variants of a single prompt; distinct assets need distinct prompts.
- Do not overwrite an existing asset unless the user explicitly asked for replacement;
  otherwise create a sibling versioned filename such as `hero-v2.png` or `item-icon-edited.png`
  (the CLI refuses to overwrite without `--force`).

## Save-path policy

- Write intermediate/scratch files under `tmp/imagegen/`; write final artifacts under
  `output/imagegen/` (or a destination the user names).
- If an image is meant for the current project, save or move the final selected image into the
  workspace and update any consuming code or references. Never leave a project-referenced asset
  only in a scratch/temp location.
- For preview or brainstorming only, a temporary path is fine.

## When to use
- Generate a new image (concept art, product shot, cover, website hero).
- Generate a new image using one or more reference images for style, composition, or mood.
- Edit an existing image (inpainting, lighting/weather transformations, background replacement,
  object removal, compositing, transparent background).
- Produce many assets or variants for one task.

## When not to use
- Extending or matching an existing SVG/vector icon set, logo system, or illustration library
  inside the repo.
- Creating simple shapes, diagrams, wireframes, or icons that are better produced directly in
  SVG, HTML/CSS, or canvas.
- Making a small project-local asset edit when the source file already exists in an editable
  native format.
- Any task where the user clearly wants deterministic code-native output instead of a generated
  bitmap.

## Decision tree

Two separate questions:

1. **Intent:** new image or edit of an existing image?
2. **Execution strategy:** one asset or many assets/variants?

Intent:
- If the user wants to modify an existing image while preserving parts of it, treat it as
  **edit** (`edit` subcommand with `--image`).
- If the user provides images only as references for style, composition, mood, or subject
  guidance, treat it as **generate** (input images still go in via `--image` on `edit`, or
  describe them in the prompt for `generate`).
- If the user provides no images, treat it as **generate**.

Execution strategy:
- One asset → a single `generate`/`edit` call.
- Several variants of one prompt → `--n` (2–10).
- Many distinct assets → one `generate` call each, or `generate-batch` with a JSONL file.

Assume the user wants a new image unless they clearly ask to change an existing one.

## Workflow
1. Decide intent: `generate` or `edit`.
2. Decide whether the output is preview-only or consumed by the current project.
3. Decide execution strategy: single asset vs `--n` variants vs `generate-batch`.
4. Collect inputs up front: prompt(s), exact text (verbatim), constraints/avoid list, and any
   input images. Label each input image's role (edit target, style reference, compositing
   input).
5. Augment the prompt based on specificity:
   - If the user's prompt is already specific and detailed, normalize it into a clear spec
     without adding creative requirements.
   - If the user's prompt is generic, add tasteful augmentation only when it materially
     improves output quality. The CLI's `--use-case`, `--style`, `--composition`, etc. flags
     assemble a structured spec (see `references/cli.md`).
6. Run `scripts/image_gen.py`. Pick a suitable model with `--model` when the default is not
   ideal (for example a stronger model for dense text or photorealism).
7. Inspect outputs and validate: subject, style, composition, text accuracy, and
   invariants/avoid items.
8. Iterate with a single targeted change, then re-check. For edits, repeat invariants every
   iteration to reduce drift.
9. For project-bound work, move or copy the selected artifact into the workspace and update any
   consuming code or references.
10. For batches or multi-asset requests, persist every requested deliverable in the workspace
    unless the user explicitly asked to keep outputs preview-only.
11. Always report the final saved path(s), plus the final prompt or prompt set and the model
    used.

## Transparent image requests

Native transparent-background support varies by model, so the reliable cross-model path is to
generate on a flat chroma-key background and remove it locally.

Default sequence:
1. Generate the subject on a perfectly flat solid chroma-key background (default `#00ff00`; use
   `#ff00ff` for green subjects; avoid a key color that appears in the subject).
2. Remove the key color to alpha with the bundled helper:
   ```bash
   python scripts/remove_chroma_key.py \
     --input <source> \
     --out <final.png> \
     --auto-key border \
     --soft-matte \
     --transparent-threshold 12 \
     --opaque-threshold 220 \
     --despill
   ```
3. Validate that the output has an alpha channel, transparent corners, plausible subject
   coverage, and no obvious key-color fringe. If a thin fringe remains, retry once with
   `--edge-contract 1`; use `--edge-feather 0.25` only when the edge is visibly stair-stepped
   and the subject is not shiny or reflective.
4. Save the final alpha PNG/WebP in the project if the asset is project-bound.

Prompt transparent requests like this:

```text
Create the requested subject on a perfectly flat solid #00ff00 chroma-key background for background removal.
The background must be one uniform color with no shadows, gradients, texture, reflections, floor plane, or lighting variation.
Keep the subject fully separated from the background with crisp edges and generous padding.
Do not use #00ff00 anywhere in the subject.
No cast shadow, no contact shadow, no reflection, no watermark, and no text unless explicitly requested.
```

Chroma-key removal is imperfect for complex subjects (hair, fur, feathers, smoke, glass,
liquids, translucent or reflective materials, soft shadows). For those, prefer a model that
supports native transparency and request a PNG output, or tell the user the cutout may need
manual cleanup.

## Prompt augmentation

Reformat user prompts into a structured, production-oriented spec. Make the goal clearer and
more actionable without blindly adding detail.

### Specificity policy
- If the prompt is already specific and detailed, preserve that specificity and only
  normalize/structure it.
- If the prompt is generic, add tasteful augmentation only when it will materially improve the
  result.

Allowed augmentations: composition/framing hints, polish level or intended-use hints, practical
layout guidance, reasonable scene concreteness that supports the stated request.

Not allowed: extra characters or objects not implied by the request; brand names, slogans,
palettes, or narrative beats not implied; arbitrary side-specific placement unless the layout
supports it.

## Use-case taxonomy (exact slugs)

Classify each request into one bucket and keep the slug consistent across prompts and
references.

Generate:
- `photorealistic-natural` — candid/editorial lifestyle scenes with real texture and natural lighting.
- `product-mockup` — product/packaging shots, catalog imagery, merch concepts.
- `ui-mockup` — app/web interface mockups and wireframes; specify the desired fidelity.
- `infographic-diagram` — diagrams/infographics with structured layout and text.
- `scientific-educational` — classroom explainers, scientific diagrams, learning visuals with required labels and accuracy constraints.
- `ads-marketing` — campaign concepts and ad creatives with audience, brand position, scene, and exact tagline/copy.
- `productivity-visual` — slide, chart, workflow, and data-heavy business visuals.
- `logo-brand` — logo/mark exploration, vector-friendly.
- `illustration-story` — comics, children's book art, narrative scenes.
- `stylized-concept` — style-driven concept art, 3D/stylized renders.
- `historical-scene` — period-accurate/world-knowledge scenes.

Edit:
- `text-localization` — translate/replace in-image text, preserve layout.
- `identity-preserve` — try-on, person-in-scene; lock face/body/pose.
- `precise-object-edit` — remove/replace a specific element (including interior swaps).
- `lighting-weather` — time-of-day/season/atmosphere changes only.
- `background-extraction` — transparent background / clean cutout via the chroma-key workflow above.
- `style-transfer` — apply reference style while changing subject/scene.
- `compositing` — multi-image insert/merge with matched lighting/perspective.
- `sketch-to-render` — drawing/line art to photoreal render.

## Shared prompt schema

Use the following labeled spec as prompt scaffolding. The CLI's augmentation flags map to these
lines (see `references/cli.md`).

```text
Use case: <taxonomy slug>
Asset type: <where the asset will be used>
Primary request: <user's main prompt>
Input images: <Image 1: role; Image 2: role> (optional)
Scene/backdrop: <environment>
Subject: <main subject>
Style/medium: <photo/illustration/3D/etc>
Composition/framing: <wide/close/top-down; placement>
Lighting/mood: <lighting + mood>
Color palette: <palette notes>
Materials/textures: <surface details>
Aspect ratio: <e.g. 16:9> (optional)
Text (verbatim): "<exact text>"
Constraints: <must keep/must avoid>
Avoid: <negative constraints>
```

Augmentation rules:
- Keep it short; add only details that materially improve the prompt.
- For edits, explicitly list invariants (`change only X; keep Y unchanged`).
- If a critical detail is missing and blocks success, ask; otherwise proceed.

## Examples

### Generation example (hero image)
```text
Use case: product-mockup
Asset type: landing page hero
Primary request: a minimal hero image of a ceramic coffee mug
Style/medium: clean product photography
Composition/framing: wide composition with usable negative space for page copy if needed
Lighting/mood: soft studio lighting
Constraints: no logos, no text, no watermark
```

### Edit example (invariants)
```text
Use case: precise-object-edit
Asset type: product photo background replacement
Primary request: replace only the background with a warm sunset gradient
Constraints: change only the background; keep the product and its edges unchanged; no text; no watermark
```

## Prompting best practices
- Structure the prompt as scene/backdrop → subject → details → constraints.
- Include intended use (ad, UI mock, infographic) to set the mode and polish level.
- Use camera/composition language for photorealism.
- Quote exact text and specify typography + placement; spell tricky words letter-by-letter and
  require verbatim rendering.
- For multi-image inputs, reference images by index and describe how they should be used.
- For edits, repeat invariants every iteration to reduce drift.
- Iterate with single-change follow-ups.
- If the prompt is generic, add only the extra detail that will materially help; if it is
  already detailed, normalize instead of expanding.

More principles: `references/prompting.md`. Copy/paste specs: `references/sample-prompts.md`.

## Reference map
- `references/cli.md`: full `scripts/image_gen.py` CLI usage (flags, subcommands, recipes).
- `references/image-api.md`: OpenRouter image API quick reference (endpoint, request/response,
  model discovery, editing).
- `references/prompting.md`: shared prompting principles.
- `references/sample-prompts.md`: copy/paste prompt recipes.
- `scripts/image_gen.py`: the CLI implementation. Do not modify.
- `scripts/remove_chroma_key.py`: local post-processing helper for transparent-image requests.
