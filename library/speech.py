"""Local speech processing on Bellatrix. No audio is sent to a service."""
import logging
import os
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from .media import VIDEO_INPUT_OPTIONS

logger = logging.getLogger(__name__)
RATE = 16000


@lru_cache(maxsize=1)
def recognizer():
    from faster_whisper import WhisperModel

    return WhisperModel(os.getenv("ASR_MODEL") or "small", device="cpu", compute_type="int8")


def read_audio(source):
    import numpy as np

    # Decode the entire first audio track, preserving gaps on the playback timeline.
    result = subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", *VIDEO_INPUT_OPTIONS, "-i", str(source),
        "-map", "0:a:0", "-af", "aresample=async=1:first_pts=0",
        "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-",
    ], check=True, capture_output=True, timeout=600)
    if not result.stdout:
        raise ValueError("Leere Tonspur")
    return np.frombuffer(result.stdout, dtype="<f4")


@lru_cache(maxsize=1)
def speaker_pipeline(folder):
    os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "0")
    from pyannote.audio import Pipeline

    return Pipeline.from_pretrained(Path(folder).resolve(strict=True))


def assign_speakers(rows, turns):
    labels = {}
    intervals = []
    for span, label in turns:
        name = labels.setdefault(label, f"Sprecher {len(labels) + 1}")
        intervals.append((round(span.start * 1000), round(span.end * 1000), name))
    for row in rows:
        overlaps = {}
        for start, end, label in intervals:
            overlap = min(row["end_ms"], end) - max(row["start_ms"], start)
            if overlap > 0:
                overlaps[label] = overlaps.get(label, 0) + overlap
        if overlaps:
            row["speaker"] = max(overlaps, key=overlaps.get)


class SpeechError(RuntimeError):
    """A message safe to display in the library."""


def transcribe(source, progress):
    progress("Transkribiere die vollständige Tonspur")
    try:
        audio = read_audio(source)
    except FileNotFoundError as exc:
        raise SpeechError("FFmpeg fehlt im Suchpfad von Bellatrix.") from exc
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SpeechError("FFmpeg konnte die erste Tonspur nicht lesen. Tonspur und Dateizugriff prüfen.") from exc
    try:
        model = recognizer()
    except ImportError as exc:
        raise SpeechError("Whisper fehlt oder kann nicht geladen werden. requirements-worker.txt auf Bellatrix installieren.") from exc
    except Exception as exc:
        raise SpeechError("Whisper-Modell nicht verfügbar. Auf Bellatrix ASR_MODEL oder den Modell-Download prüfen.") from exc
    segments, info = model.transcribe(
        audio, task="transcribe", multilingual=True, vad_filter=True,
        word_timestamps=True, condition_on_previous_text=False,
        vad_parameters={"threshold": 0.35, "min_speech_duration_ms": 100},
    )
    rows = []
    for segment in segments:
        text = segment.text.strip()
        if not text or segment.end <= segment.start:
            continue
        clip = audio[round(segment.start * RATE):round(segment.end * RATE)]
        language = info.language
        if len(clip) >= RATE:
            try:
                detected, confidence, _ = model.detect_language(audio=clip)
                if confidence >= 0.5:
                    language = detected
            except Exception:
                # Language refinement must never discard an otherwise valid transcript.
                logger.warning("Sprachbestimmung der Passage fehlgeschlagen", exc_info=True)
        rows.append({
            "start_ms": round(segment.start * 1000), "end_ms": round(segment.end * 1000),
            "language": language, "text": text,
        })

    transcript = {"segments": rows, "model": os.getenv("ASR_MODEL", "small")}
    folder = os.getenv("DIARIZATION_MODEL")
    if folder and rows:
        progress("Unterscheide Sprecher")
        try:
            import torch

            result = speaker_pipeline(folder)({
                "waveform": torch.from_numpy(audio.copy()).unsqueeze(0), "sample_rate": RATE,
            })
            assign_speakers(rows, result.exclusive_speaker_diarization)
        except Exception:
            logger.exception("Sprecherzuordnung fehlgeschlagen")
            transcript["speaker_error"] = True
    return transcript


def extract(source, progress, silent):
    if silent:
        return {"silent": True}
    try:
        return transcribe(source, progress)
    except SpeechError as exc:
        logger.exception("Spracherkennung fehlgeschlagen")
        return {"failed": True, "reason": str(exc)}
    except Exception:
        logger.exception("Spracherkennung fehlgeschlagen")
        return {"failed": True, "reason": "Whisper konnte die Tonspur nicht verarbeiten. Bellatrix-Protokoll prüfen."}


if __name__ == "__main__":
    if not shutil.which("ffmpeg"):
        raise SystemExit("FFmpeg fehlt im Suchpfad.")
    print("Prüfe faster-whisper und lade das lokale Sprachmodell ...", flush=True)
    try:
        recognizer()
    except ImportError:
        raise SystemExit(r"Whisper fehlt. Bitte .venv\Scripts\python.exe -m pip install -r requirements-worker.txt ausführen.")
    except Exception:
        logger.exception("Whisper-Modell konnte nicht geladen werden. ASR_MODEL und Modellzugriff prüfen.")
        raise SystemExit(1)
    print("Whisper bereit.")
