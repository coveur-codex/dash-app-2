import uuid

from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import models
from django.db.models import Q


class Tenant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=150)


class Membership(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    editor = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "user"], name="one_tenant_membership"),
        ]


class Collection(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE)
    name = models.CharField(max_length=150)
    folder = models.CharField(max_length=1000, unique=True)
    scan_job_id = models.PositiveBigIntegerField(null=True, blank=True)
    scan_note = models.CharField(max_length=250, blank=True)


class Video(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    collection = models.ForeignKey(Collection, on_delete=models.CASCADE)
    relative_path = models.CharField(max_length=1000)
    version = models.CharField(max_length=64)
    size_bytes = models.PositiveBigIntegerField()
    duration_ms = models.PositiveBigIntegerField(null=True)
    video_info = models.JSONField(default=dict)
    sdr_job_id = models.PositiveBigIntegerField(null=True)
    poster_ms = models.PositiveBigIntegerField(null=True)
    stars = models.PositiveSmallIntegerField(null=True)
    available = models.BooleanField(default=True)
    note = models.CharField(max_length=250, blank=True)
    added_at = models.DateTimeField(auto_now_add=True)

    @property
    def duration_label(self):
        if self.duration_ms is None:
            return "–:––"
        minutes, seconds = divmod(self.duration_ms // 1000, 60)
        return f"{minutes:02}:{seconds:02}"

    @property
    def name(self):
        return self.relative_path.rsplit("/", 1)[-1]

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["collection", "relative_path"], name="one_video_per_path"),
            models.CheckConstraint(
                condition=Q(stars__isnull=True) | Q(stars__range=(1, 5)), name="valid_stars"
            ),
        ]


class Analysis(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="analyses")
    version = models.CharField(max_length=64)
    model = models.CharField(max_length=100)
    prompt_version = models.CharField(max_length=100)
    hidden_from_jobs = models.BooleanField(default=False)
    transcript_job_id = models.PositiveBigIntegerField(null=True, blank=True)
    schema_version = models.PositiveSmallIntegerField(default=1)
    job_id = models.PositiveBigIntegerField(null=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)
    published = models.BooleanField(default=False)
    note = models.CharField(max_length=250, blank=True)
    payload = models.JSONField(null=True)

    @property
    def prompt_label(self):
        from .omni import PROMPTS
        if self.prompt_version == "urlaub-schnitt-de-v1":
            return "Urlaub & Schnitt · Deutsch (v1)"
        return PROMPTS.get(self.prompt_version, (self.prompt_version,))[0]

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["video"], condition=Q(published=True), name="one_published_analysis"
            ),
        ]
        indexes = [models.Index(fields=["video", "version", "-created_at"])]


class Chapter(models.Model):
    analysis = models.ForeignKey(Analysis, on_delete=models.CASCADE, related_name="chapters")
    position = models.PositiveIntegerField()
    start_ms = models.PositiveBigIntegerField()
    end_ms = models.PositiveBigIntegerField()
    title = models.CharField(max_length=250)
    description = models.TextField()
    tags = models.JSONField(default=dict)
    search_text = models.TextField()
    preview_ms = models.PositiveBigIntegerField(null=True)

    @property
    def start_time(self):
        minutes, seconds = divmod(self.start_ms // 1000, 60)
        return f"{minutes:02d}:{seconds:02d}"

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["analysis", "position"], name="one_chapter_per_position"),
            models.CheckConstraint(condition=Q(end_ms__gt=models.F("start_ms")), name="chapter_positive_range"),
        ]
        indexes = [
            GinIndex(SearchVector("search_text", config="english"), name="chapter_text_gin"),
            GinIndex(fields=["tags"], name="chapter_tags_gin"),
        ]
