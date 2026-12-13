from django.db import migrations, models


def attribuer_codes_acces(apps, schema_editor):
    from appel.outils import nouveau_code

    Etablissement = apps.get_model("appel", "Etablissement")
    alias = schema_editor.connection.alias
    for etablissement in Etablissement.objects.using(alias).all().iterator():
        while True:
            code = nouveau_code(8)
            if not Etablissement.objects.using(alias).filter(code_acces=code).exists():
                Etablissement.objects.using(alias).filter(pk=etablissement.pk).update(code_acces=code)
                break


class Migration(migrations.Migration):

    dependencies = [
        ("appel", "0006_jeton_push_mobile"),
    ]

    operations = [
        migrations.AddField(
            model_name="etablissement",
            name="code_acces",
            field=models.CharField(blank=True, max_length=8, null=True, unique=True),
        ),
        migrations.RunPython(attribuer_codes_acces, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="etablissement",
            name="code_acces",
            field=models.CharField(max_length=8, unique=True),
        ),
    ]
