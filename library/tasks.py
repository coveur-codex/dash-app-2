import logging
import subprocess

from django.db import connection
from django.db.models import F, Q
from django.utils import timezone
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.jobs import Status

from . import media, omni, speech, wemm
from .models import Analysis, Chapter, Collection, Video
from .scope import tenant_scope

logger = logging.getLogger(__name__)

ACTIVE = ("todo", "doing")
IO_RETRY = RetryStrategy(max_attempts=3, wait=15, exponential_wait=2, retry_exceptions={OSError})
FILE_ERRORS = (OSError, ValueError, subprocess.SubprocessError)


def is_active(job_id):
    return bool(job_id and ProcrastinateJob.objects.filter(pk=job_id, status__in=ACTIVE).exists())


def enqueue_scan(tenant_id, collection, *, previews_only=False, auto_analyze=True, options=None):
    collection = Collection.objects.select_for_update().get(pk=collection.pk)
    if is_active(collection.scan_job_id):
        return False
    task = repair_previews if previews_only else scan
    kwargs = {} if previews_only else {"auto_analyze": auto_analyze, "options": options}
    collection.scan_job_id = task.defer(tenant_id=str(tenant_id), collection_id=str(collection.pk), **kwargs)
    collection.scan_note = "Szenenbilder prüfen" if previews_only else ""
    collection.save(update_fields=["scan_job_id", "scan_note"])
    return True


def job_connection():
    # Workers replace the Django connector with a pool. Enqueue in the same
    # transaction so the next worker can always see the corresponding rows.
    return None if isinstance(app.connector, DjangoConnector) else connection.connection


def enqueue_analysis(tenant_id, video, repeat=False, options=None):
    options = omni.options(options or {})
    video = Video.objects.select_for_update().get(pk=video.pk)
    runs = video.analyses.filter(version=video.version)
    if not video.available or (not repeat and runs.filter(published=True).exists()):
        return False
    if ProcrastinateJob.objects.filter(pk__in=runs.values("job_id"), status__in=ACTIVE).exists():
        return False
    run = Analysis.objects.create(
        video=video, version=video.version, model=options["model"], prompt_version=options["prompt"]
    )
    run.job_id = analyze.configure(
        lock="bellatrix-gpu", lock_mode="mutex", connection=job_connection()
    ).defer(
        tenant_id=str(tenant_id), run_id=str(run.pk)
    )
    run.save(update_fields=["job_id"])
    return True


