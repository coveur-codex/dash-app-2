from pathlib import PurePosixPath

from django.contrib.auth import get_user_model
from django.core.management import BaseCommand, CommandError
from django.db import connection, transaction

from library.media import relative_path
from library.models import Collection, Membership, Tenant


class Command(BaseCommand):
    help = "Richtet einen Mandanten, einen Videobestand und die Benutzermitgliedschaft ein."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--collection", required=True)
        parser.add_argument("--folder", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--viewer", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            folder = relative_path(options["folder"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(94213422)")
            cursor.execute("SELECT row_security_active('library_collection')")
            if cursor.fetchone()[0]:
                raise CommandError("Für die Einrichtung wird der Datenbankinhaber benötigt.")

        try:
            user = get_user_model().objects.get(username=options["user"])
        except get_user_model().DoesNotExist as exc:
            raise CommandError("Benutzer zuerst mit createsuperuser oder createuser anlegen.") from exc

        tenant, _ = Tenant.objects.get_or_create(
            slug=options["tenant"], defaults={"name": options["name"]}
        )
        for collection in Collection.objects.exclude(folder=folder).iterator():
            existing = PurePosixPath(collection.folder)
            if folder.is_relative_to(existing) or existing.is_relative_to(folder):
                raise CommandError("Das Verzeichnis überschneidet sich mit einem vorhandenen Bestand.")

        collection, _ = Collection.objects.get_or_create(
            folder=folder.as_posix(), defaults={"tenant": tenant, "name": options["collection"]}
        )
        if collection.tenant_id != tenant.id:
            raise CommandError("Dieses Verzeichnis gehört bereits zu einem anderen Mandanten.")

        Membership.objects.update_or_create(
            tenant=tenant, user=user, defaults={"editor": not options["viewer"]}
        )
        self.stdout.write(f"{tenant.slug} / {collection.name}: {collection.id}")
