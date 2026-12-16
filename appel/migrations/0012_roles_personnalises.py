import django.db.models.deletion
import django.db.models.functions.text
from django.db import migrations, models
import appel.outils


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0011_expiration_vocaux_equipe"),
    ]

    operations = [
        migrations.CreateModel(
            name="RolePersonnalise",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nom", models.CharField(max_length=40)),
                ("cree_le", models.DateTimeField(default=appel.outils.maintenant)),
                ("etablissement", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="roles_personnalises", to="appel.etablissement")),
            ],
            options={"ordering": ["nom"]},
        ),
        migrations.AddField(
            model_name="compte",
            name="role_personnalise",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="comptes", to="appel.rolepersonnalise"),
        ),
        migrations.AddConstraint(
            model_name="rolepersonnalise",
            constraint=models.UniqueConstraint(django.db.models.functions.text.Lower("nom"), "etablissement", name="role_perso_nom_etab_uniq"),
        ),
    ]
