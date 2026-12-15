
from .models import PerfilUsuario


def suspension_activa(usuario):
    from django.utils import timezone
    if not usuario.is_authenticated or usuario.is_superuser:
        return None
    return PerfilUsuario.objects.filter(usuario_id=usuario.pk, suspendido_hasta__gt=timezone.now()).first()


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

    if perfil and not perfil.suspendido:
        return perfil.administrador_propietario

    return None


def filtrar_por_propietario(queryset, usuario):
    propietario = obtener_propietario(usuario)

    if propietario is None:
        return queryset.none()

    return queryset.filter(
        administrador_propietario_id=propietario.pk
    )


def partidos_permitidos(usuario, queryset=None):
    from .models import Partido
    from django.db.models import Q
    if queryset is None:
        queryset = Partido.objects.all()
    propietario = obtener_propietario(usuario)
    if propietario is None:
        return queryset.none()
    queryset = queryset.filter(id_campeonato__administrador_propietario=propietario)
    if not usuario.is_staff:
        queryset = queryset.filter(Q(equipo_local__usuario_delegado=usuario, equipo_local__administrador_propietario=propietario) | Q(equipo_visitante__usuario_delegado=usuario, equipo_visitante__administrador_propietario=propietario))
    return queryset
