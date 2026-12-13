from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0008_vocaux_fichiers"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="message",
            name="auteur_compte",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="messages_equipe", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="message",
            name="type",
            field=models.CharField(default="texte", max_length=14),
        ),
        migrations.AddField(
            model_name="message",
            name="audio",
            field=models.FileField(blank=True, null=True, upload_to="vocaux_equipe/%Y/%m/"),
        ),
        migrations.AddField(
            model_name="message",
            name="audio_type",
            field=models.CharField(max_length=40, null=True),
        ),
        migrations.AlterField(
            model_name="message",
            name="texte",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
    ]
