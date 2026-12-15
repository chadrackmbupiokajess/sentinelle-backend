from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0009_vocaux_equipe"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="EcouteVocalEquipe",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ecoute_le", models.DateTimeField(blank=True, null=True)),
                ("compte", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="ecoutes_vocaux_equipe", to=settings.AUTH_USER_MODEL)),
                ("message", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="ecoutes_vocales", to="appel.message")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("message", "compte"), name="ecoute_vocal_equipe_unique"),
                ],
            },
        ),
    ]
