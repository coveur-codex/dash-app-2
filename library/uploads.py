import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_http_methods
from procrastinate.exceptions import ConnectorException

from . import media
from .models import Collection, Membership
from .scope import tenant_scope, user_scope
from .tasks import index_upload


def configured_upload_scope():
    if settings.UPLOAD_SUBDIR == ".":
        return PurePosixPath()
    return media.relative_path(settings.UPLOAD_SUBDIR)


def upload_collections(tenant_id):
    collections = Collection.objects.filter(tenant_id=tenant_id)
    if settings.UPLOADS_ROOT is None:
        return collections.none()
    try:
        scope = configured_upload_scope()
    except ValueError:
        return collections.none()
    if scope.parts:
        folder = scope.as_posix()
        collections = collections.filter(Q(folder=folder) | Q(folder__startswith=f"{folder}/"))
    return collections


def publish_file(staged, destination, name):
    for number in range(1, 1000):
        if number == 1:
            target = destination / name
        else:
            suffix = f" ({number}){name.suffix}"
            stem = name.stem.encode()[:255 - len(suffix.encode())].decode(errors="ignore")
            target = destination / (stem + suffix)
        try:
            # Reserve the name exclusively before atomically replacing our empty file.
            with target.open("xb") as reserved:
                identity = os.fstat(reserved.fileno())
        except FileExistsError:
            continue
        if not os.path.samestat(identity, target.lstat()):
            continue
        try:
            staged.replace(target)
        except OSError:
            if target.exists() and os.path.samestat(identity, target.lstat()):
                target.unlink()
            raise
        return target.name
    raise OSError("Kein freier Dateiname im Bestand.")


def save_video(uploaded, collection):
    name = media.relative_path(uploaded.name)
    if (len(name.parts) != 1 or name.name.startswith(".") or len(name.name.encode()) > 255
            or PureWindowsPath(name.name).is_reserved() or name.suffix.lower() not in media.VIDEO_EXTENSIONS):
        raise ValueError("Bitte eine Videodatei in einem unterstützten Format auswählen.")
    if not uploaded.size:
        raise ValueError("Die Datei ist leer.")

    scope = configured_upload_scope()
    uploads = media.safe_path(settings.VIDEOS_ROOT, *scope.parts)
    if not os.path.samefile(settings.UPLOADS_ROOT, uploads):
        raise OSError("Die Upload-Freigabe passt nicht zum Medienverzeichnis.")

    folder = media.relative_path(collection.folder).relative_to(scope)
    destination = media.safe_path(settings.UPLOADS_ROOT, *folder.parts)
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".upload-", dir=destination) as staging:
        staged = Path(staging) / "video"
        with staged.open("xb") as target:
            for chunk in uploaded.chunks():
                target.write(chunk)
        return publish_file(staged, destination, name)


@csrf_exempt
@login_required
@require_http_methods(["GET", "POST"])
def upload(request, tenant):
    if settings.UPLOADS_ROOT is None:
        raise Http404
    with user_scope(request.user.pk):
        membership = get_object_or_404(
            Membership.objects.select_related("tenant"), user=request.user, tenant__slug=tenant, editor=True
        )
        with tenant_scope(membership.tenant_id):
            collections = list(upload_collections(membership.tenant_id).order_by("name"))
    if not collections:
        raise Http404

    # Apply CSRF after authorization, before parsing multipart data.
    if request.method == "POST":
        return accept_upload(request, membership, collections)
    return show_form(request, membership, collections)


def show_form(request, membership, collections, errors=(), status=200, target_collection=None):
    return render(request, "library/upload.html", {
        "member": membership, "collections": collections, "errors": errors, "tab": "videos",
        "target_collection": target_collection or request.GET.get("bestand"),
    }, status=status)


@csrf_protect
def accept_upload(request, membership, collections):
    chosen = request.POST.get("collection")
    collection = next((item for item in collections if str(item.pk) == chosen), None)
    if collection is None:
        raise Http404
    files = request.FILES.getlist("video")
    if not files:
        return show_form(request, membership, collections, ["Bitte Videos auswählen."], 400, chosen)

    errors = []
    without_job = []
    saved = 0
    error_status = 400
    for uploaded in files:
        try:
            with uploaded:
                relative = save_video(uploaded, collection)
        except ValueError as exc:
            errors.append(f"{uploaded.name} – {exc}")
            continue
        except OSError:
            errors.append(f"{uploaded.name} konnte im Zielordner nicht gespeichert werden.")
            error_status = 503
            continue

        saved += 1
        try:
            index_upload.defer(
                tenant_id=str(membership.tenant_id), collection_id=str(collection.pk), relative=relative
            )
        except (DatabaseError, ConnectorException):
            without_job.append(relative)

    if not saved:
        return show_form(request, membership, collections, errors, error_status, chosen)

    saved_label = "1 Video" if saved == 1 else f"{saved} Videos"
    messages.success(request, f"{saved_label} gespeichert.")
    if without_job:
        messages.warning(request, f"Importauftrag fehlt für {', '.join(without_job)}. Bitte den Bestand unter Aufträge einlesen.")
    for error in errors:
        messages.error(request, error)
    return redirect(reverse("upload", kwargs={"tenant": membership.tenant.slug}, query={
        "bestand": collection.pk,
    }))
