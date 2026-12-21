from pathlib import PureWindowsPath

from django.core.validators import validate_slug
from django.db import connection, transaction

from .media import relative_path
from .models import Collection, Membership, Tenant


@transaction.atomic
def provision_library(user, tenant_slug, tenant_name, collection_name, folder, *, editor):
    validate_slug(tenant_slug)
    folder = relative_path(folder)

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(94213422)")

    # Bellatrix accesses the same paths through Windows.
    windows_folder = PureWindowsPath(folder.as_posix())
    for path in Collection.objects.exclude(folder=folder.as_posix()).values_list("folder", flat=True):
        existing = PureWindowsPath(path)
        if windows_folder.is_relative_to(existing) or existing.is_relative_to(windows_folder):
            raise ValueError("Das Verzeichnis überschneidet sich mit einem vorhandenen Bestand.")

    tenant, _ = Tenant.objects.get_or_create(slug=tenant_slug, defaults={"name": tenant_name})
    collection, _ = Collection.objects.get_or_create(
        folder=folder.as_posix(), defaults={"tenant": tenant, "name": collection_name}
    )
    if collection.tenant_id != tenant.id:
        raise ValueError("Dieses Verzeichnis gehört bereits zu einem anderen Mandanten.")

    Membership.objects.update_or_create(tenant=tenant, user=user, defaults={"editor": editor})
    return collection
