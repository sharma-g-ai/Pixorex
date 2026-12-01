"""Local AI server for Pixorex: the vision model and OCR on this machine, no cloud call.

Experiment build (auto schema selection, Nov 2026). It stands in for OpenAI behind the AI
Inference Proxy: the worker's existing OpenAI-style call is pointed here with
PIXOREX_OPENAI_URL, so no OpenAI key is used.

  POST /v1/chat/completions   OpenAI chat format: system + user text, images as data URLs.
                              Answered by Qwen3-VL-4B-Instruct (int4) on OpenVINO GenAI.
  POST /v1/ocr                {"images": ["<base64 jpeg>", ...]} ->
                              {"photos": [{"lines": [...], "scores": [...], "sharpness": s}]}
                              RapidOCR (PP-OCR on ONNX Runtime): no language model, so it
                              cannot invent text. Sharpness = variance of the Laplacian.
  GET  /health

  uv run --project local_ai python local_ai/server.py           (from the Pixorex folder)
  env: LOCAL_AI_MODEL_DIR (default ../experiment/models/Qwen3-VL-4B-Instruct-int4-ov),
       LOCAL_AI_DEVICE (GPU, falls back to CPU), LOCAL_AI_PORT (8800)

One request at a time reaches the model (a lock): the worker queues behind it.
"""

import base64
import io
import json
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import openvino as ov
import openvino_genai as ov_genai
from PIL import Image

HERE = Path(__file__).resolve().parent
MODEL_DIR = Path(os.environ.get(
    "LOCAL_AI_MODEL_DIR", HERE.parents[1] / "experiment" / "models" / "Qwen3-VL-4B-Instruct-int4-ov"))
DEVICE = os.environ.get("LOCAL_AI_DEVICE", "GPU")
PORT = int(os.environ.get("LOCAL_AI_PORT", "8800"))
MAX_SIDE = 1024  # long side of each photo for the model: a nameplate stays readable

MAX_BODY = 40 * 1024 * 1024
DEFAULT_MAX_TOKENS = 1500


class Model:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.device = DEVICE
        started = time.monotonic()
        try:
            self.pipe = ov_genai.VLMPipeline(str(MODEL_DIR), DEVICE)
        except RuntimeError:
            if DEVICE == "CPU":
                raise
            self.device = "CPU"
            self.pipe = ov_genai.VLMPipeline(str(MODEL_DIR), "CPU")
        print(f"model loaded on {self.device} in {time.monotonic() - started:.0f}s", flush=True)
        self._ocr = None

    def generate(self, prompt: str, images: list[Image.Image], max_tokens: int,
                 repetition_penalty: float) -> tuple[str, int, int]:
        config = ov_genai.GenerationConfig()
        config.max_new_tokens = max_tokens
        config.do_sample = False  # same photo, same answer
        config.repetition_penalty = repetition_penalty
        tensors = []
        for img in images:
            img = img.convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            tensors.append(ov.Tensor(np.asarray(img, dtype=np.uint8)[None]))
        with self.lock:
            out = self.pipe.generate(prompt, images=tensors, generation_config=config)
        text = out.texts[0] if hasattr(out, "texts") else str(out)
        return text, len(prompt) // 4, len(text) // 4  # rough token counts, for the attempt row

    def ocr(self, img: Image.Image) -> dict:
        if self._ocr is None:
            from rapidocr import RapidOCR

            self._ocr = RapidOCR()
        rgb = np.asarray(img.convert("RGB"))
        result = self._ocr(rgb)
        grey = img.convert("L")
        grey.thumbnail((1024, 1024))
        a = np.asarray(grey, dtype=np.float32)
        lap = -4 * a[1:-1, 1:-1] + a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
        return {
            "lines": [str(t) for t in (result.txts or [])],
            "scores": [round(float(s), 3) for s in (result.scores or [])],
            "sharpness": round(float(lap.var()), 1),
        }


MODEL: Model | None = None


def _image(data: str) -> Image.Image:
    """A data URL (data:image/jpeg;base64,...) or plain base64."""
    if data.startswith("data:"):
        data = data.split(",", 1)[1]
    return Image.open(io.BytesIO(base64.b64decode(data)))


def chat(body: dict) -> dict:
    texts, images = [], []
    for message in body.get("messages") or []:
        content = message.get("content")
        if isinstance(content, str):
            texts.append(content)
            continue
        for part in content or []:
            if part.get("type") == "text":
                texts.append(part.get("text") or "")
            elif part.get("type") == "image_url":
                images.append(_image((part.get("image_url") or {}).get("url") or ""))
    prompt = "\n\n".join(t for t in texts if t)
    max_tokens = int(body.get("max_tokens") or body.get("max_completion_tokens") or DEFAULT_MAX_TOKENS)
    penalty = float(body.get("repetition_penalty") or 1.0)
    started = time.monotonic()
    text, tokens_in, tokens_out = MODEL.generate(prompt, images, max_tokens, penalty)
    print(f"chat: {len(images)} photo(s), {time.monotonic() - started:.1f}s", flush=True)
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "model": body.get("model") or "qwen3-vl-4b-int4-local",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
    }


def ocr(body: dict) -> dict:
    started = time.monotonic()
    photos = [MODEL.ocr(_image(b)) for b in body.get("images") or []]
    print(f"ocr: {len(photos)} photo(s), {time.monotonic() - started:.1f}s", flush=True)
    return {"photos": photos}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") in ("/health", "/v1/health"):
            self._send(200, {"status": "ok", "device": MODEL.device if MODEL else None})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._send(413, {"error": "too large"})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            path = re.sub(r"/+$", "", self.path)
            if path.endswith("/chat/completions"):
                self._send(200, chat(body))
            elif path.endswith("/ocr"):
                self._send(200, ocr(body))
            else:
                self._send(404, {"error": "not found"})
        except Exception as exc:  # one bad request must not stop the server
            print(f"error: {type(exc).__name__}: {exc}", flush=True)
            self._send(500, {"error": type(exc).__name__})

    def log_message(self, *_args) -> None:  # requests are logged by chat()/ocr() only
        pass


def main() -> None:
    global MODEL
    print(f"loading {MODEL_DIR.name} ...", flush=True)
    MODEL = Model()
    # Warm-up: the first OCR call loads its models (~30 s) and the first generate prepares the
    # GPU; a phone-shaped photo (1080x1920) is used for both. (Warming every photo shape was
    # tried on 1 Dec 2026: 8 minutes at start and no faster first call, so it was dropped.)
    started = time.monotonic()
    phone = Image.new("RGB", (1080, 1920), "white")
    MODEL.ocr(phone)
    MODEL.generate("Say OK.", [phone], max_tokens=4, repetition_penalty=1.0)
    print(f"warmed up in {time.monotonic() - started:.0f}s", flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"local AI server on http://localhost:{PORT}/v1", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
