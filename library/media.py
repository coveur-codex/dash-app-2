import hashlib
import json
import math
import os
import stat
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from django.conf import settings

VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".mpg", ".mpeg"}
VIDEO_INPUT_OPTIONS = (
    "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm,avi,mpegts,mpeg,mpegvideo,m4v",
)


def input_options(path):
    root = settings.VIDEOS_ROOT.resolve()
    upload_roots = (root / "_uploads", root / settings.UPLOAD_SUBDIR)
    if any(path.is_relative_to(folder) for folder in upload_roots):
        return VIDEO_INPUT_OPTIONS
    return ()



def relative_path(value):
    path = PurePosixPath(value)
    if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in value or ":" in value:
        raise ValueError("Ein relativer Pfad unter VIDEOS_ROOT ist erforderlich.")
    return path


def safe_path(root, *names):
    root = Path(root).resolve()
    candidate = root.joinpath(*(relative_path(name) for name in names))
    bound = candidate.resolve()
    if bound != candidate or not bound.is_relative_to(root):
        raise ValueError("Datei oder Ordner liegt außerhalb des freigegebenen Pfads.")
    return bound


def collection_root(collection):
    return safe_path(settings.VIDEOS_ROOT, collection.folder)


def source_path(video):
    return safe_path(collection_root(video.collection), video.relative_path)


def file_version(size, mtime_ns):
    # NAS timestamps may have a different sub-millisecond precision over Windows SMB.
    return hashlib.sha256(f"{size}:{mtime_ns // 1_000_000}".encode()).hexdigest()


def fingerprint(path):
    stat = path.stat()
    return file_version(stat.st_size, stat.st_mtime_ns), stat.st_size


def video_paths(root):
    def on_error(error):
        raise error

    for directory, folders, filenames in os.walk(root, onerror=on_error):
        folders[:] = sorted(f for f in folders if not f.startswith("."))
        for filename in sorted(filenames):
            path = Path(directory, filename)
            if not filename.startswith(".") and path.suffix.lower() in VIDEO_EXTENSIONS:
                yield path.relative_to(root).as_posix()


def probe_video(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
         "stream=duration,width,height,color_transfer:stream_side_data=side_data_type:format=duration", "-of", "json", *input_options(path), str(path)],
        capture_output=True, check=True, timeout=30,
    )
    probe = json.loads(result.stdout)
    if not probe.get("streams"):
        raise ValueError("Datei enthält keine Videospur.")
    stream = probe["streams"][0]
    raw = stream.get("duration")
    if raw in (None, "N/A"):
        raw = probe.get("format", {}).get("duration")
    seconds = float(raw) if raw not in (None, "N/A") else 0
    duration = round(seconds * 1000) if math.isfinite(seconds) and seconds > 0 else None
    transfer = stream.get("color_transfer")
    if any("DOVI" in item.get("side_data_type", "") for item in stream.get("side_data_list", [])):
        dynamic_range = "HDR · DV"
    elif transfer in ("smpte2084", "arib-std-b67"):
        dynamic_range = "HDR · PQ" if transfer == "smpte2084" else "HDR · HLG"
    elif transfer in ("bt709", "smpte170m", "bt470bg", "bt470m", "iec61966-2-1", "bt2020-10", "bt2020-12"):
        dynamic_range = "SDR"
    else:
        dynamic_range = "HDR ?"
    return duration, {"width": stream.get("width"), "height": stream.get("height"), "range": dynamic_range}


def preview_path(tenant_id, video_id, version, position_ms):
    return safe_path(
        settings.PREVIEWS_ROOT, str(tenant_id), str(video_id), version, f"{position_ms}.jpg"
    )


def reuse_preview(destination):
    """Repair older owner-only JPEGs before the media worker reuses them."""
    try:
        info = destination.stat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return False
    if os.name == "posix" and not info.st_mode & stat.S_IRGRP:
        destination.chmod(0o640)
    return True


def create_preview(source, destination, position_ms):
    if reuse_preview(destination):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, filename = tempfile.mkstemp(suffix=".jpg", dir=destination.parent)
    os.close(file_descriptor)
    partial = Path(filename)
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2",
             "-ss", f"{position_ms / 1000:.3f}", *input_options(source), "-i", str(source), "-map", "0:V:0",
             "-an", "-frames:v", "1", "-vf", "scale=640:360:force_original_aspect_ratio=decrease",
             "-threads", "1", "-q:v", "4", str(partial)],
            capture_output=True, check=True, timeout=45,
        )
        if partial.stat().st_size == 0:
            raise ValueError("FFmpeg hat kein Vorschaubild ausgegeben.")
        # mkstemp uses 0600. The web service may share only our group.
        if os.name == "posix":
            partial.chmod(0o640)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
