from datetime import timedelta

from django.db import migrations, models


def dater_anciens_vocaux(apps, schema_editor):
    Message = apps.get_model("appel", "Message")
    for message in Message.objects.filter(type="audio").exclude(audio="").iterator():
        message.vocal_expire_le = message.cree_le + timedelta(days=30)
        message.save(update_fields=["vocal_expire_le"])


class Migration(migrations.Migration):
    dependencies = [("appel", "0010_ecoute_vocal_equipe")]

    operations = [
        migrations.AddField(
            model_name="message",
            name="vocal_expire_le",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.RunPython(dater_anciens_vocaux, migrations.RunPython.noop),
    ]
