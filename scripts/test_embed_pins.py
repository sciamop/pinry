"""pytest scripts/test_embed_pins.py — needs numpy and Pillow only (no torch, no Django)."""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import embed_pins  # noqa: E402


@pytest.fixture
def db(tmp_path):
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE django_images_image (id INTEGER PRIMARY KEY, image TEXT);
        CREATE TABLE core_pin (id INTEGER PRIMARY KEY, image_id INTEGER);
        CREATE TABLE core_pinembedding (pin_id INTEGER PRIMARY KEY, model TEXT, vec BLOB, created TEXT);
    """)
    media = tmp_path / "media"
    for n, colour in [(1, "red"), (2, "blue"), (3, None)]:          # pin 3's file is missing
        conn.execute("INSERT INTO django_images_image VALUES (?, ?)", (n, f"x/{n}.png"))
        conn.execute("INSERT INTO core_pin VALUES (?, ?)", (n * 10, n))
        if colour:
            (media / "x").mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (8, 8), colour).save(media / "x" / f"{n}.png")
    return conn, media, tmp_path / "skip.json"


def fake_embed(images):
    """A 'vector' that is the mean colour: different images get different directions."""
    return np.array([np.asarray(im, np.float32).mean(axis=(0, 1)) + 1 for im in images])


def vectors(conn):
    return {p: np.frombuffer(v, "<f4") for p, v, m in conn.execute("SELECT pin_id, vec, model FROM core_pinembedding")
            if m == embed_pins.MODEL}


def test_embeds_every_readable_pin_once_normalised_and_skips_broken_files_for_good(db):
    conn, media, skip = db
    assert embed_pins.run(conn, media, fake_embed, skip, log=lambda *a: None) == 2
    v = vectors(conn)
    assert sorted(v) == [10, 20]
    assert all(abs(np.linalg.norm(x) - 1) < 1e-5 for x in v.values())
    assert embed_pins.run(conn, media, fake_embed, skip, log=lambda *a: None) == 0     # nothing new, 30 not retried
    assert embed_pins.pending(conn, set()) == [(30, "x/3.png")]


def test_a_vector_from_another_model_is_replaced(db):
    conn, media, skip = db
    conn.execute("INSERT INTO core_pinembedding VALUES (10, 'old-model', ?, '2020-01-01')", (b"\0" * 16,))
    embed_pins.run(conn, media, fake_embed, skip, log=lambda *a: None)
    assert sorted(vectors(conn)) == [10, 20]


def test_a_pin_deleted_while_being_embedded_gets_no_vector(db):
    conn, media, skip = db

    def embed_then_user_deletes_pin_10(images):
        conn.execute("DELETE FROM core_pin WHERE id = 10")
        return fake_embed(images)

    embed_pins.run(conn, media, embed_then_user_deletes_pin_10, skip, log=lambda *a: None)
    assert sorted(vectors(conn)) == [20]
