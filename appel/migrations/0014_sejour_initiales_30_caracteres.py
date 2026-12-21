from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0013_message_masque_par"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sejour",
            name="initiales",
            field=models.CharField(blank=True, default="", max_length=30),
        ),
    ]
