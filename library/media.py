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
         "stream=duration,width,height,color_transfer,color_primaries,color_space:"
         "stream_side_data=side_data_type,dv_bl_signal_compatibility_id:format=duration", "-of", "json", *input_options(path), str(path)],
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
    dovi = next((item for item in stream.get("side_data_list", [])
                 if "DOVI" in item.get("side_data_type", "")), None)
    if dovi:
        # Only use a compatible base layer. Profile 5 is not standard YCbCr.
        compatibility = dovi.get("dv_bl_signal_compatibility_id")
        if compatibility is not None:
            transfer = {1: "smpte2084", 4: "arib-std-b67"}.get(compatibility)
        dynamic_range = "HDR · DV"
    elif transfer in ("smpte2084", "arib-std-b67"):
        dynamic_range = "HDR · PQ" if transfer == "smpte2084" else "HDR · HLG"
    elif transfer in ("bt709", "smpte170m", "bt470bg", "bt470m", "iec61966-2-1", "bt2020-10", "bt2020-12"):
        dynamic_range = "SDR"
    else:
        dynamic_range = "HDR ?"
    info = {"width": stream.get("width"), "height": stream.get("height"), "range": dynamic_range}
    if dynamic_range.startswith("HDR ·"):
        info.update(transfer=transfer, primaries=stream.get("color_primaries"), matrix=stream.get("color_space"))
    return duration, info


def supports_tonemap(info):
    return info.get("transfer") in ("smpte2084", "arib-std-b67")


def display_filter(info, *, playback=False):
    if not supports_tonemap(info):
        if playback:
            raise ValueError("Keine unterstützte HDR-Basisspur.")
        return "scale=640:360:force_original_aspect_ratio=decrease"

    # Downscale at source precision before the expensive floating point conversion.
    # Convert to linear light, map a 1000 nit reference to SDR, then encode for
    # either sRGB JPEG viewers (full-range JPEG matrix) or BT.709 video.
    size = "min(1280\\,iw):min(720\\,ih)" if playback else "640:360"
    matrix = "709" if info.get("matrix") == "bt709" else "2020_ncl"
    primaries = "709" if info.get("primaries") == "bt709" else "2020"
    output = ("zscale=t=709:m=709:r=limited,format=yuv420p" if playback else
              "zscale=t=iec61966-2-1:m=470bg:r=full,format=yuvj420p")
    return (
        f"scale={size}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"zscale=min={matrix}:pin={primaries}:tin={info['transfer']}:t=linear:npl=100,"
        "format=gbrpf32le,zscale=p=709,tonemap=mobius:param=0.3:desat=2:peak=10,"
        + output
    )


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


def create_preview(source, destination, position_ms, info=None, *, refresh=False):
    if not refresh and reuse_preview(destination):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, filename = tempfile.mkstemp(suffix=".jpg", dir=destination.parent)
    os.close(file_descriptor)
    partial = Path(filename)
    try:
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2",
             "-ss", f"{position_ms / 1000:.3f}", *input_options(source), "-i", str(source), "-map", "0:V:0",
             "-an", "-frames:v", "1", "-vf", display_filter(info or {}),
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


def sdr_path(tenant_id, video):
    return safe_path(settings.PREVIEWS_ROOT, str(tenant_id), str(video.pk), video.version, "sdr-v1.mp4")


def create_sdr_copy(source, destination, video):
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(suffix=".mp4", dir=destination.parent)
    os.close(fd)
    partial = Path(filename)
    try:
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", "2", "-filter_threads", "2",
            *input_options(source), "-i", str(source), "-map", "0:V:0", "-map", "0:a:0?",
            "-map_metadata", "-1", "-map_chapters", "-1", "-vf", display_filter(video.video_info, playback=True),
            "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "21",
            "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
            "-c:a", "aac", "-ac", "2", "-b:a", "160k", "-movflags", "+faststart", str(partial),
        ], check=True, capture_output=True, timeout=7200)
        if not partial.stat().st_size or fingerprint(source)[0] != video.version:
            raise ValueError("Leere Kopie oder geänderte Quelldatei.")
        partial.chmod(0o640)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)
