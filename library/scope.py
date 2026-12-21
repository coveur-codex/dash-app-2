from contextlib import contextmanager

from django.db import connection, transaction


@contextmanager
def database_scope(setting, value):
    """Apply a scope to this transaction, restoring any enclosing scope."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting(%s, true)", [setting])
            previous = cursor.fetchone()[0]
            cursor.execute("SELECT set_config(%s, %s, true)", [setting, str(value)])
        yield
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config(%s, %s, true)", [setting, previous or ""])


def tenant_scope(tenant_id):
    return database_scope("dash2.tenant", tenant_id)


def user_scope(user_id):
    return database_scope("dash2.user_id", user_id)
