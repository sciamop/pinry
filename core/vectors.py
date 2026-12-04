"""'Similar' by CLIP vector: every pin's embedding in one numpy matrix, brute-force cosine.

Tens of thousands of 512/768-d vectors is a few tens of MB and a millisecond-scale matrix product, so no
ANN index. The matrix reloads when the embedding table or settings.VECTOR_MODEL changes.
"""
import base64
import binascii
import threading

import numpy as np
from django.conf import settings
from django.db import transaction
from django.db.models import Max

from core.models import Pin, PinEmbedding


def model():
    return settings.VECTOR_MODEL


_lock = threading.Lock()
_cache = {"sig": None, "ids": np.zeros(0, np.int64), "matrix": np.zeros((0, 0), np.float32), "pos": {}}


def _load():
    name = model()
    qs = PinEmbedding.objects.filter(model=name)
    sig = (name, qs.count(), qs.aggregate(m=Max("created"))["m"])
    with _lock:
        if sig != _cache["sig"]:
            rows = list(qs.order_by("pin_id").values_list("pin_id", "vec"))
            ids = np.array([r[0] for r in rows], np.int64)
            matrix = (np.stack([np.frombuffer(bytes(r[1]), "<f4") for r in rows]) if rows
                      else np.zeros((0, 0), np.float32))
            _cache.update(sig=sig, ids=ids, matrix=matrix, pos={int(p): i for i, p in enumerate(ids)})
        return _cache["ids"], _cache["matrix"], _cache["pos"]


def dim():
    """Length of this model's stored vectors, or None while there are none."""
    matrix = _load()[1]
    return int(matrix.shape[1]) if len(matrix) else None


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


def missing():
    """Pins with no vector from the current model, oldest first, with their image and its thumbnails."""
    have = PinEmbedding.objects.filter(model=model()).values_list("pin_id", flat=True)
    return (Pin.objects.exclude(id__in=have).order_by("id")
            .select_related("image").prefetch_related("image__thumbnail_set"))


def store(name, b64_by_pin):
    """Save {pin id: base64 float32 vector} made by `name`, L2-normalised, replacing a pin's old vector.

    All or nothing: any bad vector raises ValueError and nothing is saved. Ids of pins that no longer
    exist are skipped (deleted between asking and posting). Returns (stored count, skipped ids).
    """
    if name != model():
        raise ValueError(f"this server uses {model()}, not {name}")
    if not isinstance(b64_by_pin, dict):
        raise ValueError("vectors must be an object of {pin id: base64 float32}")
    decoded = {}
    for key, b64 in b64_by_pin.items():
        try:
            raw = base64.b64decode(b64, validate=True)
            pin_id = int(key)
        except (ValueError, TypeError, binascii.Error):
            raise ValueError(f"pin {key}: needs an integer id and a base64 vector")
        if not raw or len(raw) % 4:
            raise ValueError(f"pin {key}: not a float32 vector")
        vec = np.frombuffer(raw, "<f4").astype(np.float64)
        norm = np.linalg.norm(vec)
        if not np.isfinite(vec).all() or not np.isfinite(norm) or norm == 0:
            raise ValueError(f"pin {key}: vector is zero or not finite")
        decoded[pin_id] = (vec / norm).astype("<f4")
    dims = {len(v) for v in decoded.values()}
    if len(dims) > 1:
        raise ValueError("vectors differ in length")
    have = dim()
    if dims and have and dims != {have}:
        raise ValueError(f"{name} vectors here are {have}-d, got {dims.pop()}-d")
    known = set(Pin.objects.filter(id__in=list(decoded)).values_list("id", flat=True))
    with transaction.atomic():
        PinEmbedding.objects.filter(pin_id__in=known).delete()
        PinEmbedding.objects.bulk_create(
            [PinEmbedding(pin_id=p, model=name, vec=decoded[p].tobytes()) for p in sorted(known)])
    return len(known), sorted(set(decoded) - known)