def index_video(tenant_id, collection, relative):
    path = media.safe_path(media.collection_root(collection), relative)
    if not path.is_file():
        return None
    version, size = media.fingerprint(path)
    with tenant_scope(tenant_id):
        current = Video.objects.filter(collection=collection, relative_path=relative).first()
        if current and current.version == version and current.poster_ms is not None and current.video_info:
            poster_path = media.preview_path(tenant_id, current.pk, version, current.poster_ms)
            if media.reuse_preview(poster_path):
                if not current.available:
                    Video.objects.filter(pk=current.pk).update(available=True)
                return current
        video, _ = Video.objects.update_or_create(
            collection=collection, relative_path=relative, defaults={
                "version": version, "size_bytes": size, "available": True,
                "duration_ms": None, "video_info": {}, "poster_ms": None, "note": "",
            },
        )

    info = {}
    duration = None
    poster = None
    note = ""
    try:
        duration, info = media.probe_video(path)
        position = min(1500, duration // 3) if duration else 0
        media.create_preview(path, media.preview_path(tenant_id, video.pk, version, position), position, info)
        if media.fingerprint(path)[0] == version:
            poster = position
        else:
            note = "Datei wurde beim Import verändert."
    except FILE_ERRORS:
        note = "Metadaten oder Vorschaubild konnten nicht gelesen werden."
    with tenant_scope(tenant_id):
        updated = Video.objects.filter(pk=video.pk, version=version).update(
            duration_ms=duration, video_info=info, poster_ms=poster, note=note,
        )
    return video if updated and poster is not None else None


def queue_imported_video(tenant_id, video, options):
    with tenant_scope(tenant_id):
        return enqueue_analysis(tenant_id, video, options=options)


@app.task(name="library.queue_batch", queue="media")
def queue_batch(tenant_id, ids, options):
    with tenant_scope(tenant_id):
        videos = Video.objects.filter(
            collection__tenant_id=tenant_id, available=True, pk__in=ids
        ).order_by("pk")
        for video in videos:
            enqueue_analysis(tenant_id, video, repeat=True, options=options)


@app.task(name="library.scan", queue="media", retry=IO_RETRY)
def scan(tenant_id, collection_id, auto_analyze=True, options=None):
    with tenant_scope(tenant_id):
        collection = Collection.objects.get(pk=collection_id)
    try:
        root = media.collection_root(collection)
        if not root.is_dir():
            raise OSError("Medienverzeichnis nicht verfügbar.")
        found = set()
        failures = queued = 0
        for relative in media.video_paths(root):
            try:
                video = index_video(tenant_id, collection, relative)
            except (OSError, ValueError):
                video = None
            if video is None:
                failures += 1
            elif auto_analyze:
                queued += queue_imported_video(tenant_id, video, options)
            found.add(relative)
        with tenant_scope(tenant_id):
            present = Video.objects.filter(collection=collection, available=True)
            for video in present.only("id", "relative_path").iterator():
                if video.relative_path not in found:
                    Video.objects.filter(pk=video.pk).update(available=False)
            Collection.objects.filter(pk=collection_id).update(
                scan_note=f"{len(found)} Videos gefunden, {queued} zur Analyse hinzugefügt, {failures} ohne fertige Vorschau."
            )
    except (OSError, ValueError):
        with tenant_scope(tenant_id):
            Collection.objects.filter(pk=collection_id).update(
                scan_note="Das Medienverzeichnis konnte nicht vollständig gelesen werden."
            )
        raise


def active_run(run_id):
    return Analysis.objects.select_related("video__collection").get(pk=run_id)


def publish(tenant_id, run_id, result, rows):
    with tenant_scope(tenant_id):
        run = active_run(run_id)
        video = Video.objects.select_for_update().get(pk=run.video_id)
        if run.finished_at:
            return
        if not video.available or run.version != video.version:
            raise ValueError("Datei wurde während der Analyse verändert.")
        video.analyses.filter(published=True).update(published=False)
        Chapter.objects.bulk_create([Chapter(analysis=run, **row) for row in rows])
        run.payload = result
        run.finished_at = timezone.now()
        run.published = True
        run.note = f"{len(rows)} Kapitel"
        if result.get("transcript", {}).get("failed"):
            run.note += " · Transkription fehlgeschlagen"
        run.save(update_fields=["payload", "finished_at", "published", "note"])
        Video.objects.filter(pk=video.pk, duration_ms__isnull=True).update(
            duration_ms=omni.milliseconds(result["duration"])
        )
        chapter_previews.configure(connection=job_connection()).defer(
            tenant_id=str(tenant_id), run_id=str(run_id)
        )


@app.task(name="library.transcribe", queue="omni_v2", retry=IO_RETRY)
def transcribe_run(tenant_id, run_id):
    with tenant_scope(tenant_id):
        run = Analysis.objects.select_related("video__collection").filter(
            pk=run_id, video__collection__tenant_id=tenant_id, video__available=True,
            version=F("video__version"), finished_at__isnull=False,
        ).first()
        if not run or ((run.payload or {}).get("transcript") or {}).get("segments"):
            return
    source = media.source_path(run.video)
    if media.fingerprint(source)[0] != run.version:
        raise ValueError("Die Quelldatei wurde geändert.")
    with omni.local_source(source) as local:
        transcript = speech.extract(local, logger.info, silent=False)
    if media.fingerprint(source)[0] != run.version:
        raise ValueError("Die Quelldatei wurde geändert.")
    with tenant_scope(tenant_id):
        current = Analysis.objects.select_for_update().get(pk=run_id)
        payload = current.payload or {}
        if (payload.get("transcript") or {}).get("segments"):
            return
        current.payload = {**payload, "transcript": transcript}
        current.note = current.note.removesuffix(" · Transkription fehlgeschlagen")
        if transcript.get("failed"):
            current.note = current.note[:210] + " · Transkription fehlgeschlagen"
        current.save(update_fields=["payload", "note"])


@app.task(name="library.omni", queue="omni_v2", retry=IO_RETRY)
def analyze(tenant_id, run_id):
    with tenant_scope(tenant_id):
        run = active_run(run_id)
        if run.finished_at:
            return

    def progress(note):
        with tenant_scope(tenant_id):
            Analysis.objects.filter(pk=run_id).update(note=note[:250])

    try:
        source = media.source_path(run.video)
        if media.fingerprint(source)[0] != run.version:
            raise ValueError("Quelldatei wurde geändert. Bestand erneut einlesen.")
        with omni.local_source(source) as local:
            result = omni.analyze(local, progress, run.model, run.prompt_version)
            rows = omni.chapters(result)
            if run.prompt_version in (omni.PROMPT_VERSION, "urlaub-schnitt-de-v1"):
                wemm.check_german(rows)
            result["transcript"] = speech.extract(local, progress, result.get("silent_source", False))
        if media.fingerprint(source)[0] != run.version:
            raise ValueError("Datei wurde während der Analyse verändert.")
        publish(tenant_id, run_id, result, rows)
    except Exception as exc:
        # Keep server paths and subprocess diagnostics out of the web interface.
        progress({
            OSError: "Datei vorübergehend nicht verfügbar.",
            TimeoutError: "GPU-Speicher ist weiter belegt.",
            FileNotFoundError: "Quelldatei oder WeMM-Laufzeit fehlt.",
            subprocess.TimeoutExpired: "Zeitlimit der GPU-Analyse erreicht.",
            RuntimeError: "WeMM konnte die Analyse nicht beenden. Worker-Protokoll prüfen.",
            wemm.LanguageError: "WeMM antwortete trotz Korrektur auf Englisch. Bisherige Version bleibt aktiv.",
            ValueError: "Dateiversion, Kontextlimit oder Kapitel prüfen. Details im Worker-Protokoll.",
        }.get(type(exc), "Analyse fehlgeschlagen. Worker-Protokoll prüfen."))
        raise


@app.task(name="library.chapter_previews", queue="media", retry=IO_RETRY)
def chapter_previews(tenant_id, run_id):
    _, failures = ensure_previews(tenant_id, run_id)
    if failures:
        raise OSError(f"{failures} Szenenbilder fehlen für Analyse {run_id}.")


def ensure_previews(tenant_id, run_id):
    with tenant_scope(tenant_id):
        run = Analysis.objects.select_related("video__collection").filter(
            Q(published=True) | Q(finished_at__isnull=False),
            pk=run_id, version=F("video__version"), video__available=True,
            video__collection__tenant_id=tenant_id,
        ).first()
        if run is None:
            return 0, 0
        rows = list(run.chapters.values("id", "start_ms", "end_ms", "preview_ms"))

    created = failures = 0
    source = None
    for chapter in rows:
        position = chapter["preview_ms"]
        if position is None:
            position = (chapter["start_ms"] + chapter["end_ms"]) // 2
        try:
            destination = media.preview_path(tenant_id, run.video_id, run.version, position)
            if not media.reuse_preview(destination):
                if source is None:
                    source = media.source_path(run.video)
                if media.fingerprint(source)[0] != run.version:
                    raise ValueError("Dateiversion stimmt nicht mehr überein.")
                media.create_preview(source, destination, position, run.video.video_info)
                if media.fingerprint(source)[0] != run.version:
                    raise ValueError("Datei während der Extraktion geändert.")
                created += 1
        except FILE_ERRORS as exc:
            logger.warning("Szenenbild fehlgeschlagen: Analyse %s, Kapitel %s, %s ms: %s",
                           run_id, chapter["id"], position, exc)
            failures += 1
            continue
        if chapter["preview_ms"] is None:
            with tenant_scope(tenant_id):
                Chapter.objects.filter(pk=chapter["id"]).update(preview_ms=position)
    return created, failures


@app.task(name="library.repair_previews", queue="media")
def repair_previews(tenant_id, collection_id):
    with tenant_scope(tenant_id):
        runs = list(Analysis.objects.filter(
            video__collection_id=collection_id, video__collection__tenant_id=tenant_id,
            published=True, version=F("video__version"), video__available=True,
        ).values_list("pk", flat=True))
    created = failures = 0
    for run_id in runs:
        count, errors = ensure_previews(tenant_id, run_id)
        created += count
        failures += errors
    with tenant_scope(tenant_id):
        Collection.objects.filter(pk=collection_id, tenant_id=tenant_id).update(
            scan_note=f"Szenenbilder: {created} erstellt, {failures} fehlgeschlagen."
        )


@app.periodic(cron="*/2 * * * *", lock="library-stalled-recovery")
@app.task(name="library.recover_stalled", queue="media")
async def recover_stalled(timestamp):
    manager = app.job_manager
    for queue in ("media", "omni", "omni_v2"):
        for job in await manager.get_stalled_jobs(queue=queue, seconds_since_heartbeat=120):
            if job.attempts < 3 and not job.abort_requested:
                await manager.retry_job(job)
            else:
                await manager.finish_job(job, Status.ABORTED if job.abort_requested else Status.FAILED, delete_job=False)


@app.task(name="library.index_upload", queue="media", retry=IO_RETRY)
def index_upload(tenant_id, collection_id, relative, options=None):
    with tenant_scope(tenant_id):
        collection = Collection.objects.get(pk=collection_id, tenant_id=tenant_id)
    video = index_video(tenant_id, collection, relative)
    if video is None:
        logger.warning("Upload in Bestand %s konnte nicht für die Analyse importiert werden.", collection_id)
        return
    queue_imported_video(tenant_id, video, options)


# Previous releases stored the HDR label but no transfer characteristic.
NEEDS_PROBE = Q(video_info={}) | (
    Q(video_info__range__in=["HDR · PQ", "HDR · HLG", "HDR · DV"]) & ~Q(video_info__has_key="transfer")
)


def refresh_hdr_images(tenant_id, video, source, info):
    with tenant_scope(tenant_id):
        positions = set(Chapter.objects.filter(
            analysis__video=video, analysis__version=video.version,
            analysis__published=True, preview_ms__isnull=False,
        ).values_list("preview_ms", flat=True))
    if video.poster_ms is not None:
        positions.add(video.poster_ms)
    failures = 0
    for position in sorted(positions):
        try:
            destination = media.preview_path(tenant_id, video.pk, video.version, position)
            media.create_preview(source, destination, position, info, refresh=True)
        except FILE_ERRORS as exc:
            logger.warning("HDR-Vorschau für Video %s bei %s ms fehlgeschlagen: %s", video.pk, position, exc)
            failures += 1
    if failures:
        # Keep the old metadata so the next update retries incomplete conversions.
        raise ValueError(f"{failures} HDR-Vorschauen fehlen.")


@app.task(name="library.fill_video_info", queue="media")
def fill_video_info(tenant_id, ids):
    """Upgrade old HDR previews in place without re-running analysis."""
    with tenant_scope(tenant_id):
        videos = list(Video.objects.select_related("collection").filter(
            NEEDS_PROBE, pk__in=ids, collection__tenant_id=tenant_id, available=True,
        ))
    for video in videos:
        try:
            source = media.source_path(video)
            if media.fingerprint(source)[0] != video.version:
                continue
            duration, info = media.probe_video(source)
            if media.supports_tonemap(info):
                refresh_hdr_images(tenant_id, video, source, info)
            if media.fingerprint(source)[0] != video.version:
                continue
        except FILE_ERRORS as exc:
            logger.warning("Metadaten für Video %s nicht verfügbar: %s", video.pk, exc)
            continue
        with tenant_scope(tenant_id):
            Video.objects.filter(NEEDS_PROBE, pk=video.pk, version=video.version).update(
                video_info=info, duration_ms=duration or video.duration_ms,
            )


@app.task(name="library.sdr_copy", queue="media")
def sdr_copy(tenant_id, video_id, version):
    with tenant_scope(tenant_id):
        video = Video.objects.select_related("collection").filter(
            pk=video_id, collection__tenant_id=tenant_id, available=True, version=version,
        ).first()
    if not video or not media.supports_tonemap(video.video_info):
        return
    source = media.source_path(video)
    if media.fingerprint(source)[0] != version:
        raise ValueError("Die Quelldatei wurde geändert.")
    destination = media.sdr_path(tenant_id, video)
    if not destination.is_file():
        media.create_sdr_copy(source, destination, video)
