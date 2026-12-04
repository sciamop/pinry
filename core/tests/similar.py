import numpy as np
from django.urls import reverse
from rest_framework.test import APITestCase

from core import vectors
from core.models import Pin, PinEmbedding
from .helpers import create_image, create_pin, create_tag, create_user


def _vec(*xs):
    v = np.array(xs + (0.0,) * (4 - len(xs)), "<f4")
    return (v / np.linalg.norm(v)).tobytes()


class SimilarByVectorTests(APITestCase):
    def setUp(self):
        self.me, self.other = create_user("me"), create_user("other")
        # one image per pin, as in real use: deleting a pin deletes its image, and with it any pin sharing it
        self.query = create_pin(self.me, create_image(), [])
        self.near = create_pin(self.me, create_image(), [])
        self.mid = create_pin(self.me, create_image(), [])
        self.far = create_pin(self.me, create_image(), [])
        self.secret = create_pin(self.other, create_image(), [])
        Pin.objects.filter(id=self.secret.id).update(private=True)
        for pin, vec in [(self.query, _vec(1)), (self.near, _vec(1, 0.1)), (self.mid, _vec(1, 1)),
                         (self.far, _vec(0, 1)), (self.secret, _vec(1, 0.01))]:
            PinEmbedding.objects.create(pin=pin, model=vectors.model(), vec=vec)

    def similar(self, pin, limit=12):
        r = self.client.get(reverse("pin-similar", args=[pin.id]) + "?limit=%d" % limit)
        self.assertEqual(r.status_code, 200, r.data)
        return r.data

    def test_closest_first_with_scores_and_never_itself(self):
        data = self.similar(self.query)
        self.assertEqual(data["by"], "vector")
        self.assertEqual([p["id"] for p in data["results"]], [self.near.id, self.mid.id, self.far.id])
        sims = [p["similarity"] for p in data["results"]]
        self.assertEqual(sims, sorted(sims, reverse=True))

    def test_other_users_private_pins_never_show_even_when_closest(self):
        ids = [p["id"] for p in self.similar(self.query)["results"]]
        self.assertNotIn(self.secret.id, ids)
        self.client.force_authenticate(self.other)              # but its owner sees it
        self.assertEqual(self.similar(self.query)["results"][0]["id"], self.secret.id)

    def test_limit(self):
        self.assertEqual(len(self.similar(self.query, limit=2)["results"]), 2)

    def test_new_vectors_are_picked_up_without_a_restart(self):
        self.similar(self.query)
        newest = create_pin(self.me, create_image(), [])
        PinEmbedding.objects.create(pin=newest, model=vectors.model(), vec=_vec(1, 0.001))
        self.assertEqual(self.similar(self.query)["results"][0]["id"], newest.id)

    def test_vectors_from_another_model_are_ignored(self):
        PinEmbedding.objects.filter(pin=self.near).update(model="some-other-model")
        ids = [p["id"] for p in self.similar(self.query)["results"]]
        self.assertNotIn(self.near.id, ids)


class SimilarFallbackTests(APITestCase):
    def test_pin_without_a_vector_falls_back_to_shared_tags(self):
        me = create_user("me")
        image = create_image()
        a, b = create_tag("a")[0], create_tag("b")[0]
        query = create_pin(me, image, [a.name, b.name])
        both = create_pin(me, image, [a.name, b.name])
        one = create_pin(me, image, [a.name])
        create_pin(me, image, [])
        r = self.client.get(reverse("pin-similar", args=[query.id]))
        self.assertEqual(r.data["by"], "tags")
        self.assertEqual([p["id"] for p in r.data["results"]], [both.id, one.id])


class DeletedPinTests(SimilarByVectorTests):
    def test_deleting_a_pin_removes_its_vector_and_it_never_shows_as_similar(self):
        self.assertEqual(self.similar(self.query)["results"][0]["id"], self.near.id)   # index loaded
        self.client.force_authenticate(self.me)
        r = self.client.delete(reverse("pin-detail", args=[self.near.id]))
        self.assertEqual(r.status_code, 204)
        self.assertFalse(PinEmbedding.objects.filter(pin_id=self.near.id).exists())
        self.assertNotIn(self.near.id, [p["id"] for p in self.similar(self.query)["results"]])


class ScrollPagingTests(APITestCase):
    def test_pages_by_id_so_pins_added_meanwhile_never_repeat(self):
        me = create_user("me")
        pins = [create_pin(me, create_image(), []) for _ in range(5)]
        url = reverse("pin-list")
        first = [p["id"] for p in self.client.get(url, {"ordering": "-id", "limit": 2}).data["results"]]
        for _ in range(3):                                         # new pins land on top while scrolling
            create_pin(me, create_image(), [])
        more = [p["id"] for p in self.client.get(url, {"ordering": "-id", "limit": 2, "id__lt": first[-1]}).data["results"]]
        self.assertEqual(first, [pins[4].id, pins[3].id])
        self.assertEqual(more, [pins[2].id, pins[1].id])


class ShuffleTests(APITestCase):
    def setUp(self):
        me = create_user("me")
        self.ids = sorted(create_pin(me, create_image(), []).id for _ in range(30))

    def page(self, seed, offset, limit=10):
        r = self.client.get(reverse("pin-list"), {"shuffle": seed, "offset": offset, "limit": limit})
        return [p["id"] for p in r.data["results"]]

    def test_a_shuffle_pages_through_every_pin_once_and_is_stable_for_its_seed(self):
        order = self.page(12345, 0) + self.page(12345, 10) + self.page(12345, 20)
        self.assertEqual(sorted(order), self.ids)                     # every pin, no repeats
        self.assertNotEqual(order, self.ids[::-1])                     # not just newest-first
        self.assertEqual(self.page(12345, 0), order[:10])              # same seed, same order

    def test_different_seeds_give_different_orders(self):
        self.assertNotEqual(self.page(1, 0, 30), self.page(2, 0, 30))

    def test_without_shuffle_the_feed_is_newest_first(self):
        r = self.client.get(reverse("pin-list"), {"ordering": "-id", "limit": 30})
        self.assertEqual([p["id"] for p in r.data["results"]], self.ids[::-1])
