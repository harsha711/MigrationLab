from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Ticket",
            fields=[
                ("id", models.AutoField(
                    primary_key=True, db_column="case_id", serialize=False,
                )),
                ("memo", models.TextField(blank=True, null=True, db_column="description")),
            ],
            options={"db_table": "support_case"},
        ),
    ]
