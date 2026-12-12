# Generated for native mobile push notifications.

import appel.outils
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("appel", "0005_logo_etablissement"),
    ]

    operations = [
        migrations.CreateModel(
            name="JetonPushMobile",
            fields=[
                ("empreinte", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("jeton", models.CharField(max_length=4096)),
                ("plateforme", models.CharField(default="android", max_length=10)),
                ("cree_le", models.DateTimeField(default=appel.outils.maintenant)),
                (
                    "compte",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="jetons_push_mobile",
                        to="appel.compte",
                    ),
                ),
            ],
        ),
    ]
