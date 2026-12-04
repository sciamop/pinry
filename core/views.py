import coreapi
import coreschema
from django.contrib.contenttypes.models import ContentType
from django.db.models import Count, ExpressionWrapper, F, IntegerField
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, mixins, routers
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter, OrderingFilter
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.schemas import AutoSchema
from rest_framework.viewsets import GenericViewSet
from taggit.models import Tag, TaggedItem

from core import serializers as api
from core import vectors
from core.models import Image, Pin, Board
from core.permissions import IsOwnerOrReadOnly, OwnerOnlyIfPrivate
from core.serializers import filter_private_pin, filter_private_board


class ImageViewSet(mixins.CreateModelMixin, GenericViewSet):
    queryset = Image.objects.all()
    serializer_class = api.ImageSerializer

    def create(self, request, *args, **kwargs):
        return super(ImageViewSet, self).create(request, *args, **kwargs)


class PinViewSet(viewsets.ModelViewSet):
    serializer_class = api.PinSerializer
    filter_backends = (DjangoFilterBackend, SearchFilter, OrderingFilter)
    # id__lt: infinite scroll asks for "pins older than the last one shown", so pins added (or deleted)
    # at the top while scrolling can't shift the pages and repeat (or skip) pins the way offsets do.
    filter_fields = {"submitter__username": ["exact"], "tags__name": ["exact"], "pins__id": ["exact"],
                     "id": ["lt"]}
    ordering_fields = ('-id', )
    ordering = ('-id', )
    permission_classes = [IsOwnerOrReadOnly("submitter"), OwnerOnlyIfPrivate("submitter")]

    def get_queryset(self):
        query = Pin.objects.all()
        request = self.request
        return filter_private_pin(request, query)

    # ?shuffle=<seed>: a random order that stays fixed for that seed, so offset paging (infinite scroll)
    # neither repeats nor skips. Key = a seeded hash of the id done in SQL: affine, squared (an affine map
    # alone only yields a stride pattern, and for small ids never wraps at all), then affine again; all
    # mod a 31-bit prime so every product fits in 64-bit integers. Ties (squaring is 2-to-1) break by id.
    SHUFFLE_PRIME = 2147483647

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        seed = self.request.query_params.get('shuffle')
        if not seed or not seed.isdigit():
            return queryset
        p = self.SHUFFLE_PRIME
        mix = int(seed) * 2654435761
        a, b, c, d = (mix % (p - 1) + 1, mix * 7919 % p, mix * 104729 % (p - 1) + 1, mix * 31337 % p)
        x = (F('id') * a + b) % p
        key = ExpressionWrapper((((x * x) % p) * c + d) % p, output_field=IntegerField())
        return queryset.annotate(shuffle_key=key).order_by('shuffle_key', 'id')

    @action(
        detail=True,
        methods=['get'],
        url_path='similar',
        schema=AutoSchema(manual_fields=[
            coreapi.Field(
                'limit',
                required=False,
                location='query',
                schema=coreschema.Integer(
                    description='Number of similar pins to return (max 48, default 12).',
                ),
            ),
        ]),
    )
    def similar(self, request, pk=None):
        """
        Returns pins most similar to this one: by CLIP image vector when the pin has one
        (closest first, each with its `similarity`), otherwise by shared tag count.
        Private pins belonging to other users are excluded.
        """
        pin = self.get_object()
        limit = min(int(request.query_params.get('limit', 12)), 48)
        if vectors.has(pin.id):
            allowed = filter_private_pin(request, Pin.objects.all()).values_list('id', flat=True)
            ranked = vectors.ranked(pin.id, allowed, limit)
            by_id = {p.id: p for p in Pin.objects.filter(id__in=[i for i, _ in ranked])}
            data = api.PinSerializer([by_id[i] for i, _ in ranked], many=True, context={'request': request}).data
            for row, (_, sim) in zip(data, ranked):
                row['similarity'] = round(sim, 4)
            return Response({'results': data, 'next': None, 'by': 'vector'})

        tag_ids = list(pin.tags.values_list('id', flat=True))
        if not tag_ids:
            return Response({'results': [], 'next': None, 'by': 'tags'})

        ct = ContentType.objects.get_for_model(Pin)

        similar_pin_ids = list(
            TaggedItem.objects
            .filter(tag_id__in=tag_ids, content_type=ct)
            .exclude(object_id=pin.id)
            .values('object_id')
            .annotate(shared=Count('tag_id'))
            .order_by('-shared')
            .values_list('object_id', flat=True)[:limit]
        )

        pins_qs = filter_private_pin(request, Pin.objects.filter(id__in=similar_pin_ids))
        id_order = {pid: i for i, pid in enumerate(similar_pin_ids)}
        pins_sorted = sorted(pins_qs, key=lambda p: id_order.get(p.id, 999))

        serializer = api.PinSerializer(pins_sorted, many=True, context={'request': request})
        return Response({'results': serializer.data, 'next': None, 'by': 'tags'})


