import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, HttpResponse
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
    if not 0 < uploaded.size <= settings.MAX_UPLOAD_BYTES:
        raise ValueError("Die Datei ist leer oder überschreitet das Größenlimit.")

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

    # Apply CSRF after authorization and size checks, before parsing multipart data.
    if request.method == "POST":
        try:
            length = int(request.META.get("CONTENT_LENGTH") or "0")
        except ValueError:
            return HttpResponse("Ungültige Upload-Größe.", status=400)
        if length <= 0:
            return HttpResponse("Die Upload-Größe fehlt.", status=411)
        if length > settings.MAX_UPLOAD_BYTES + 1024**2:
            return show_form(request, membership, collections, "Das Video ist zu groß.", status=413)
        return accept_upload(request, membership, collections)
    return show_form(request, membership, collections)


def show_form(request, membership, collections, error=None, status=200):
    return render(request, "library/upload.html", {
        "member": membership, "collections": collections, "max_bytes": settings.MAX_UPLOAD_BYTES,
        "error": error, "tab": "videos", "received": request.GET.get("gespeichert") == "1",
        "target_collection": request.GET.get("bestand"),
    }, status=status)


@csrf_protect
def accept_upload(request, membership, collections):
    chosen = request.POST.get("collection")
    collection = next((item for item in collections if str(item.pk) == chosen), None)
    if collection is None:
        raise Http404
    files = request.FILES.getlist("video")
    if len(files) != 1:
        return show_form(request, membership, collections, "Bitte ein Video auswählen.", status=400)
    try:
        relative = save_video(files[0], collection)
    except ValueError as exc:
        return show_form(request, membership, collections, str(exc), status=400)
    except OSError:
        return show_form(request, membership, collections, "Der Upload-Ordner ist nicht beschreibbar.", status=503)

    try:
        index_upload.defer(
            tenant_id=str(membership.tenant_id), collection_id=str(collection.pk), relative=relative
        )
    except (DatabaseError, ConnectorException):
        return show_form(
            request, membership, collections,
            "Das Video ist gespeichert. Bitte den Bestand unter Aufträge einlesen.", status=503,
        )
    return redirect(reverse("upload", kwargs={"tenant": membership.tenant.slug}, query={
        "gespeichert": "1", "bestand": collection.pk,
    }))
