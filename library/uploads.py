import ctypes
import errno
import logging
import os
from pathlib import PurePosixPath, PureWindowsPath
from uuid import uuid4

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

from . import media, omni
from .models import Collection, Membership
from .scope import tenant_scope, user_scope
from .tasks import index_upload

logger = logging.getLogger(__name__)

AT_FDCWD = -100
RENAME_NOREPLACE = 1
renameat2 = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None) if os.name == "posix" else None
if renameat2 is not None:
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int


class UploadStorageError(OSError):
    pass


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


def move_without_overwrite(source, target):
    if os.name == "nt":
        source.rename(target)
        return
    if renameat2 is not None:
        if renameat2(AT_FDCWD, os.fsencode(source), AT_FDCWD, os.fsencode(target), RENAME_NOREPLACE) == 0:
            return
        error = ctypes.get_errno()
        if error not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(error, os.strerror(error), str(target))
    os.link(source, target)


def publish_file(staged, destination, name):
    for number in range(1, 1000):
        if number == 1:
            target = destination / name
        else:
            suffix = f" ({number}){name.suffix}"
            stem = name.stem.encode()[:255 - len(suffix.encode())].decode(errors="ignore")
            target = destination / (stem + suffix)
        try:
            move_without_overwrite(staged, target)
        except FileExistsError:
            continue
        return target.name
    raise UploadStorageError("Im Bestand ist kein passender Dateiname mehr frei.")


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
        raise UploadStorageError("Die Docker-Schreibfreigabe passt nicht zu VIDEO_DIR und UPLOAD_SUBDIR.")

    folder = media.relative_path(collection.folder).relative_to(scope)
    destination = media.safe_path(settings.UPLOADS_ROOT, *folder.parts)
    destination.mkdir(parents=True, exist_ok=True)
    staged = destination / f".dash2-upload-{uuid4().hex}"
    target = staged.open("xb")
    try:
        with target:
            for chunk in uploaded.chunks():
                target.write(chunk)
        return publish_file(staged, destination, name)
    finally:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            logger.warning("Temporäre NAS-Upload-Datei konnte nicht entfernt werden: %s", staged, exc_info=True)


def storage_error_message(error):
    if isinstance(error, UploadStorageError):
        return str(error)
    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return "Der Web-Container hat keine Schreibrechte im NAS-Zielordner. Prüfe den Mount und die Rechte für UID 10001."
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return "Auf der NAS-Freigabe ist der Speicherplatz oder das Kontingent erschöpft."
    if error.errno == errno.EFBIG:
        return "Das Dateisystem am Ziel begrenzt die Dateigröße."
    if error.errno in (errno.ENOENT, errno.ENOTDIR, errno.ESTALE, errno.ENOTCONN):
        return "Der NAS-Zielordner ist nicht erreichbar. Prüfe die Upload-Freigabe."
    if error.errno in (errno.EOPNOTSUPP, errno.EXDEV):
        return "Die NAS-Freigabe unterstützt das sichere Speichern unter einem freien Dateinamen nicht."
    return "Das NAS hat das Speichern abgelehnt. Details stehen im Web-Container-Protokoll."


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
        try:
            return accept_upload(request, membership, collections)
        except OSError as exc:
            logger.warning("Upload-Anfrage konnte nicht verarbeitet werden: %s", exc, exc_info=True)
            error = "Der Web-Container konnte die Upload-Daten nicht zwischenspeichern. Prüfe den freien Platz unter /tmp."
            return show_form(request, membership, collections, [error], 503)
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
    options = omni.options(request.POST)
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
        except OSError as exc:
            logger.warning("Upload in Bestand %s (%s) fehlgeschlagen: %s", collection.pk, collection.folder, exc, exc_info=True)
            errors.append(f"{uploaded.name} – {storage_error_message(exc)}")
            error_status = 503
            continue

        saved += 1
        try:
            index_upload.defer(
                tenant_id=str(membership.tenant_id), collection_id=str(collection.pk), relative=relative, options=options
            )
        except (DatabaseError, ConnectorException):
            without_job.append(relative)

    if not saved:
        return show_form(request, membership, collections, errors, error_status, chosen)

    saved_label = "1 Video" if saved == 1 else f"{saved} Videos"
    messages.success(request, f"{saved_label} gespeichert.")
    if without_job:
        messages.warning(request, f"Importauftrag fehlt für {', '.join(without_job)}. Bitte den Bestand unter Aufträge mit automatischer Szenenanalyse einlesen.")
    for error in errors:
        messages.error(request, error)
    return redirect(reverse("upload", kwargs={"tenant": membership.tenant.slug}, query={
        "bestand": collection.pk,
    }))
