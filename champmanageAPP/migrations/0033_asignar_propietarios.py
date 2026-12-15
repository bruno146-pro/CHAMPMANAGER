
from django.db import migrations


def asignar_propietarios(apps, schema_editor):
    User = apps.get_model("auth", "User")
    db = schema_editor.connection.alias

    propietario = User.objects.using(db).filter(
        pk=1,
        username="admin",
        is_superuser=True,
        is_staff=True,
        is_active=True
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

    # Identidades verificadas antes del despliegue; no asociar cuentas nuevas.
    usuarios_legacy = {
        2: "bcaro786@gmail.com",
        3: "ChristianPerez",
        4: "BrunoCaro",
        5: "AngeloOses",
        6: "Hansmontecinos",
    }
    Perfil = apps.get_model("champmanageAPP", "PerfilUsuario")
    for pk, username in usuarios_legacy.items():
        usuario = User.objects.using(db).filter(pk=pk, username=username,
                                               is_superuser=False, is_staff=False).first()
        if usuario is None:
            raise RuntimeError("Cuenta legacy no coincide: " + username)
        perfil, _ = Perfil.objects.using(db).get_or_create(
            usuario_id=pk, defaults={"rol": "delegado", "administrador_propietario_id": propietario.pk})
        if perfil.administrador_propietario_id not in (None, propietario.pk):
            raise RuntimeError("Cuenta legacy ya pertenece a otro propietario: " + username)
        if perfil.administrador_propietario_id is None:
            perfil.administrador_propietario_id = propietario.pk
            perfil.save(using=db, update_fields=["administrador_propietario"])

    for nombre in ("Campeonato", "Equipo", "Arbitro", "Cancha", "HistorialActividad", "Reclamacion"):
        apps.get_model("champmanageAPP", nombre).objects.using(db).filter(
            administrador_propietario__isnull=True
        ).update(administrador_propietario_id=propietario.pk)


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
