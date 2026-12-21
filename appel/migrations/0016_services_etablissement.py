from django.db import migrations, models
import django.db.models.deletion
import django.db.models.functions.text
import appel.outils


def reprendre_services_existants(apps, schema_editor):
    Chambre = apps.get_model("appel", "Chambre")
    ServiceEtablissement = apps.get_model("appel", "ServiceEtablissement")
    alias = schema_editor.connection.alias
    deja_vus = set()
    for etablissement_id, nom in Chambre.objects.using(alias).exclude(service="").values_list("etablissement_id", "service").distinct().iterator():
        nom = " ".join(nom.split())
        cle = (etablissement_id, nom.casefold())
        if len(nom) >= 2 and cle not in deja_vus:
            deja_vus.add(cle)
            if not ServiceEtablissement.objects.using(alias).filter(etablissement_id=etablissement_id, nom__iexact=nom).exists():
                ServiceEtablissement.objects.using(alias).create(etablissement_id=etablissement_id, nom=nom)


class Migration(migrations.Migration):
    dependencies = [("appel", "0015_catalogue_roles_structure")]

    operations = [
        migrations.CreateModel(
            name="ServiceEtablissement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nom", models.CharField(max_length=60)),
                ("cree_le", models.DateTimeField(default=appel.outils.maintenant)),
                ("etablissement", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="services_soins", to="appel.etablissement")),
            ],
            options={"ordering": ["nom"]},
        ),
        migrations.AddConstraint(
            model_name="serviceetablissement",
            constraint=models.UniqueConstraint(django.db.models.functions.text.Lower("nom"), "etablissement", name="service_nom_etab_uniq"),
        ),
        migrations.RunPython(reprendre_services_existants, migrations.RunPython.noop),
    ]
