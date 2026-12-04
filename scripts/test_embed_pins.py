"""pytest scripts/test_embed_pins.py — needs numpy and Pillow only (no torch, no Django, no server)."""
import base64
import io
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import embed_pins  # noqa: E402

MODEL = "ViT-L-14/laion2b_s32b_b82k"


def png(colour):
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), colour).save(buf, "PNG")
    return buf.getvalue()


class FakeServer:
    """Pinry's two embedding endpoints and its media, behind a requests-like session."""

    def __init__(self, files):
        self.files = files                    # url -> bytes (None = 404)
        self.stored = {}                      # pin id -> vector
        self.posts = []
        self.headers = {}

    def get(self, url, timeout=None):
        if url.endswith("/api/v2/pin-embeddings/missing/"):
            pins = [{"id": i, "image": f"http://pinry/media/{i}.png"} for i in sorted(self.files_by_id())
                    if i not in self.stored]
            return Resp(200, {"model": MODEL, "dim": None, "pins": pins})
        body = self.files.get(url)
        return Resp(404) if body is None else Resp(200, content=body)

    def post(self, url, json=None, timeout=None):
        assert url == "http://pinry/api/v2/pin-embeddings/"
        self.posts.append(json)
        for pid, b64 in json["vectors"].items():
            self.stored[int(pid)] = np.frombuffer(base64.b64decode(b64), "<f4")
        return Resp(200, {"stored": len(json["vectors"]), "skipped_pins": []})

    def files_by_id(self):
        return {int(u.rsplit("/", 1)[1].split(".")[0]) for u in self.files}


class Resp:
    def __init__(self, status, data=None, content=b""):
        self.status_code, self._data, self.content = status, data, content

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def mean_colour(images):
    return np.array([np.asarray(im, np.float32).mean(axis=(0, 1)) + 1 for im in images])


@pytest.fixture
def setup(tmp_path):
    files = {f"http://pinry/media/{i}.png": png(c) for i, c in [(1, "red"), (2, "blue"), (3, "green")]}
    files["http://pinry/media/4.png"] = b"not an image"
    files["http://pinry/media/5.png"] = None                       # 404
    server = FakeServer(files)
    loads = []

    def make_embedder(name):
        loads.append(name)
        return mean_colour
    return embed_pins.Pinry("http://pinry/", "tok", session=server), server, make_embedder, loads, tmp_path / "s.json"


def test_embeds_every_missing_pin_with_the_servers_model_and_sends_the_token(setup):
    pinry, server, make, loads, skip = setup
    assert embed_pins.run(pinry, make, skip, log=lambda *a: None) == 3
    assert loads == [MODEL]
    assert sorted(server.stored) == [1, 2, 3]
    assert all(p["model"] == MODEL for p in server.posts)
    assert server.headers["Authorization"] == "Token tok"
    np.testing.assert_allclose(server.stored[1], mean_colour([Image.new("RGB", (8, 8), "red")])[0])


def test_broken_and_missing_images_are_skipped_for_good_and_never_load_the_model_again(setup):
    pinry, server, make, loads, skip = setup
    embed_pins.run(pinry, make, skip, log=lambda *a: None)
    assert embed_pins.run(pinry, make, skip, log=lambda *a: None) == 0   # only 4 and 5 left, both skipped
    assert loads == [MODEL]                                             # not loaded a second time


def test_nothing_missing_means_no_model_load(setup):
    pinry, server, make, loads, skip = setup
    server.files = {}
    assert embed_pins.run(pinry, make, skip, log=lambda *a: None) == 0
    assert loads == []


def test_posts_in_batches(setup):
    pinry, server, make, loads, skip = setup
    embed_pins.run(pinry, make, skip, log=lambda *a: None, batch=2)
    assert [sorted(p["vectors"]) for p in server.posts] == [["1", "2"], ["3"]]   # 4 and 5 never sent


def test_a_server_refusal_stops_the_run(setup):
    pinry, server, make, loads, skip = setup
    server.post = lambda url, json=None, timeout=None: Resp(400, {"error": "this server uses X, not Y"})
    with pytest.raises(RuntimeError, match="this server uses X"):
        embed_pins.run(pinry, make, skip, log=lambda *a: None)
