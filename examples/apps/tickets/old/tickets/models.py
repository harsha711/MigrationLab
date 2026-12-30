from django.conf import settings
from django.db import models


class Ticket(models.Model):
    if getattr(settings, "USE_SUPPORT_CASE_TABLE", False):
        id = models.AutoField(primary_key=True, db_column="case_id")
        memo = models.TextField(null=True, blank=True, db_column="description")

        class Meta:
            db_table = "support_case"
    else:
        memo = models.TextField(null=True, blank=True)
