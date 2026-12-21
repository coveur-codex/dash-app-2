from django.db import migrations

TENANT = "nullif(current_setting('dash2.tenant', true), '')::uuid"
USER = "nullif(current_setting('dash2.user_id', true), '')::bigint"

POLICIES = {
    "library_membership": f"user_id = {USER}",
    "library_tenant": """
        EXISTS (
            SELECT 1 FROM library_membership m
            WHERE m.tenant_id = library_tenant.id
        )
    """,
    "library_collection": f"tenant_id = {TENANT}",
    "library_video": """
        EXISTS (SELECT 1 FROM library_collection c WHERE c.id = collection_id)
    """,
    "library_analysis": """
        EXISTS (SELECT 1 FROM library_video v WHERE v.id = video_id)
    """,
    "library_chapter": """
        EXISTS (SELECT 1 FROM library_analysis a WHERE a.id = analysis_id)
    """,
}

apply_policies = [
    statement
    for table, expression in POLICIES.items()
    for statement in (
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_scope ON {table} USING ({expression}) WITH CHECK ({expression})",
    )
]
remove_policies = [
    statement
    for table in reversed(POLICIES)
    for statement in (
        f"DROP POLICY tenant_scope ON {table}",
        f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY",
    )
]


class Migration(migrations.Migration):
    dependencies = [("library", "0001_initial")]
    operations = [migrations.RunSQL(apply_policies, remove_policies)]
