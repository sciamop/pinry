#!/usr/bin/env python3
"""Give every pin a CLIP image vector, for "similar" (core/vectors.py). Runs on a machine with torch, not
on the Pinry server: it asks Pinry (as a staff user) which pins have no vector and which model the server
wants, downloads those images, embeds them and posts the vectors back.

    python scripts/embed_pins.py --api http://192.168.68.76:9002 --token-file ~/.config/pinry/staging-vectors-token

The first run does every pin; after that only new ones. With nothing missing it is one request and the model
is never loaded, so it is cheap to run from a timer (or keep it running with --watch SECONDS). Images that
are gone or can't be decoded are remembered in ~/.cache/pinry-embed/<host>.skip.json and not retried.
Needs: numpy, Pillow, requests, torch, open_clip_torch.
"""
import argparse
import base64
import io
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

BATCH = 32


class BadImage(Exception):
    """This pin's image is gone or unreadable: skip it for good (unlike a network error, which is retried)."""


class Pinry:
    def __init__(self, api, token, session=None):
        if session is None:
            import requests
            session = requests.Session()
        self.api = api.rstrip("/")
        self.session = session
        self.session.headers["Authorization"] = f"Token {token}"

    def missing(self):
        """{model, dim, pins: [{id, image}]}"""
        r = self.session.get(f"{self.api}/api/v2/pin-embeddings/missing/", timeout=120)
        r.raise_for_status()
        return r.json()

    def image(self, url):
        from PIL import Image
        r = self.session.get(url, timeout=60)
        if r.status_code in (404, 410):
            raise BadImage(f"HTTP {r.status_code}")
        r.raise_for_status()
        try:
            with Image.open(io.BytesIO(r.content)) as im:
                return im.convert("RGB")
        except (OSError, ValueError) as e:            # not an image / truncated
            raise BadImage(str(e))

    def post(self, model, vecs):
        """vecs {pin id: vector}; the server normalises and stores them. Returns {stored, skipped_pins}."""
        body = {"model": model, "vectors": {
            str(pid): base64.b64encode(np.asarray(v, "<f4").tobytes()).decode() for pid, v in vecs.items()}}
        r = self.session.post(f"{self.api}/api/v2/pin-embeddings/", json=body, timeout=120)
        if r.status_code == 400:
            raise RuntimeError(f"server refused vectors: {r.json().get('error')}")
        r.raise_for_status()
        return r.json()


def run(pinry, make_embedder, skip_path, log=print, batch=BATCH):
    """Embed and post every pin the server lists as missing. make_embedder(model name) -> embed(list of PIL
    images) -> array of vectors; called only if there is work. Returns how many vectors were stored."""
    data = pinry.missing()
    skip = set(json.loads(skip_path.read_text())) if skip_path.exists() else set()
    todo = [p for p in data["pins"] if p["id"] not in skip]
    if not todo:
        return 0
    log(f"{len(todo)} pins to embed with {data['model']}")
    embed = make_embedder(data["model"])
    done, started = 0, time.monotonic()
    for i in range(0, len(todo), batch):
        ids, images = [], []
        for p in todo[i:i + batch]:
            try:
                images.append(pinry.image(p["image"]))
                ids.append(p["id"])
            except BadImage as e:
                log(f"skip pin {p['id']}: {e}")
                skip.add(p["id"])
        if images:
            done += pinry.post(data["model"], dict(zip(ids, embed(images))))["stored"]
        skip_path.parent.mkdir(parents=True, exist_ok=True)
        skip_path.write_text(json.dumps(sorted(skip)))
        rate = done / max(time.monotonic() - started, 1e-9)
        log(f"  {min(i + batch, len(todo))}/{len(todo)}  {rate:.1f}/s")
    return done


def clip_embedder(device="cpu"):
    """make_embedder for run(): loads the server's open_clip model ("<arch>/<pretrained>") once per name."""
    loaded = {}

    def make(name):
        if name not in loaded:
            import open_clip
            import torch
            arch, pretrained = name.split("/", 1)
            model, _, pre = open_clip.create_model_and_transforms(arch, pretrained=pretrained, device=device)
            model.eval()

            def embed(images):
                with torch.inference_mode():
                    x = torch.stack([pre(im) for im in images]).to(device)
                    return model.encode_image(x).float().cpu().numpy()
            loaded[name] = embed
        return loaded[name]
    return make


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--api", required=True, help="Pinry base URL, e.g. https://pinry.example.com")
    ap.add_argument("--token-file", type=Path, required=True, help="API token of a staff user")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--watch", type=float, metavar="SECONDS", help="keep running, checking this often")
    a = ap.parse_args()
    pinry = Pinry(a.api, a.token_file.expanduser().read_text().strip())
    skip_path = Path.home() / ".cache/pinry-embed" / f"{urlparse(a.api).netloc}.skip.json"
    make = clip_embedder(a.device)
    while True:
        t = time.time()
        try:
            n = run(pinry, make, skip_path, log=lambda *m: print(*m, file=sys.stderr, flush=True))
        except Exception as e:                       # server down etc.: a one-shot run fails, a watcher waits
            if not a.watch:
                raise
            print(f"error: {e}", file=sys.stderr, flush=True)
            n = 0
        if n:
            print(f"stored {n} vectors in {time.time() - t:.0f}s", file=sys.stderr, flush=True)
        if not a.watch:
            return
        time.sleep(a.watch)


if __name__ == "__main__":
    main()
