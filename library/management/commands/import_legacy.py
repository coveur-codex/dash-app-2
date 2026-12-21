import os
from collections import Counter
from pathlib import PurePosixPath, PureWindowsPath

import psycopg
from django.core.management import BaseCommand, CommandError

from library import media, omni
from library.models import Analysis, Collection, Video
from library.scope import tenant_scope
from library.tasks import publish


def legacy_path(stored_path, prefix):
    path = PurePosixPath(stored_path.replace("\\", "/"))
    base = PurePosixPath(prefix.replace("\\", "/")) if prefix else None
    if base and path.parts[:len(base.parts)] == base.parts:
        path = PurePosixPath(*path.parts[len(base.parts):])
    elif base and PureWindowsPath(stored_path).is_relative_to(PureWindowsPath(prefix)):
        path = PurePosixPath(PureWindowsPath(stored_path).relative_to(PureWindowsPath(prefix)).as_posix())
    elif base:
        return None
    try:
        return media.relative_path(path.as_posix()).as_posix()
    except ValueError:
        return None


class Command(BaseCommand):
    help = "Übernimmt Sterne und bestehende Omni-Kapitel in einen bereits eingelesenen Bestand."

    def add_arguments(self, parser):
        parser.add_argument("--collection", required=True, type=str)
        parser.add_argument("--legacy-prefix", default="")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        old_db = os.environ.get("LEGACY_DB_URL")
        if not old_db:
            raise CommandError("LEGACY_DB_URL fehlt.")
        try:
            collection = Collection.objects.get(pk=options["collection"])
        except (Collection.DoesNotExist, ValueError) as exc:
            raise CommandError("Bestand fehlt. Den Import als Datenbankinhaber ausführen.") from exc

        counts = Counter()
        try:
            with psycopg.connect(old_db, options="-c default_transaction_read_only=on", connect_timeout=5) as legacy:
                ratings, scenes = legacy.execute("""
                    SELECT to_regclass('video_ratings') IS NOT NULL, to_regclass('omni_jobs') IS NOT NULL
                """).fetchone()
                with legacy.cursor(name="legacy_videos") as cursor:
                    cursor.execute(
                        "SELECT v.path, " + ("r.stars" if ratings else "NULL") + ", "
                        + ("j.result" if scenes else "NULL") + " FROM videos v"
                        + (" LEFT JOIN video_ratings r ON r.video_id=v.id" if ratings else "")
                        + (" LEFT JOIN omni_jobs j ON j.video_id=v.id" if scenes else "")
                        + " ORDER BY v.id"
                    )
                    for filename, stars, result in cursor:
                        if stars is None and not result:
                            continue
                        relative = legacy_path(filename, options["legacy_prefix"])
                        if relative is None:
                            counts["außerhalb des Präfixes"] += 1
                            continue
                        self.transfer(collection, relative, stars, result, options["dry_run"], counts)
        except psycopg.Error as exc:
            raise CommandError(f"V1-Datenbank konnte nicht gelesen werden ({type(exc).__name__}).") from exc
        label = "Testlauf" if options["dry_run"] else "Übernahme"
        self.stdout.write(f"{label} · " + (", ".join(f"{key}: {value}" for key, value in counts.items()) or "keine Treffer"))

    def transfer(self, collection, relative, stars, result, dry_run, counts):
        with tenant_scope(collection.tenant_id):
            video = Video.objects.select_for_update().filter(
                collection_id=collection.pk, relative_path=relative, available=True
            ).first()
            if video is None:
                counts["kein passendes Video"] += 1
                return

            if stars is not None and 1 <= stars <= 5 and video.stars is None:
                counts["Bewertungen"] += 1
                if not dry_run:
                    Video.objects.filter(pk=video.pk, stars__isnull=True).update(stars=stars)

            if not result or video.analyses.filter(version=video.version).exists():
                return
            try:
                source = result["source"]
                if media.file_version(source["size"], source["mtime"]) != video.version:
                    counts["andere Dateiversion"] += 1
                    return
                rows = omni.chapters(result)
            except (KeyError, TypeError, ValueError):
                counts["ungültige Kapitel"] += 1
                return

            counts["Omni-Ergebnisse"] += 1
            if dry_run:
                return
            run = Analysis.objects.create(
                video=video, version=video.version, model=omni.MODEL, prompt_version="legacy-v1"
            )
            publish(collection.tenant_id, run.pk, result, rows)
