#!/usr/bin/env python3
"""OCR daemon for console frames: baidu/Unlimited-OCR on the local GPU, HTTP on loopback.

    POST /ocr                       body = JPEG/PNG bytes -> {"ms", "size", "blocks", "raw"}
    POST /ocr?crop=x0,y0,x1,y1      read only that region (rest blanked; boxes in frame pixels)
    POST /ocr?bin=1                 binarise first (light UI text on art reads as print)
    POST /ocr?prompt=...            override the model prompt
    GET  /health                    -> {"ok": true, "model", "device"}

Each block is {"type": "text"|"title"|"header"|..., "box": [x0, y0, x1, y1] in frame
pixels, "text": "..."}. The model is a document parser: it boxes UI art (avatars,
the home backdrop) as "image" and does not read text drawn on it. A full-frame read
therefore re-reads each large image region binarised and adds what it finds as
"image_text" blocks. One request runs at a time; repeats are served from a cache.

Needs the [ocr] extra (torch + transformers 4.57.1). `ps5nav` starts it on demand
as the `ps5ocr` systemd user unit; by hand:

    ps5nav-ocrd [--port 8095]        # or: python -m ps5nav.ocrd
"""
import argparse
import collections
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import CONFIG

MODEL = "baidu/Unlimited-OCR"
REVISION = "17613a82366d5139300f00cf8984aef90dbfe57f"  # pin: the repo ships remote code
PROMPT = "<image>document parsing."
DET_RE = re.compile(r"<\|det\|>\s*([A-Za-z_][\w-]*)\s*\[([^\]]*)\]\s*<\|/det\|>(.*)")
JUNK = {"", "[non-text]", "[unreadable]", "[no text]"}


def parse(raw, width, height, dx=0, dy=0):
    """Model output -> blocks. Boxes come normalised to 0..999 on each axis."""
    blocks = []
    for line in raw.splitlines():
        m = DET_RE.match(line.strip())
        if m:
            nums = [float(v) for v in m.group(2).split(",")[:4]]
            if len(nums) != 4:
                continue
            x0, y0, x1, y1 = nums
            blocks.append({"type": m.group(1),
                           "box": [dx + round(x0 / 999 * width), dy + round(y0 / 999 * height),
                                   dx + round(x1 / 999 * width), dy + round(y1 / 999 * height)],
                           "text": m.group(3).strip()})
        elif blocks and line.strip():
            # A block's text can run over several output lines.
            blocks[-1]["text"] = (blocks[-1]["text"] + "\n" + line.strip()).strip()
    return blocks


def binarise(img):
    return img.convert("L").point(lambda v: 0 if v > 150 else 255)


class RepeatStop:
    """Stop when the tail of the output is one token run repeated three times."""

    def __call__(self, input_ids, scores, **kwargs):
        ids = input_ids[0, -120:].tolist()
        for p in range(4, 41):
            if len(ids) >= 3 * p and ids[-p:] == ids[-2 * p:-p] == ids[-3 * p:-2 * p]:
                return True
        return False


