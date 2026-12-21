import django.db.models.functions.text
from django.db import migrations, models


def creer_roles_de_base(apps, schema_editor):
    Etablissement = apps.get_model("appel", "Etablissement")
    RolePersonnalise = apps.get_model("appel", "RolePersonnalise")
    roles = (("infirmier", "Infirmier"), ("medecin", "Médecin"), ("admin", "Administrateur"))
    for etablissement_id in Etablissement.objects.values_list("id", flat=True).iterator():
        for code, nom in roles:
            RolePersonnalise.objects.get_or_create(
                etablissement_id=etablissement_id,
                role_base=code,
                defaults={"nom": nom},
            )


class Migration(migrations.Migration):
    dependencies = [
        ("appel", "0014_sejour_initiales_30_caracteres"),
    ]

    operations = [
        migrations.AddField(
            model_name="rolepersonnalise",
            name="role_base",
            field=models.CharField(blank=True, choices=[("infirmier", "Infirmier"), ("medecin", "Médecin"), ("admin", "Administrateur")], max_length=20, null=True),
        ),
        migrations.RemoveConstraint(
            model_name="rolepersonnalise",
            name="role_perso_nom_etab_uniq",
        ),
        migrations.AddConstraint(
            model_name="rolepersonnalise",
            constraint=models.UniqueConstraint(django.db.models.functions.text.Lower("nom"), "etablissement", condition=models.Q(role_base__isnull=True), name="role_perso_nom_etab_uniq"),
        ),
        migrations.AddConstraint(
            model_name="rolepersonnalise",
            constraint=models.UniqueConstraint(fields=("role_base", "etablissement"), condition=models.Q(role_base__isnull=False), name="role_base_etab_uniq"),
        ),
        migrations.RunPython(creer_roles_de_base, migrations.RunPython.noop),
    ]
