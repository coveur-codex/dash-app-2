from django.db import migrations

SETUP = "public.dash2_in_setup()"
TENANT = "nullif(current_setting('dash2.tenant', true), '')::uuid"
VIDEO_BY_TENANT = f"""
    EXISTS (SELECT 1 FROM library_collection c WHERE c.id = collection_id AND c.tenant_id = {TENANT})
"""
VIDEO_BY_COLLECTION = "EXISTS (SELECT 1 FROM library_collection c WHERE c.id = collection_id)"

setup_policies = [
    f"CREATE POLICY setup_read ON {table} FOR SELECT USING ({SETUP})"
    for table in ("library_tenant", "library_collection", "library_membership")
]
setup_policies += [
    f"CREATE POLICY setup_insert ON {table} FOR INSERT WITH CHECK ({SETUP})"
    for table in ("library_tenant", "library_collection", "library_membership")
]

apply = [
    """
    CREATE FUNCTION public.dash2_in_setup() RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
        SELECT current_setting('dash2.setup', true) = 'on'
          AND EXISTS (
            SELECT 1 FROM public.auth_user
            WHERE id = nullif(current_setting('dash2.user_id', true), '')::bigint
              AND is_superuser AND is_active
          )
    $$
    """,
    f"ALTER POLICY tenant_scope ON library_video USING ({VIDEO_BY_TENANT}) WITH CHECK ({VIDEO_BY_TENANT})",
    *setup_policies,
    f"CREATE POLICY setup_update ON library_membership FOR UPDATE USING ({SETUP}) WITH CHECK ({SETUP})",
    "ALTER TABLE auth_user ENABLE ROW LEVEL SECURITY",
    "CREATE POLICY login_read ON auth_user FOR SELECT USING (true)",
    "CREATE POLICY login_update ON auth_user FOR UPDATE USING (true) WITH CHECK (true)",
    f"""
    CREATE POLICY setup_account ON auth_user FOR INSERT
    WITH CHECK ({SETUP} AND NOT is_superuser AND NOT is_staff)
    """,
]
reverse = [
    """
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dash2_app') THEN
            REVOKE INSERT ON auth_user, library_tenant, library_membership FROM dash2_app;
            REVOKE UPDATE (editor) ON library_membership FROM dash2_app;
        END IF;
    END $$
    """,
    "DROP POLICY setup_account ON auth_user",
    "DROP POLICY login_update ON auth_user",
    "DROP POLICY login_read ON auth_user",
    "ALTER TABLE auth_user DISABLE ROW LEVEL SECURITY",
    "DROP POLICY setup_update ON library_membership",
    *(
        f"DROP POLICY setup_{operation} ON {table}"
        for table in ("library_membership", "library_collection", "library_tenant")
        for operation in ("read", "insert")
    ),
    f"ALTER POLICY tenant_scope ON library_video USING ({VIDEO_BY_COLLECTION}) WITH CHECK ({VIDEO_BY_COLLECTION})",
    "DROP FUNCTION public.dash2_in_setup()",
]


class Migration(migrations.Migration):
    dependencies = [("library", "0002_tenant_isolation")]
    operations = [migrations.RunSQL(apply, reverse)]
