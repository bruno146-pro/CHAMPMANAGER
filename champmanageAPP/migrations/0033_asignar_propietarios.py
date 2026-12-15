
from django.db import migrations


def asignar_propietarios(apps, schema_editor):
    User = apps.get_model("auth", "User")
    db = schema_editor.connection.alias

    propietario = User.objects.using(db).filter(
        pk=1,
        username="admin",
        is_superuser=True,
        is_staff=True
    ).first()

    if propietario is None:
        # Permite ejecutar las migraciones en una base nueva
        # o en el entorno de pruebas.
        modelos = (
            "Campeonato",
            "Equipo",
            "Arbitro",
            "Cancha",
            "PerfilUsuario",
            "HistorialActividad",
            "Reclamacion",
        )

        if any(
            apps.get_model("champmanageAPP", nombre)
            .objects.using(db).exists()
            for nombre in modelos
        ):
            raise RuntimeError(
                "Existen datos, pero no se encontro "
                "al administrador propietario esperado."
            )

        return

    modelos = (
        "Campeonato",
        "Equipo",
        "Arbitro",
        "Cancha",
        "PerfilUsuario",
        "HistorialActividad",
        "Reclamacion",
    )

    for nombre in modelos:
        Modelo = apps.get_model("champmanageAPP", nombre)

        registros = Modelo.objects.using(db).filter(
            administrador_propietario__isnull=True
        )

        if nombre == "PerfilUsuario":
            registros = registros.exclude(
                usuario__is_superuser=True
            )

        registros.update(
            administrador_propietario_id=propietario.pk
        )


class Migration(migrations.Migration):

    dependencies = [
        (
            "champmanageAPP",
            "0032_arbitro_administrador_propietario_and_more"
        ),
    ]

    operations = [
        migrations.RunPython(asignar_propietarios),
    ]
