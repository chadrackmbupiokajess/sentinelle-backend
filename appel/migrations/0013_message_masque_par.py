from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0012_roles_personnalises"),
    ]

    operations = [
        migrations.AddField(
            model_name="message",
            name="masque_par",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="messageprive",
            name="masque_par",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
