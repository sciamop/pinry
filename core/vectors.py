"""'Similar' by CLIP vector: every pin's embedding in one numpy matrix, brute-force cosine.

Tens of thousands of 512-d vectors is a few tens of MB and a millisecond-scale matrix product, so no
ANN index. The matrix reloads when the embedding table changes (row count or newest row).
"""
import threading

import numpy as np
from django.db.models import Max

from core.models import PinEmbedding

MODEL = "ViT-B-32/laion2b_s34b_b79k"   # the macpro archive's model: pins share a space with its 18M images

_lock = threading.Lock()
_cache = {"sig": None, "ids": np.zeros(0, np.int64), "matrix": np.zeros((0, 0), np.float32), "pos": {}}


def _load():
    qs = PinEmbedding.objects.filter(model=MODEL)
    sig = (qs.count(), qs.aggregate(m=Max("created"))["m"])
    with _lock:
        if sig != _cache["sig"]:
            rows = list(qs.order_by("pin_id").values_list("pin_id", "vec"))
            ids = np.array([r[0] for r in rows], np.int64)
            matrix = (np.stack([np.frombuffer(bytes(r[1]), "<f4") for r in rows]) if rows
                      else np.zeros((0, 0), np.float32))
            _cache.update(sig=sig, ids=ids, matrix=matrix, pos={int(p): i for i, p in enumerate(ids)})
        return _cache["ids"], _cache["matrix"], _cache["pos"]


def has(pin_id):
    return pin_id in _load()[2]


def ranked(pin_id, allowed_ids, limit):
    """[(pin_id, cosine)] of the `limit` allowed pins closest to pin_id, closest first; [] if it has no vector."""
    ids, matrix, pos = _load()
    if pin_id not in pos:
        return []
    sims = matrix @ matrix[pos[pin_id]]
    ok = np.isin(ids, np.fromiter(allowed_ids, np.int64)) & (ids != pin_id)
    cand = np.flatnonzero(ok)
    top = cand[np.argsort(-sims[cand], kind="stable")[:limit]]
    return [(int(ids[i]), float(sims[i])) for i in top]
