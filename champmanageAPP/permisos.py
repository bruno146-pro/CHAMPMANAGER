
from .models import PerfilUsuario


def obtener_propietario(usuario):
    if not usuario.is_authenticated or not usuario.is_active:
        return None

    if usuario.is_superuser:
        return usuario

    perfil = PerfilUsuario.objects.filter(
        usuario=usuario,
        administrador_propietario__is_superuser=True,
        administrador_propietario__is_active=True,
    ).select_related(
        "administrador_propietario"
    ).first()

    if perfil:
        return perfil.administrador_propietario

    return None


def filtrar_por_propietario(queryset, usuario):
    propietario = obtener_propietario(usuario)

    if propietario is None:
        return queryset.none()

    return queryset.filter(
        administrador_propietario_id=propietario.pk
    )
