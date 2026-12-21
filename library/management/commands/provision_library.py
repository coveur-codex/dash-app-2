from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError
from django.db import connection

from library.provision import provision_library


class Command(BaseCommand):
    help = "Richtet einen Mandanten, einen Videobestand und die Benutzermitgliedschaft ein."

    def add_arguments(self, parser):
        parser.add_argument("--tenant", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--collection", required=True)
        parser.add_argument("--folder", required=True)
        parser.add_argument("--user", required=True)
        parser.add_argument("--viewer", action="store_true")

    def handle(self, *args, **options):
        with connection.cursor() as cursor:
            cursor.execute("SELECT row_security_active('library_collection')")
            if cursor.fetchone()[0]:
                raise CommandError("Für die Einrichtung per Konsole wird der Datenbankinhaber benötigt.")

        try:
            user = get_user_model().objects.get(username=options["user"])
        except get_user_model().DoesNotExist as exc:
            raise CommandError("Benutzer zuerst mit createsuperuser oder createuser anlegen.") from exc

        try:
            collection = provision_library(
                user, options["tenant"], options["name"], options["collection"], options["folder"],
                editor=not options["viewer"],
            )
        except (ValueError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"{collection.tenant.slug} / {collection.name}: {collection.id}")
