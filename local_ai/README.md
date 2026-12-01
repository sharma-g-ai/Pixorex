# Local AI server (auto schema selection, experiment build)

Runs the vision model and OCR on this machine so Pixorex needs no OpenAI key.

| Endpoint | What |
|---|---|
| `POST /v1/chat/completions` | OpenAI chat format, answered by Qwen3-VL-4B-Instruct (int4, OpenVINO, Intel GPU with CPU fallback) |
| `POST /v1/ocr` | RapidOCR lines, scores and sharpness for each photo (no language model) |
| `GET /health` | Model loaded, and on which device |

## Run

The model files are the ones the experiment downloaded
(`../experiment/models/Qwen3-VL-4B-Instruct-int4-ov`, 3.1 GB, Apache-2.0).

```powershell
cd d:\pixorex\auto-schema-selection\Pixorex
uv run --project local_ai python local_ai/server.py        # http://localhost:8800/v1
```

Then start Pixorex with the override that points the AI proxy here:

```powershell
docker compose -f docker-compose.yml -f docker-compose.local-ai.yml up -d --build
```

and give every unit an "Other equipment" type (plus, optionally, the experiment's 12 mock
types to classify into):

```powershell
cd api
$env:PIXOREX_MIGRATIONS_DATABASE_URL = "postgresql://pixorex_owner:local-only@localhost:5433/pixorex"
uv run python scripts/seed_type_selection.py                       # "Other equipment" everywhere
uv run python scripts/seed_type_selection.py --unit "Plant 04" `
    --catalog ..\..\experiment\catalog\mock_schemas.json           # + the 12 mock types
```

Speed on a laptop GPU: about 20-60 s per model call, two calls per scan (select the type,
then extract), so a scan takes 1-2 minutes instead of the 15 s target.
