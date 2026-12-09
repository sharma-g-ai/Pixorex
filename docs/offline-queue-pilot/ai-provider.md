# AI provider for the pilot

The pilot's text-only extraction has its own provider settings (`PIXOREX_OCR_AI_*`); the
worker code reads only those. In Docker Compose, when `PIXOREX_OCR_AI_API_KEY` or
`PIXOREX_OCR_AI_MODEL` is not set, the extraction worker is given the values of
`PIXOREX_OPENAI_API_KEY` and `PIXOREX_OPENAI_MODEL` instead (decided for the pilot: the free key
in `.env` is used). `PIXOREX_OCR_AI_PROVIDER` still decides whether any call leaves the machine.

## Stage 1: the deterministic stub (default)

With no `PIXOREX_OCR_AI_*` settings, the worker uses a stub that runs in the worker process.
It reads the sealed ML Kit text and fills a field when a line starts with the field's label or
one of its captions, followed by `:` or whitespace and a value. It never sees a photo, because
none is sent.

- **Request log.** Every request the stub receives is appended to
  `PIXOREX_OCR_AI_STUB_LOG` (JSON Lines) when that setting is set. Gate 1 compares this log
  with the `extraction_delivery` reservations and checks that no request carried an image.
- **Fault switches.** `PIXOREX_OCR_AI_STUB_FAULTS` names a file; each line is one fault,
  used once, in order: `429`, `429:12` (with Retry-After 12 s), `503`, `timeout`, `network`,
  `malformed`, `truncated`, `400`, `401`, `quota` (429 insufficient_quota). Gate 2 writes the file to inject an outage.

## Stage 2: the free key

When the key is provided, set it **only** in your local environment or `.env` under the pilot
names below, never in a committed file:

| Setting | Meaning | Example |
|---|---|---|
| `PIXOREX_OCR_AI_PROVIDER` | `stub` or `openai_compatible` | `openai_compatible` |
| `PIXOREX_OCR_AI_URL` | Base URL of an OpenAI-compatible chat completions API | depends on the provider |
| `PIXOREX_OCR_AI_API_KEY` | The free key | (secret) |
| `PIXOREX_OCR_AI_MODEL` | Model name at that provider | depends on the provider |
| `PIXOREX_OCR_AI_REASONING_EFFORT` | Sent only when set (OpenAI reasoning models) | empty |
| `PIXOREX_OCR_AI_JSON_MODE` | Ask for `response_format: json_object` | `true` |

`openai_compatible` covers any provider with a `/chat/completions` endpoint, so a free key
from most providers works without code changes. Only text goes out: the ML Kit lines with their
layout, the decoded barcodes, and the pinned field list.

Before a live run: synthetic or cleared labels only, and the provider's data terms must allow
the label text being sent. The TIP disclosure needs updating to say "text only".

## Billing and quota

A 429 whose error code is `insufficient_quota` (or another billing code) is a configuration
problem, not load: the provider configuration pauses, jobs wait with no attempt used, and
operators are alerted in the worker log (`ocr_provider_paused`). After adding credit, resume it:
`uv run python scripts/ocr_redrive.py --resume openai_compatible:<model>`. One probe call checks
it, then the queued jobs run. A plain 429 (rate limit) is retried with backoff.

Status on 7 December 2026: the key in `.env` is valid and can reach `gpt-5.6-terra`, but the
account has no credit (`credit_balance_exhausted`), so live calls are refused until credit is
added.
