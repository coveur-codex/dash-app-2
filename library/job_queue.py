"""Tenant-scoped management of jobs submitted by the library."""
from pathlib import PurePosixPath

from django.db.models import Count
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from .models import Analysis, Collection, Video

LABELS = {
    "library.omni": "Videoanalyse",
    "library.queue_batch": "Sammelauftrag für Videoanalysen",
    "library.transcribe": "Sprachtranskript",
    "library.scan": "Ordnerimport",
    "library.index_upload": "Upload importieren",
    "library.chapter_previews": "Szenenbilder",
    "library.repair_previews": "Szenenbilder ergänzen",
    "library.fill_video_info": "Videometadaten ergänzen",
    "library.sdr_copy": "SDR-Vorschau",
}


def active_jobs(tenant_id):
    # Procrastinate is shared by all tenants and also runs system maintenance.
    return ProcrastinateJob.objects.filter(
        task_name__in=LABELS, args__tenant_id=str(tenant_id), status__in=("todo", "doing"),
    )


def summary(waiting):
    counts = waiting.values("task_name").annotate(total=Count("id")).order_by("task_name")
    return [(LABELS[item["task_name"]], item["total"]) for item in counts]


def describe(jobs, tenant_id, collections):
    folders = {str(item.pk): item.name for item in collections}
    runs = {str(run.pk): run for run in Analysis.objects.filter(
        video__collection__tenant_id=tenant_id,
        pk__in=[job.args["run_id"] for job in jobs if "run_id" in job.args],
    ).select_related("video").defer("payload")}
    videos = {str(video.pk): video for video in Video.objects.filter(
        collection__tenant_id=tenant_id,
        pk__in=[job.args["video_id"] for job in jobs if "video_id" in job.args],
    )}
    for job in jobs:
        args = job.args
        job.label = LABELS[job.task_name]
        job.run = runs.get(args.get("run_id"))
        job.video = job.run.video if job.run else videos.get(args.get("video_id"))
        if "relative" in args:
            job.detail = PurePosixPath(args["relative"]).name
        elif "ids" in args:
            job.detail = f"{len(args['ids'])} Videos"
        else:
            job.detail = folders.get(args.get("collection_id"), "")


def remove_waiting(tenant_id, *, job_id=None, through=None):
    """Called within tenant_scope's transaction. Never request a running task to abort."""
    waiting = active_jobs(tenant_id).filter(status="todo")
    if job_id is not None:
        waiting = waiting.filter(pk=job_id)
    elif through is not None:
        waiting = waiting.filter(pk__lte=through)
    else:
        raise ValueError("Keine Aufträge ausgewählt.")
    ids = waiting.order_by("pk").values_list("pk", flat=True)
    # The queue's atomic status check handles workers claiming jobs after selection.
    removed = [pk for pk in ids if app.job_manager.cancel_job_by_id(pk, delete_job=True)]
    if not removed:
        return 0
    runs = Analysis.objects.filter(video__collection__tenant_id=tenant_id)
    runs.filter(job_id__in=removed, finished_at=None, published=False, payload__isnull=True, chapters__isnull=True).delete()
    runs.filter(transcript_job_id__in=removed).update(transcript_job_id=None)
    Video.objects.filter(collection__tenant_id=tenant_id, sdr_job_id__in=removed).update(sdr_job_id=None)
    Collection.objects.filter(tenant_id=tenant_id, scan_job_id__in=removed).update(scan_job_id=None, scan_note="")
    return len(removed)
