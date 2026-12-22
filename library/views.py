import mimetypes
import re
from uuid import UUID
from functools import wraps
from itertools import batched

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.core.paginator import Paginator
from django.db.models import Exists, F, OuterRef, Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe
from procrastinate.contrib.django.models import ProcrastinateJob

from . import job_queue, media, omni, tasks, wemm
from .models import Analysis, Chapter, Collection, Membership, Video
from .scope import tenant_scope, user_scope
from .uploads import upload_collections

STATUSES = {
    "todo": "Wartet", "doing": "Läuft", "succeeded": "Fertig", "failed": "Fehlgeschlagen",
    "cancelled": "Abgebrochen", "aborted": "Unterbrochen",
}
RANGE_PATTERN = re.compile(r"bytes=(\d{0,19})-(\d{0,19})")


def member_view(view):
    @wraps(view)
    @login_required
    def wrapped(request, tenant, *args, **kwargs):
        with user_scope(request.user.pk):
            membership = get_object_or_404(
                Membership.objects.select_related("tenant"), user=request.user, tenant__slug=tenant
            )
            with tenant_scope(membership.tenant_id):
                return view(request, membership, *args, **kwargs)
    return wrapped


def editor(membership):
    if not membership.editor:
        raise Http404


def current_chapters(tenant_id):
    return Chapter.objects.filter(
        analysis__published=True, analysis__version=F("analysis__video__version"),
        analysis__video__available=True, analysis__video__collection__tenant_id=tenant_id,
    )


def page(request, values):
    pagination = Paginator(values, 24).get_page(request.GET.get("seite"))
    filters = request.GET.copy()
    filters.pop("seite", None)
    return {"page": pagination, "query_string": filters.urlencode()}


@login_required
@require_safe
def home(request):
    with user_scope(request.user.pk):
        memberships = list(Membership.objects.filter(user=request.user).select_related("tenant"))
    if len(memberships) == 1:
        return redirect("library", tenant=memberships[0].tenant.slug)
    return render(request, "library/home.html", {"memberships": memberships})


@member_view
@require_safe
def library(request, membership):
    videos, collections, selection, query, stars = filtered_videos(membership, request.GET)
    runs = Analysis.objects.filter(video_id=OuterRef("pk"), version=OuterRef("version"))
    active = ProcrastinateJob.objects.filter(status__in=tasks.ACTIVE)
    videos = videos.annotate(
        analyzed=Exists(runs.filter(published=True)),
        pending=Exists(runs.filter(job_id__in=active.values("pk"))),
    )
    return render(request, "library/library.html", {
        "member": membership, "collections": collections, "collection": selection, "query": query,
        "stars": stars, "tab": "videos", **page(request, videos),
        "show_upload": membership.editor and upload_collections(membership.tenant_id).exists(),
    })


def filtered_videos(membership, params):
    query = params.get("q", "").strip()[:250]
    collection_id = params.get("bestand")
    stars = params.get("sterne")
    collections = Collection.objects.filter(tenant_id=membership.tenant_id).order_by("name")
    videos = Video.objects.filter(available=True, collection__tenant_id=membership.tenant_id).select_related("collection").order_by("-added_at", "id")
    selection = None
    if collection_id:
        try:
            selection = get_object_or_404(collections, pk=UUID(collection_id))
        except (ValueError, TypeError):
            raise Http404 from None
        videos = videos.filter(collection=selection)
    if query:
        videos = videos.filter(relative_path__icontains=query)
    if stars == "ohne":
        videos = videos.filter(stars__isnull=True)
    if stars and stars in "12345" and len(stars) == 1:
        videos = videos.filter(stars=int(stars))
    return videos, collections, selection, query, stars


@member_view
@require_safe
def scene_search(request, membership):
    query = request.GET.get("q", "").strip()[:250]
    tag = request.GET.get("tag", "").strip().casefold()[:120]
    group = request.GET.get("gruppe", "")
    scenes = current_chapters(membership.tenant_id).select_related("analysis__video")
    if query:
        vector = SearchVector("search_text", config="english")
        terms = SearchQuery(query, config="english", search_type="websearch")
        german = SearchVector("search_text", config="german")
        de_terms = SearchQuery(query, config="german", search_type="websearch")
        scenes = scenes.annotate(
            document=vector, german=german, rank=SearchRank(vector, terms) + SearchRank(german, de_terms)
        ).filter(Q(document=terms) | Q(german=de_terms))
        scenes = scenes.order_by("-rank", "-analysis__finished_at", "id")
    else:
        scenes = scenes.order_by("-analysis__finished_at", "position", "id")
    if tag:
        groups = [group] if group in wemm.FIELDS else wemm.FIELDS
        matches = Q()
        for category in groups:
            matches |= Q(tags__contains={category: [tag]})
        scenes = scenes.filter(matches)
    return render(request, "library/scenes.html", {
        "member": membership, "query": query, "tag": tag, "group": group,
        "tab": "scenes", **page(request, scenes),
    })


