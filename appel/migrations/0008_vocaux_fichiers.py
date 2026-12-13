from django.core.files.base import ContentFile
from django.db import migrations, models


def copier_vocaux(apps, schema_editor):
    MessagePrive = apps.get_model("appel", "MessagePrive")
    alias = schema_editor.connection.alias
    for message in MessagePrive.objects.using(alias).exclude(audio__isnull=True).iterator(chunk_size=20):
        contenu = bytes(message.audio)
        if contenu:
            nom = f"vocal-{message.pk}.bin"
            message.audio_fichier.save(nom, ContentFile(contenu), save=True)


def retour_arriere(apps, schema_editor):
    MessagePrive = apps.get_model("appel", "MessagePrive")
    alias = schema_editor.connection.alias
    for message in MessagePrive.objects.using(alias).exclude(audio_fichier="").iterator(chunk_size=20):
        if message.audio_fichier:
            with message.audio_fichier.open("rb") as fichier:
                message.audio = fichier.read()
            message.save(using=alias, update_fields=["audio"])


class Migration(migrations.Migration):
    dependencies = [("appel", "0007_code_acces_etablissement")]

    operations = [
        migrations.AddField(
            model_name="messageprive",
            name="audio_fichier",
            field=models.FileField(blank=True, null=True, upload_to="vocaux/%Y/%m/"),
        ),
        migrations.RunPython(copier_vocaux, retour_arriere),
        migrations.RemoveField(model_name="messageprive", name="audio"),
        migrations.RenameField(model_name="messageprive", old_name="audio_fichier", new_name="audio"),
    ]