class BoardViewSet(viewsets.ModelViewSet):
    serializer_class = api.BoardSerializer
    filter_backends = (DjangoFilterBackend, OrderingFilter, SearchFilter)
    search_fields = ("name", )
    filter_fields = ("submitter__username", )
    ordering_fields = ('-id', )
    ordering = ('-id', )
    permission_classes = [IsOwnerOrReadOnly("submitter"), OwnerOnlyIfPrivate("submitter")]

    def get_queryset(self):
        return filter_private_board(self.request, Board.objects.all())


class BoardAutoCompleteViewSet(
    mixins.ListModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = api.BoardAutoCompleteSerializer
    filter_backends = (DjangoFilterBackend, OrderingFilter)
    filter_fields = ("submitter__username", )
    ordering_fields = ('-id', )
    ordering = ('-id', )
    pagination_class = None
    permission_classes = [OwnerOnlyIfPrivate("submitter"), ]

    def get_queryset(self):
        return filter_private_board(self.request, Board.objects.all())


class TagAutoCompleteViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    queryset = Tag.objects.all()
    serializer_class = api.TagAutoCompleteSerializer
    pagination_class = None

    @method_decorator(cache_page(60 * 5))
    def list(self, request, *args, **kwargs):
        return super(TagAutoCompleteViewSet, self).list(
            request,
            *args,
            **kwargs
        )


class TagViewSet(viewsets.GenericViewSet):
    from core.permissions import SuperUserOnly
    queryset = Tag.objects.all()
    serializer_class = api.TagAutoCompleteSerializer
    permission_classes = [SuperUserOnly]

    from rest_framework.decorators import action
    from rest_framework.response import Response

    @action(detail=False, methods=['get', 'delete'], url_path='orphans')
    def orphans(self, request):
        from rest_framework.response import Response
        orphans = Tag.objects.filter(taggit_taggeditem_items=None)
        if request.method == 'GET':
            return Response({'count': orphans.count(), 'tags': list(orphans.values_list('name', flat=True))})
        deleted_names = list(orphans.values_list('name', flat=True))
        count = orphans.count()
        orphans.delete()
        return Response({'deleted': count, 'tags': deleted_names})


class PinEmbeddingViewSet(viewsets.ViewSet):
    """
    Staff only: how CLIP vectors for "similar" get in. scripts/embed_pins.py asks which pins have no
    vector (and which model to use), embeds their images on another machine (Pinry has no torch)
    and posts the vectors back.
    """
    permission_classes = [IsAdminUser]

    @action(detail=False, methods=['get'])
    def missing(self, request):
        """{model, dim, pins: [{id, image}]}: every pin without a vector from the server's model."""
        pins = []
        for pin in vectors.missing():
            sized = {t.size: t for t in pin.image.thumbnail_set.all()}
            source = sized.get('standard', pin.image)
            pins.append({'id': pin.id, 'image': request.build_absolute_uri(source.image.url)})
        return Response({'model': vectors.model(), 'dim': vectors.dim(), 'pins': pins})

    def create(self, request):
        """Body {model, vectors: {pin id: base64 float32}}. All or nothing; 400 with `error` if any is bad."""
        try:
            stored, skipped = vectors.store(request.data.get('model'), request.data.get('vectors'))
        except ValueError as e:
            return Response({'error': str(e)}, status=400)
        return Response({'stored': stored, 'skipped_pins': skipped})


drf_router = routers.DefaultRouter()
drf_router.register(r'pins', PinViewSet, basename="pin")
drf_router.register(r'images', ImageViewSet)
drf_router.register(r'boards', BoardViewSet, basename="board")
drf_router.register(r'tags-auto-complete', TagAutoCompleteViewSet)
drf_router.register(r'boards-auto-complete', BoardAutoCompleteViewSet, basename="board")
drf_router.register(r'tags', TagViewSet, basename="tag")
drf_router.register(r'pin-embeddings', PinEmbeddingViewSet, basename="pin-embedding")