def analysis_versions(video):
    return video.analyses.filter(
        Q(finished_at__isnull=False) | Q(published=True), version=video.version,
    ).defer("payload").order_by("-created_at", "-pk")


def analysis_panel(run):
    # Avoid loading the raw model output for every entry in the history.
    transcript, prompt, elapsed = Analysis.objects.filter(pk=run.pk).values_list(
        "payload__transcript", "payload__prompt", "payload__total_seconds",
    ).get()
    return {
        "transcript_pending": tasks.is_active(run.transcript_job_id),
        "run": run, "transcript": transcript, "prompt": prompt, "elapsed": elapsed,
        "chapters": list(run.chapters.order_by("position")),
    }


@member_view
@require_POST
def start_transcript(request, membership, video_id, run_id):
    editor(membership)
    video = get_object_or_404(Video, pk=video_id, available=True, collection__tenant_id=membership.tenant_id)
    run = get_object_or_404(analysis_versions(video).select_for_update(), pk=run_id, finished_at__isnull=False)
    transcript = (run.payload or {}).get("transcript") or {}
    if not (transcript.get("segments") or transcript.get("silent") or tasks.is_active(run.transcript_job_id)):
        run.transcript_job_id = tasks.transcribe_run.defer(tenant_id=str(membership.tenant_id), run_id=str(run.pk))
        run.save(update_fields=["transcript_job_id"])
    return redirect(reverse("video", args=[membership.tenant.slug, video.pk], query={"analyse": str(run.pk)}))


@member_view
@require_POST
def activate_analysis(request, membership, video_id, run_id):
    editor(membership)
    # Serialize with publish() and keep the change in the tenant transaction.
    video = get_object_or_404(
        Video.objects.select_for_update(), pk=video_id, available=True,
        collection__tenant_id=membership.tenant_id,
    )
    run = get_object_or_404(analysis_versions(video), pk=run_id)
    if not run.published:
        video.analyses.filter(published=True).update(published=False)
        run.published = True
        run.save(update_fields=["published"])
        if run.chapters.filter(preview_ms__isnull=True).exists():
            tasks.chapter_previews.defer(tenant_id=str(membership.tenant_id), run_id=str(run.pk))
        messages.success(request, "Die ausgewählte Version ist jetzt in der Videothek und der Szenensuche aktiv.")
    return redirect("video", tenant=membership.tenant.slug, video_id=video.pk)


@member_view
@require_safe
def video_detail(request, membership, video_id):
    video = get_object_or_404(Video.objects.select_related("collection"), pk=video_id, collection__tenant_id=membership.tenant_id, available=True)
    versions = list(analysis_versions(video))
    by_id = {str(run.pk): run for run in versions}
    active = next((run for run in versions if run.published), None)
    try:
        primary = by_id[request.GET["analyse"]] if request.GET.get("analyse") else active
        secondary = by_id[request.GET["vergleich"]] if request.GET.get("vergleich") else None
    except KeyError:
        raise Http404 from None
    if secondary == primary:
        secondary = None
    panels = [analysis_panel(run) for run in (primary, secondary) if run]
    chapter_id = request.GET.get("kapitel", "")
    selected = next((chapter for panel in panels for chapter in panel["chapters"]
                     if str(chapter.pk) == chapter_id), None)
    latest = video.analyses.defer("payload").filter(version=video.version).order_by("-created_at").first()
    status = None
    if latest and latest.job_id:
        status = ProcrastinateJob.objects.filter(pk=latest.job_id).values_list("status", flat=True).first()
    can_map = media.supports_tonemap(video.video_info)
    ready = can_map and media.sdr_path(membership.tenant_id, video).is_file()
    return render(request, "library/video.html", {
        "can_map": can_map, "sdr_ready": ready,
        "sdr_pending": can_map and not ready and tasks.is_active(video.sdr_job_id),
        "play_sdr": ready and request.GET.get("farbe") == "sdr",
        "versions": versions, "primary": primary, "secondary": secondary, "panels": panels,
        "member": membership, "video": video, "selected": selected,
        "start": f"{selected.start_ms / 1000:.3f}" if selected else "",
        "latest": latest, "status": STATUSES.get(status), "pending": status in tasks.ACTIVE,
        "tab": "videos",
    })


