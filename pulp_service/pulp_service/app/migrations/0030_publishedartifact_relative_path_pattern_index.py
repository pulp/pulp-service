import re

from django.db import migrations

# Serves the content handler's publication directory listing:
#   publication.published_artifact.filter(relative_path__startswith=path)
# i.e. WHERE publication_id = ? AND relative_path LIKE 'prefix%'. Under a non-C collation a
# default btree cannot serve LIKE 'prefix%', so without this index every listing sequential-scans
# the publication's published artifacts (PULP-3156).
#
# The name and definition must stay identical to pulpcore's (pulpcore#8494): pulpcore's migration
# validates and adopts an existing index, so it takes over this one without dropping it. This
# migration deliberately has no state operation, so Django state never tracks the index here.
_INDEX_NAME = "core_pa_relpath_pattern_idx"
_INDEX_MARKER = "pulp-service:0030:core_pa_relpath_pattern_idx"
_CREATE_INDEX_SQL = (
    'CREATE INDEX CONCURRENTLY IF NOT EXISTS "core_pa_relpath_pattern_idx" '
    'ON "core_publishedartifact" USING btree ("publication_id", "relative_path" text_pattern_ops)'
)
_DROP_INDEX_SQL = 'DROP INDEX CONCURRENTLY IF EXISTS "core_pa_relpath_pattern_idx"'
_COMMENT_INDEX_SQL = (
    "COMMENT ON INDEX \"core_pa_relpath_pattern_idx\" IS 'pulp-service:0030:core_pa_relpath_pattern_idx'"
)
# pg_get_indexdef output for the expected index, e.g.
# CREATE INDEX core_pa_relpath_pattern_idx ON public.core_publishedartifact USING btree
# (publication_id, relative_path text_pattern_ops)
_EXPECTED_INDEX_DEF = re.compile(
    r'^CREATE INDEX "?core_pa_relpath_pattern_idx"? ON (?:"?\w+"?\.)?"?core_publishedartifact"? '
    r'USING btree \("?publication_id"?, "?relative_path"? text_pattern_ops\)$'
)


def _index_info(cursor):
    cursor.execute(
        """
        SELECT
            pg_index.indisvalid,
            obj_description(indexrel.oid, 'pg_class'),
            pg_get_indexdef(indexrel.oid)
        FROM pg_class AS indexrel
        JOIN pg_index ON pg_index.indexrelid = indexrel.oid
        JOIN pg_namespace AS namespace ON namespace.oid = indexrel.relnamespace
        WHERE indexrel.relname = %s AND namespace.nspname = current_schema()
        """,
        [_INDEX_NAME],
    )
    return cursor.fetchone()


def create_relative_path_index(apps, schema_editor):  # noqa: ARG001
    """Create the index, reusing an equivalent one (e.g. already created by pulpcore)."""
    with schema_editor.connection.cursor() as cursor:
        info = _index_info(cursor)
        if info:
            valid, _, definition = info
            if not valid:
                raise RuntimeError(f"Index {_INDEX_NAME!r} exists but is invalid; refusing to drop it automatically.")
            if not _EXPECTED_INDEX_DEF.match(definition):
                raise RuntimeError(
                    f"Index {_INDEX_NAME!r} exists with an unexpected definition ({definition!r}); "
                    "refusing to reuse or drop it automatically."
                )
            return

        # Multiple migration workers can safely race here: IF NOT EXISTS prevents a second
        # physical index, and this migration never drops an index during forward application.
        cursor.execute(_CREATE_INDEX_SQL)
        # COMMENT provides durable ownership information for the reverse migration.
        cursor.execute(_COMMENT_INDEX_SQL)


def drop_relative_path_index(apps, schema_editor):  # noqa: ARG001
    """Drop only an index created by this migration, leaving one owned by pulpcore intact."""
    with schema_editor.connection.cursor() as cursor:
        info = _index_info(cursor)
        if info and info[1] == _INDEX_MARKER:
            cursor.execute(_DROP_INDEX_SQL)


class Migration(migrations.Migration):
    """Add the index used by the publication directory-listing prefix query."""

    atomic = False  # CREATE/DROP INDEX CONCURRENTLY cannot run in a transaction.

    dependencies = [
        ("service", "0029_taskprofilingconfig"),
    ]

    operations = [
        migrations.RunPython(create_relative_path_index, drop_relative_path_index),
    ]
