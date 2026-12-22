import math
import os
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings

from . import wemm

MODEL = "WeMM-Video-35B-A3B Q4_K_M"
PROMPT_VERSION = "urlaub-schnitt-de-v2"
PROMPTS = {
    PROMPT_VERSION: ("Urlaub & Schnitt · Deutsch", wemm.HOLIDAY_PROMPT),
    "chapter-index-v1": ("Allgemein · Englisch", wemm.PROMPT),
}
MODELS = {MODEL: wemm.analyze}


def options(data):
    from django.core.exceptions import BadRequest

    model = data.get("model", MODEL)
    prompt = data.get("prompt", PROMPT_VERSION)
    if prompt == "urlaub-schnitt-de-v1":
        prompt = PROMPT_VERSION
    if model not in MODELS or prompt not in PROMPTS:
        raise BadRequest("Unbekanntes Modell oder Prompt.")
    return {"model": model, "prompt": prompt}


@contextmanager
def local_source(source):
    if not settings.OMNI_STAGE_ROOT:
        yield source
        return
    stage_root = Path(settings.OMNI_STAGE_ROOT)
    stage_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage_root, prefix="omni-") as directory:
        staged = Path(directory) / source.name
        shutil.copyfile(source, staged)
        yield staged


def analyze(source, progress, model, prompt):
    if os.name != "nt":
        raise RuntimeError("WeMM benötigt den Windows-/WSL-Worker auf Bellatrix.")
    if wemm.gpu_busy():
        progress("Warte auf freien GPU-Speicher.")
        deadline = time.monotonic() + 1800
        while wemm.gpu_busy():
            if time.monotonic() >= deadline:
                raise TimeoutError("GPU-Speicher ist weiter belegt.")
            time.sleep(5)
    if prompt == "urlaub-schnitt-de-v1":  # Backlog created before the language check.
        prompt = PROMPT_VERSION
    return MODELS[model](source, progress, prompt=PROMPTS[prompt][1])


def milliseconds(value):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError("Ungültige Kapitel-Zeitmarke.")
    return round(seconds * 1000)


def chapters(result):
    duration = milliseconds(result["duration"])
    rows = result["chapters"]
    if not rows or len(rows) > 4000:
        raise ValueError("Ungültige Kapitelanzahl.")

    normalized = []
    previous_end = 0
    for row in rows:
        start = milliseconds(row["start"])
        end = milliseconds(row["end"])
        if start < previous_end or start >= end or end > duration:
            raise ValueError("Kapitel-Zeitmarken liegen außerhalb des gültigen Bereichs.")
        title = str(row.get("title", "")).strip()[:250] or f"Kapitel {len(normalized) + 1}"
        description = str(row["description"]).strip()
        if not description:
            raise ValueError("Mindestens eine Kapitelbeschreibung fehlt.")
        tags = {}
        for group in wemm.FIELDS:
            values = row.get("tags", {}).get(group, [])
            if not isinstance(values, list):
                raise ValueError("Ungültige Tag-Liste.")
            tags[group] = list(dict.fromkeys(
                value.strip().casefold() for value in values if isinstance(value, str) and value.strip()
            ))
        terms = [title, description, *(tag for group in tags.values() for tag in group)]
        normalized.append({
            "position": len(normalized) + 1, "start_ms": start, "end_ms": end,
            "title": title, "description": description, "tags": tags, "search_text": " ".join(terms),
        })
        previous_end = end
    return normalized