@member_view
@require_safe
def job_list(request, membership):
    collections = list(Collection.objects.filter(tenant_id=membership.tenant_id).order_by("name"))
    active = job_queue.active_jobs(membership.tenant_id)
    waiting = active.filter(status="todo")
    pagination = page(request, active.order_by("-status", "pk"))
    job_queue.describe(list(pagination["page"]), membership.tenant_id, collections)
    runs = list(Analysis.objects.defer("payload").filter(
        video__collection__tenant_id=membership.tenant_id, hidden_from_jobs=False,
    ).exclude(job_id__in=active.values("pk")).select_related("video").order_by("-created_at")[:100])
    ids = {run.job_id for run in runs if run.job_id}
    ids.update(collection.scan_job_id for collection in collections if collection.scan_job_id)
    statuses = dict(ProcrastinateJob.objects.filter(pk__in=ids).values_list("id", "status"))
    return render(request, "library/jobs.html", {
        "member": membership, "tab": "jobs", **pagination, "waiting_count": waiting.count(),
        "collections": [(item, STATUSES.get(statuses.get(item.scan_job_id))) for item in collections],
        "runs": [(item, STATUSES.get(statuses.get(item.job_id), "Übernommen")) for item in runs],
    })


@member_view
@require_POST
def remove_job(request, membership, job_id):
    editor(membership)
    if not 0 < job_id < 2**63:
        raise Http404
    count = job_queue.remove_waiting(membership.tenant_id, job_id=job_id)
    messages.info(request, "Auftrag gelöscht." if count else "Dieser Auftrag wartet nicht mehr.")
    return redirect("jobs", tenant=membership.tenant.slug)


@member_view
@require_POST
def clear_jobs(request, membership):
    editor(membership)
    if request.POST.get("confirm") != "yes":
        waiting = job_queue.active_jobs(membership.tenant_id).filter(status="todo")
        through = waiting.order_by("-pk").values_list("pk", flat=True).first()
        if through is None:
            messages.info(request, "Keine wartenden Aufträge.")
            return redirect("jobs", tenant=membership.tenant.slug)
        groups = job_queue.summary(waiting.filter(pk__lte=through))
        return render(request, "library/clear_jobs.html", {
            "member": membership, "tab": "jobs", "through": through,
            "groups": groups, "total": sum(count for _, count in groups),
        })
    try:
        through = int(request.POST.get("through", ""))
        if not 0 < through < 2**63:
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest("Ungültige Auftragsauswahl.")
    count = job_queue.remove_waiting(membership.tenant_id, through=through)
    messages.success(request, f"Wartende Aufträge gelöscht: {count}.")
    return redirect("jobs", tenant=membership.tenant.slug)


@member_view
@require_POST
def hide_job(request, membership, run_id):
    editor(membership)
    run = get_object_or_404(Analysis, pk=run_id, video__collection__tenant_id=membership.tenant_id)
    if not tasks.is_active(run.job_id):
        run.hidden_from_jobs = True
        run.save(update_fields=["hidden_from_jobs"])
        messages.info(request, "Eintrag aus dem Verlauf entfernt. Gespeicherte Ergebnisse bleiben erhalten.")
    return redirect("jobs", tenant=membership.tenant.slug)


@member_view
@require_POST
def start_scan(request, membership, collection_id):
    editor(membership)
    collection = get_object_or_404(Collection, pk=collection_id, tenant_id=membership.tenant_id)
    tasks.enqueue_scan(
        membership.tenant_id, collection, previews_only=request.POST.get("action") == "previews",
        auto_analyze="skip_analysis" not in request.POST, options=omni.options(request.POST),
    )
    return redirect("jobs", tenant=membership.tenant.slug)


@member_view
@require_POST
def start_sdr(request, membership, video_id):
    editor(membership)
    video = get_object_or_404(
        Video.objects.select_for_update(), pk=video_id, collection__tenant_id=membership.tenant_id, available=True
    )
    if not media.supports_tonemap(video.video_info):
        return HttpResponseBadRequest("Keine unterstützte HDR-Basisspur.")
    if not media.sdr_path(membership.tenant_id, video).is_file() and not tasks.is_active(video.sdr_job_id):
        video.sdr_job_id = tasks.sdr_copy.defer(
            tenant_id=str(membership.tenant_id), video_id=str(video.pk), version=video.version,
        )
        video.save(update_fields=["sdr_job_id"])
    return redirect("video", tenant=membership.tenant.slug, video_id=video.pk)


@member_view
@require_POST
def start_analysis(request, membership, video_id):
    editor(membership)
    video = get_object_or_404(Video, pk=video_id, collection__tenant_id=membership.tenant_id, available=True)
    tasks.enqueue_analysis(membership.tenant_id, video, repeat=True, options=omni.options(request.POST))
    return redirect("video", tenant=membership.tenant.slug, video_id=video.pk)


