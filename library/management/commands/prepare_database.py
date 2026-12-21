import os

from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = "Migriert die Datenbank und richtet die eingeschränkte Anwendungsrolle ein."

    def handle(self, *args, **options):
        password = os.environ.get("APP_DB_PASSWORD")
        if not password:
            raise CommandError("APP_DB_PASSWORD fehlt.")
        if connection.settings_dict["USER"] == "dash2_app":
            raise CommandError("Für Migrationen wird der Datenbankinhaber benötigt.")

        call_command("migrate", interactive=False)
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'dash2_app'")
            verb = sql.SQL("ALTER ROLE") if cursor.fetchone() else sql.SQL("CREATE ROLE")
            cursor.execute(sql.SQL(
                "{} dash2_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                "NOBYPASSRLS PASSWORD {}"
            ).format(verb, sql.Literal(password)))
            cursor.execute("GRANT USAGE ON SCHEMA public TO dash2_app")
            cursor.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO dash2_app"
            )
            cursor.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dash2_app")
            cursor.execute("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO dash2_app")
            cursor.execute("""
                REVOKE INSERT, UPDATE, DELETE ON
                    library_membership, library_tenant, django_migrations, auth_user,
                    auth_group, auth_permission, auth_user_groups, auth_group_permissions,
                    auth_user_user_permissions, django_content_type
                FROM dash2_app
            """)
            cursor.execute("GRANT UPDATE (last_login, password) ON auth_user TO dash2_app")

            cursor.execute("GRANT INSERT ON auth_user, library_tenant, library_membership TO dash2_app")
            cursor.execute("GRANT UPDATE (editor) ON library_membership TO dash2_app")

        # The owner sees all tenants. Send only IDs to the scoped media worker.
        from itertools import batched
        from library.models import Video
        from library.tasks import NEEDS_PROBE, fill_video_info

        missing = Video.objects.filter(NEEDS_PROBE, available=True)
        for tenant_id in missing.values_list("collection__tenant_id", flat=True).distinct():
            ids = missing.filter(collection__tenant_id=tenant_id).values_list("pk", flat=True)
            for batch in batched(ids.iterator(), 100):
                fill_video_info.defer(tenant_id=str(tenant_id), ids=list(map(str, batch)))
