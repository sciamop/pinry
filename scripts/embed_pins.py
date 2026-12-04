#!/usr/bin/env python3
"""Give every pin a CLIP image vector, for vector "similar" (core/vectors.py). Runs on the HOST, not in the
Pinry container, so torch stays out of the image; it writes straight into Pinry's SQLite database.

    python -I scripts/embed_pins.py --db /mnt/data/pinry-staging/production.db \
        --media /mnt/data/pinry-staging/static/media

Only pins with no vector are done, so it is cheap to run every few minutes from a timer, or as a
service with --watch 10 (model stays loaded; new pins get a vector within seconds). Pins whose image
can't be read are listed in <db>.embed-skip.json and not retried.
"""
import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

MODEL_NAME, PRETRAINED = "ViT-B-32", "laion2b_s34b_b79k"
MODEL = f"{MODEL_NAME}/{PRETRAINED}"      # must equal core.vectors.MODEL
BATCH = 64


def pending(conn, skip):
    """[(pin_id, image path relative to MEDIA_ROOT)] of pins without a vector from MODEL, oldest first."""
    rows = conn.execute(
        "SELECT p.id, i.image FROM core_pin p JOIN django_images_image i ON i.id = p.image_id "
        "LEFT JOIN core_pinembedding e ON e.pin_id = p.id AND e.model = ? "
        "WHERE e.pin_id IS NULL ORDER BY p.id", (MODEL,)).fetchall()
    return [r for r in rows if r[0] not in skip]


def store(conn, pin_ids, vecs):
    """Save L2-normalised float32 vectors; replaces any older vector of a pin (e.g. from another model)."""
    vecs = np.asarray(vecs, np.float32)
    vecs = vecs / np.linalg.norm(vecs, axis=1, keepdims=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
    with conn:
        # Only for pins that still exist, checked in the same statement: a pin deleted while its batch was
        # being embedded must not get a vector back (deleting a pin cascades to its vector in Django).
        conn.executemany(
            "INSERT OR REPLACE INTO core_pinembedding (pin_id, model, vec, created) "
            "SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM core_pin WHERE id = ?)",
            [(int(p), MODEL, v.astype("<f4").tobytes(), now, int(p)) for p, v in zip(pin_ids, vecs)])


def run(conn, media, embed, skip_path, log=print):
    """Embed every pending pin. embed(list of PIL images) -> array of vectors. Returns how many were stored."""
    from PIL import Image

    skip = set(json.loads(skip_path.read_text())) if skip_path.exists() else set()
    todo = pending(conn, skip)
    done = 0
    for i in range(0, len(todo), BATCH):
        ids, images = [], []
        for pin_id, rel in todo[i:i + BATCH]:
            try:
                with Image.open(media / rel) as im:
                    images.append(im.convert("RGB"))
                ids.append(pin_id)
            except (OSError, ValueError) as e:          # missing / truncated / not an image
                log(f"skip pin {pin_id}: {e}")
                skip.add(pin_id)
        if images:
            store(conn, ids, embed(images))
            done += len(ids)
        skip_path.write_text(json.dumps(sorted(skip)))
        if done and done % 1024 < BATCH:
            log(f"{done}/{len(todo)} embedded")
    return done


def clip_embedder():
    import open_clip
    import torch

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model, _, pre = open_clip.create_model_and_transforms(MODEL_NAME, pretrained=PRETRAINED, device=dev)
    model.eval()

    def embed(images):
        with torch.no_grad():
            return model.encode_image(torch.stack([pre(im) for im in images]).to(dev)).float().cpu().numpy()
    return embed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--media", type=Path, required=True)
    ap.add_argument("--watch", type=float, metavar="SECONDS",
                    help="keep running with the model loaded, checking for new pins this often")
    a = ap.parse_args()
    conn = sqlite3.connect(a.db, timeout=60)
    skip_path = a.db.with_name(a.db.name + ".embed-skip.json")
    if not a.watch and not pending(conn, set(json.loads(skip_path.read_text())) if skip_path.exists() else set()):
        return                                           # nothing new: don't load the model
    embed = clip_embedder()
    while True:
        t = time.time()
        n = run(conn, a.media, embed, skip_path)
        if n:
            print(f"embedded {n} pins in {time.time() - t:.0f}s", file=sys.stderr, flush=True)
        if not a.watch:
            return
        time.sleep(a.watch)


if __name__ == "__main__":
    main()