@member_view
@require_POST
def bulk_analysis(request, membership):
    editor(membership)
    options = omni.options(request.POST)
    if request.POST.get("scope") == "all":
        videos = filtered_videos(membership, request.POST)[0]
        ids = videos.order_by("pk").values_list("pk", flat=True)
        count = 0
        for batch in batched(ids.iterator(), 200):
            count += len(batch)
            tasks.queue_batch.defer(tenant_id=str(membership.tenant_id), ids=list(map(str, batch)), options=options)
        messages.info(request, f"Der Medien-Worker prüft {count} Videos und reiht sie zur Analyse ein. "
                               "Laufende und wartende Aufträge bleiben unverändert.")
        return redirect("jobs", tenant=membership.tenant.slug)
    ids = request.POST.getlist("videos")
    try:
        selected = {UUID(value) for value in ids}
    except ValueError:
        return HttpResponseBadRequest("Ungültige Videoauswahl.")
    if not ids or len(ids) > 24:
        return HttpResponseBadRequest("Bitte bis zu 24 Videos auswählen.")
    videos = list(Video.objects.filter(
        pk__in=selected, available=True, collection__tenant_id=membership.tenant_id
    ).order_by("id"))
    if len(videos) != len(selected):
        raise Http404
    for video in videos:
        tasks.enqueue_analysis(membership.tenant_id, video, repeat=True, options=options)
    return redirect("jobs", tenant=membership.tenant.slug)


@member_view
@require_POST
def rate(request, membership, video_id):
    editor(membership)
    raw = request.POST.get("sterne", "")
    if len(raw) != 1 or raw not in "012345":
        return HttpResponseBadRequest("Ungültige Bewertung.")
    video = get_object_or_404(Video, pk=video_id, collection__tenant_id=membership.tenant_id, available=True)
    Video.objects.filter(pk=video.pk).update(stars=int(raw) or None)
    return redirect("video", tenant=membership.tenant.slug, video_id=video.pk)


def jpeg(path):
    try:
        response = FileResponse(path.open("rb"), content_type="image/jpeg")
    except OSError:
        raise Http404 from None
    response["Cache-Control"] = "private, no-store"
    return response


@member_view
@require_safe
def poster(request, membership, video_id, version):
    video = get_object_or_404(Video, pk=video_id, collection__tenant_id=membership.tenant_id, available=True, version=version)
    if video.poster_ms is None:
        raise Http404
    return jpeg(media.preview_path(membership.tenant_id, video.pk, video.version, video.poster_ms))


@member_view
@require_safe
def scene_preview(request, membership, chapter_id):
    chapter = get_object_or_404(
        Chapter.objects.select_related("analysis").filter(
            Q(analysis__published=True) | Q(analysis__finished_at__isnull=False),
            analysis__version=F("analysis__video__version"), analysis__video__available=True,
            analysis__video__collection__tenant_id=membership.tenant_id,
        ), pk=chapter_id,
    )
    if chapter.preview_ms is None:
        raise Http404
    run = chapter.analysis
    return jpeg(media.preview_path(membership.tenant_id, run.video_id, run.version, chapter.preview_ms))


class VideoBytes:
    def __init__(self, path, start, length):
        self.file = path.open("rb")
        self.file.seek(start)
        self.remaining = length

    def __iter__(self):
        while self.remaining > 0:
            chunk = self.file.read(min(self.remaining, 256 * 1024))
            if not chunk:
                break
            self.remaining -= len(chunk)
            yield chunk

    def close(self):
        self.file.close()


def byte_range(header, size):
    match = RANGE_PATTERN.fullmatch(header)
    if not match or not size:
        return None
    first, last = match.groups()
    if not first:
        if not last or not int(last):
            return None
        return max(0, size - int(last)), size - 1
    start, end = int(first), min(size - 1, int(last)) if last else size - 1
    return (start, end) if start <= end else None


@member_view
@require_safe
def stream(request, membership, video_id):
    video = get_object_or_404(Video.objects.select_related("collection"), pk=video_id, collection__tenant_id=membership.tenant_id, available=True)
    try:
        source = media.source_path(video)
        version, size = media.fingerprint(source)
    except (OSError, ValueError):
        raise Http404 from None
    if version != video.version or not source.is_file():
        raise Http404
    if request.GET.get("farbe") == "sdr":
        if not media.supports_tonemap(video.video_info):
            raise Http404
        source = media.sdr_path(membership.tenant_id, video)
        try:
            size = source.stat().st_size
        except OSError:
            raise Http404 from None
    content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
    requested = request.headers.get("Range")
    if requested:
        interval = byte_range(requested, size)
        if interval is None:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            return response
        start, end = interval
    else:
        start, end = 0, size - 1
    length = end - start + 1
    status = 206 if requested else 200
    try:
        if request.method == "HEAD":
            response = HttpResponse(status=status, content_type=content_type)
        else:
            body = VideoBytes(source, start, length)
            response = StreamingHttpResponse(body, status=status, content_type=content_type)
    except OSError:
        raise Http404 from None
    response["Content-Length"] = str(length)
    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = "private, no-store"
    if requested:
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
    return response
