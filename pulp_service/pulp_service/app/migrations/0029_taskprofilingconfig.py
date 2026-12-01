import django.contrib.postgres.fields
import django.db.models.deletion
import django_lifecycle.mixins
from django.db import migrations, models

import pulpcore.app.models.base


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0161_upstreampulp_remote_policy"),
        # Depend on BOTH current service leaf migrations so this migration merges the graph into a
        # single leaf. main has an unmerged branch: 0027_kesselcontentguard and 0028 both descend
        # from 0026 but nothing reconnects kessel, leaving two leaf nodes (migrate fails with
        # "multiple leaf nodes" until something depends on both).
        ("service", "0028_remove_experiment_relative_path_index"),
        ("service", "0027_kesselcontentguard"),
    ]

    operations = [
        migrations.CreateModel(
            name="TaskProfilingConfig",
            fields=[
                (
                    "pulp_id",
                    models.UUIDField(
                        default=pulpcore.app.models.base.pulp_uuid, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("pulp_created", models.DateTimeField(auto_now_add=True)),
                ("pulp_last_updated", models.DateTimeField(auto_now=True, null=True)),
                ("name", models.TextField(db_index=True, unique=True)),
                ("task_name", models.TextField()),
                ("probability", models.FloatField()),
                ("profilers", django.contrib.postgres.fields.ArrayField(base_field=models.TextField(), size=None)),
                ("repository", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="core.repository")),
            ],
            options={
                "default_related_name": "%(app_label)s_%(model_name)s",
            },
            bases=(django_lifecycle.mixins.LifecycleModelMixin, models.Model),
        ),
    ]
