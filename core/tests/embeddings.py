import base64

import numpy as np
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from core import vectors
from core.models import PinEmbedding
from .helpers import create_image, create_pin, create_user


def b64(*xs, dim=4):
    v = np.array(xs + (0.0,) * (dim - len(xs)), "<f4")
    return base64.b64encode(v.tobytes()).decode()


class PinEmbeddingApiTests(APITestCase):
    def setUp(self):
        self.user = create_user("plain")
        self.staff = create_user("staff")
        self.staff.is_staff = True
        self.staff.save()
        self.pins = [create_pin(self.user, create_image(), []) for _ in range(4)]

    # -- helpers
    def missing(self):
        r = self.client.get(reverse("pin-embedding-missing"))
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def post(self, vecs, model=None):
        return self.client.post(reverse("pin-embedding-list"),
                                {"model": model or vectors.model(), "vectors": vecs}, format="json")

    def similar_ids(self, pin):
        r = self.client.get(reverse("pin-similar", args=[pin.id]))
        return r.data["by"], [p["id"] for p in r.data["results"]]

    # -- access
    def test_only_staff_can_list_or_post(self):
        for who in (None, self.user):
            self.client.force_authenticate(who)
            self.assertIn(self.client.get(reverse("pin-embedding-missing")).status_code, (401, 403))
            self.assertIn(self.post({str(self.pins[0].id): b64(1)}).status_code, (401, 403))
        self.assertFalse(PinEmbedding.objects.exists())

    # -- the round trip the embed script does
    def test_missing_then_post_makes_similar_rank_by_vector(self):
        self.client.force_authenticate(self.staff)
        data = self.missing()
        self.assertEqual(data["model"], vectors.model())
        self.assertIsNone(data["dim"])
        self.assertEqual([p["id"] for p in data["pins"]], [p.id for p in self.pins])
        self.assertTrue(all(p["image"].startswith("http://testserver/media/") for p in data["pins"]))

        q, near, mid, far = self.pins
        r = self.post({str(q.id): b64(1), str(near.id): b64(1, 0.1), str(mid.id): b64(1, 1), str(far.id): b64(0, 1)})
        self.assertEqual(r.data, {"stored": 4, "skipped_pins": []})

        self.assertEqual(self.missing(), {"model": vectors.model(), "dim": 4, "pins": []})
        self.assertEqual(self.similar_ids(q), ("vector", [near.id, mid.id, far.id]))

    def test_stored_vectors_are_normalised(self):
        self.client.force_authenticate(self.staff)
        self.post({str(self.pins[0].id): b64(3, 4)})
        vec = np.frombuffer(bytes(PinEmbedding.objects.get().vec), "<f4")
        self.assertAlmostEqual(float(np.linalg.norm(vec)), 1.0, places=5)

    def test_posting_again_replaces_a_vector_and_similar_sees_it_at_once(self):
        self.client.force_authenticate(self.staff)
        q, a, b, _ = self.pins
        self.post({str(q.id): b64(1), str(a.id): b64(1, 0.1), str(b.id): b64(0, 1)})
        self.assertEqual(self.similar_ids(q)[1][0], a.id)
        self.post({str(b.id): b64(1, 0.01)})
        self.assertEqual(self.similar_ids(q)[1][0], b.id)
        self.assertEqual(PinEmbedding.objects.count(), 3)

    def test_a_deleted_pin_is_skipped_and_the_rest_stored(self):
        self.client.force_authenticate(self.staff)
        r = self.post({str(self.pins[0].id): b64(1), "999999": b64(0, 1)})
        self.assertEqual(r.data, {"stored": 1, "skipped_pins": [999999]})

    # -- refusals: each is a 400 that saves nothing
    def assert_refused(self, vecs, model=None, existing=None):
        self.client.force_authenticate(self.staff)
        if existing:
            self.assertEqual(self.post(existing).status_code, 200)
        before = PinEmbedding.objects.count()
        r = self.post(vecs, model)
        self.assertEqual(r.status_code, 400, r.data)
        self.assertIn("error", r.data)
        self.assertEqual(PinEmbedding.objects.count(), before)

    def test_refuses_another_models_vectors(self):
        self.assert_refused({str(self.pins[0].id): b64(1)}, model="ViT-B-32/something-else")

    def test_refuses_a_length_that_differs_from_the_stored_vectors(self):
        self.assert_refused({str(self.pins[1].id): b64(1, dim=8)}, existing={str(self.pins[0].id): b64(1)})

    def test_refuses_mixed_lengths_in_one_batch(self):
        self.assert_refused({str(self.pins[0].id): b64(1), str(self.pins[1].id): b64(1, dim=8)})

    def test_refuses_zero_nan_and_garbage(self):
        ok = {str(self.pins[0].id): b64(1)}
        nan = base64.b64encode(np.array([np.nan, 1, 0, 0], "<f4").tobytes()).decode()
        for bad in (b64(0), nan, "not base64!", base64.b64encode(b"abc").decode()):
            self.assert_refused(dict(ok, **{str(self.pins[1].id): bad}))
        self.assert_refused({"not-an-id": b64(1)})
        self.assert_refused(["a", "list"])

    # -- the setting
    def test_changing_the_model_setting_ignores_old_vectors_until_re_embedded(self):
        self.client.force_authenticate(self.staff)
        q, a = self.pins[:2]
        self.post({str(q.id): b64(1), str(a.id): b64(1, 0.1)})
        with override_settings(VECTOR_MODEL="ViT-B-32/laion2b_s34b_b79k"):
            data = self.missing()
            self.assertEqual(data["model"], "ViT-B-32/laion2b_s34b_b79k")
            self.assertEqual(len(data["pins"]), 4)
            self.assertEqual(self.similar_ids(q)[0], "tags")
        self.assertEqual(self.similar_ids(q)[0], "vector")