class Engine:
    def __init__(self, max_new_tokens):
        import torch
        from transformers import AutoModel, AutoTokenizer, StoppingCriteriaList
        from transformers.utils import logging as hf_logging
        hf_logging.set_verbosity_error()
        self.tok = AutoTokenizer.from_pretrained(MODEL, revision=REVISION, trust_remote_code=True)
        self.model = AutoModel.from_pretrained(MODEL, revision=REVISION, trust_remote_code=True,
                                               use_safetensors=True, dtype=torch.bfloat16).eval().cuda()
        # The checkpoint allows 32k new tokens; a UI frame needs a few hundred, and the
        # cap bounds a degenerate repeat loop on a noisy frame.
        self.model.generation_config.max_new_tokens = max_new_tokens
        self.model.generation_config.pad_token_id = self.tok.eos_token_id
        # infer() takes no stopping criteria; inject one so a looping decode (the busy
        # home screen repeats one icon block forever) ends after three repeats.
        generate = self.model.generate
        self.model.generate = lambda **kw: generate(stopping_criteria=StoppingCriteriaList([RepeatStop()]), **kw)
        self.device = torch.cuda.get_device_name(0)
        self.lock = threading.Lock()
        self.cache = collections.OrderedDict()
        self.scratch = tempfile.mkdtemp(prefix="ps5ocr_", dir="/dev/shm" if os.path.isdir("/dev/shm") else None)

    def _infer(self, img, prompt):
        path = os.path.join(self.scratch, "frame.png")
        img.save(path)
        # "base" mode (one 1024px view, no crops) is ~3x faster than "gundam" and
        # read 720p UI frames identically in testing.
        return self.model.infer(self.tok, prompt=prompt, image_file=path, output_path=self.scratch,
                                base_size=1024, image_size=1024, crop_mode=False,
                                no_repeat_ngram_size=35, ngram_window=128, eval_mode=True)

    def _read(self, img, prompt, dx=0, dy=0):
        raw = self._infer(img, prompt)
        return raw, parse(raw, img.width, img.height, dx, dy)

    def ocr(self, data, prompt=None, crop=None, binarize=False):
        from PIL import Image
        prompt = prompt or PROMPT
        key = hashlib.sha1(data + repr((prompt, crop, binarize)).encode()).hexdigest()
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
                return dict(self.cache[key], cached=True)
            t0 = time.monotonic()
            frame = Image.open(io.BytesIO(data)).convert("RGB")
            img = binarise(frame) if binarize else frame
            if crop:
                # Keep the region at its native scale on a blank full-size canvas. A bare crop
                # of a thin caption strip gets stretched to 1024 px and reads unreliably.
                canvas = Image.new(img.mode, img.size, 255 if binarize else 0)
                canvas.paste(img.crop(crop), crop[:2])
                img = canvas
            raw, blocks = self._read(img, prompt)
            if not crop:
                blocks += self._image_text(frame, blocks, prompt)
            blocks = [b for b in blocks if b["type"] == "image" or b["text"].strip().lower() not in JUNK]
            result = {"ms": round((time.monotonic() - t0) * 1000), "size": list(frame.size),
                      "blocks": blocks, "raw": raw}
            self.cache[key] = result
            if len(self.cache) > 256:
                self.cache.popitem(last=False)
            return result

    def _image_text(self, frame, blocks, prompt):
        """Re-read large "image" regions binarised; the model reads light-on-art text that way."""
        width, height = frame.size
        extra = []
        for b in blocks:
            x0, y0, x1, y1 = b["box"]
            if b["type"] != "image" or (x1 - x0) * (y1 - y0) < 0.03 * width * height:
                continue
            # Pad: captions under avatars/tiles sit just outside the art's box.
            box = (max(0, x0 - 40), max(0, y0 - 10), min(width, x1 + 40), min(height, y1 + 60))
            _, inner = self._read(binarise(frame.crop(box)), prompt, box[0], box[1])
            extra += [dict(i, type="image_text") for i in inner
                      if i["type"] != "image" and i["text"].strip().lower() not in JUNK]
        return extra


def serve(engine, port):
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                return self._reply(200, {"ok": True, "model": MODEL, "device": engine.device})
            self._reply(404, {"ok": False})

        def do_POST(self):
            url = urllib.parse.urlparse(self.path)
            if url.path != "/ocr":
                return self._reply(404, {"ok": False})
            q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                crop = tuple(int(float(v)) for v in q["crop"].split(",")) if "crop" in q else None
                res = engine.ocr(data, q.get("prompt"), crop, q.get("bin") in ("1", "true"))
                self._reply(200, dict(res, ok=True))
            except Exception as exc:  # a bad frame must not take the daemon down
                self._reply(500, {"ok": False, "error": repr(exc)})

        def log_message(self, fmt, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("ps5ocr: %s on %s, http://127.0.0.1:%d" % (MODEL, engine.device, port), flush=True)
    srv.serve_forever()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=urllib.parse.urlparse(CONFIG.ocr_url).port or 8095)
    ap.add_argument("--max-new-tokens", type=int, default=1024)
    args = ap.parse_args()
    serve(Engine(args.max_new_tokens), args.port)


if __name__ == "__main__":
    main()
