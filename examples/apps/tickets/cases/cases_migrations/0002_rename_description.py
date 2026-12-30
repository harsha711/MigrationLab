from django.db import migrations, models


class Migration(migrations.Migration):
    """Changes Django's state only. The staged plan's SQL changes the table."""

    dependencies = [("tickets", "0001_initial")]
    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RenameField("ticket", "memo", "internal_memo"),
                migrations.AlterField(
                    model_name="ticket",
                    name="internal_memo",
                    field=models.TextField(blank=True, null=True, db_column="details"),
                ),
            ],
            database_operations=[],
        ),
    ]
