# OpenRouter image API quick reference

This describes how `scripts/image_gen.py` talks to OpenRouter. Image generation runs through
the **chat-completions** endpoint with the `image` output modality; generated images come back
in the assistant message.

## Endpoint
- `POST https://openrouter.ai/api/v1/chat/completions`
- Headers:
  - `Authorization: Bearer $IMAGEGEN_OPENROUTER_API_KEY`
  - `Content-Type: application/json`

## Request
Send a normal chat request with `modalities: ["image", "text"]`:

```json
{
  "model": "google/gemini-nano-banana-3",
  "modalities": ["image", "text"],
  "messages": [
    {
      "role": "user",
      "content": [
        { "type": "text", "text": "A cozy alpine cabin at dawn" }
      ]
    }
  ]
}
```

### Editing / reference images
Add `image_url` parts to the user message content. URLs may be HTTP(S) or base64 data URLs;
the CLI reads local files and embeds them as `data:` URLs.

```json
{
  "role": "user",
  "content": [
    { "type": "text", "text": "Make this a watercolor painting" },
    { "type": "image_url", "image_url": { "url": "data:image/png;base64,<...>" } }
  ]
}
```

Image order is meaningful for multi-image edits/compositing; reference images by index in the
prompt. There is no separate mask parameter — guide edits with the prompt text.

## Response
Generated images are attached to the assistant message under `images`, each as a data URL:

```json
{
  "choices": [
    {
      "message": {
        "role": "assistant",
        "content": "",
        "images": [
          { "type": "image_url", "image_url": { "url": "data:image/png;base64,<...>" } }
        ]
      }
    }
  ]
}
```

The CLI extracts `choices[0].message.images[*].image_url.url`, strips the `data:...;base64,`
prefix, decodes, and writes the file. If a response has **no** images (for example the model
returns only text or a refusal), the CLI raises an error surfacing that text.

## Parameters the CLI uses
- `model`: OpenRouter model slug (from `--model`, `$IMAGEGEN_DEFAULT_MODEL`, or the fallback).
- `modalities`: always `["image", "text"]`.
- `messages`: a single user message with a text part and any input-image parts.
- `--n` variants are produced by issuing N separate requests (not a server-side `n`), since
  multi-image return support varies by model.

Size/quality/transparency are **not** universal request parameters here — they depend on the
model and are best expressed in the prompt (see `--aspect-ratio` and `--composition` in
`references/cli.md`).

## Models
- Discover image models: https://openrouter.ai/models?output_modalities=image
- Programmatic discovery is also available via OpenRouter's models API.
- Example slugs: `google/gemini-nano-banana-3`, `google/gemini-3.1-flash-lite-image`,
  `bytedance-seed/seedream-4.5`, `black-forest-labs/flux.2-pro`, `openai/gpt-image-1`.
- Capabilities differ per model (text rendering fidelity, native transparency, max resolution,
  cost, latency). Choose accordingly.

## Limits and notes
- Input images are embedded as base64; keep each under 50MB.
- Large images and higher-capability models increase latency and cost.
- Transient failures (HTTP 429/5xx, network/timeout) are retried with exponential backoff
  (`--max-attempts`, default 3). Non-transient errors (for example HTTP 400) are not retried.
- For true transparent backgrounds, prefer a model that supports it and request PNG output, or
  use the chroma-key workflow in `SKILL.md` / `references/cli.md`.
