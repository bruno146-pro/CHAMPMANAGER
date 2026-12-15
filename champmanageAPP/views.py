
import re
from functools import wraps
from urllib import request

from django.contrib import messages
from django.contrib.auth import login, logout, get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Prefetch, Sum
from django.forms import ValidationError, modelform_factory
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_GET
from django.http import JsonResponse, Http404
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from .models import Campeonato, GrupoCampeonato, IntegranteGrupo
from django import forms

from .models import (
    Campeonato,
    Equipo,
    Estadistica,
    EventoPartido,
    Jugador,
    LanzamientoPenal,
    Partido,
    InscripcionEquipo,
    SolicitudCampeonato,
    Arbitro,
    Cancha,
    PerfilUsuario,
)

from .permisos import obtener_propietario, filtrar_por_propietario, partidos_permitidos
User = get_user_model()


# =========================================================
# CONTROL DE PERMISOS
# =========================================================

def admin_required(vista):
    """Permite el acceso únicamente a administradores autenticados."""

    @wraps(vista)
    @login_required(login_url="login")
    def comprobar_permisos(request, *args, **kwargs):

        if not request.user.is_staff or obtener_propietario(request.user) is None:
            messages.error(
                request,
                "No tienes permisos para acceder a esa sección."
            )
            return redirect("index") if not request.user.is_staff else HttpResponse(status=403)

        return vista(request, *args, **kwargs)

    return comprobar_permisos

# =========================================================
# FUNCIONES AUXILIARES
# =========================================================

class PartidoFormBase(forms.ModelForm):
    """
    Valida que los equipos seleccionados pertenezcan
    al campeonato del partido y que sean diferentes.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self.is_bound:
            campeonato_id = self.data.get("id_campeonato")
        else:
            campeonato_id = self.instance.id_campeonato_id

        if campeonato_id:
            equipos_validos = Equipo.objects.filter(
                Q(inscripciones__campeonato_id=campeonato_id)
                | Q(id_campeonato_id=campeonato_id)
            ).distinct()
        else:
            equipos_validos = Equipo.objects.none()

        for campo in ("equipo_local", "equipo_visitante"):
            if campo in self.fields:
                self.fields[campo].queryset = equipos_validos

    def clean(self):
        datos = super().clean()

        equipo_local = datos.get("equipo_local")
        equipo_visitante = datos.get("equipo_visitante")

        if (
            equipo_local
            and equipo_visitante
            and equipo_local.pk == equipo_visitante.pk
        ):
            self.add_error(
                "equipo_visitante",
                "El equipo local y el visitante deben ser diferentes."
            )

        copa = datos.get("id_campeonato")
        if copa and copa.tipo == "grupos":
            raise ValidationError("Los partidos por grupos se generan automáticamente. Configura su programación desde Campeonatos.")
        if copa and copa.tipo == "copa" and copa.fixture_generado:
            if not self.instance.pk or any(campo in self.changed_data for campo in ("id_campeonato", "equipo_local", "equipo_visitante", "ronda", "resultado_local", "resultado_visitante")):
                raise ValidationError("Las llaves generadas solo permiten editar la programación.")
        if self.instance.pk and self.instance.id_campeonato.tipo in ("copa", "grupos") and self.instance.id_campeonato.fixture_generado and "id_campeonato" in self.changed_data:
            raise ValidationError("No puedes trasladar un partido de una llave generada.")
        return datos

class CampeonatoReglamentoForm(forms.ModelForm):
    def clean(self):
        datos = super().clean()
        tipo = datos.get("tipo")
        cantidad = datos.get("cantidad_equipos")
        for campo, defecto in (("equipos_por_grupo", 4), ("clasificados_por_grupo", 2)):
            if campo not in self.data or datos.get(campo) is None:
                datos[campo] = getattr(self.instance, campo, defecto)
        tam = datos.get("equipos_por_grupo")
        clas = datos.get("clasificados_por_grupo")
        if tipo == "grupos":
            if not (cantidad and 6 <= cantidad <= 64 and tam in (3, 4, 6, 8) and clas in (1, 2, 4) and clas < tam and cantidad % tam == 0 and cantidad // tam >= 2 and (cantidad // tam * clas) in (2, 4, 8, 16, 32)):
                raise ValidationError("Configura grupos iguales (mínimo dos) y 2, 4, 8, 16 o 32 clasificados en total.")
        else:
            datos["equipos_por_grupo"] = 4
            datos["clasificados_por_grupo"] = 2
        if self.instance.pk:
            previo = Campeonato.objects.get(pk=self.instance.pk)
            if (tipo == "grupos" or previo.tipo == "grupos") and (previo.fixture_generado or previo.grupos.exists() or Partido.objects.filter(id_campeonato=previo).exists()):
                if any(datos.get(c) != getattr(previo, c) for c in ("tipo", "cantidad_equipos", "equipos_por_grupo", "clasificados_por_grupo")):
                    raise ValidationError("No puedes cambiar el formato después del sorteo o de generar partidos.")
        modalidad = datos.get("modalidad")
        minimo = datos.get("minimo_jugadores")
        diferencia = datos.get("diferencia_reglamentaria")
        if modalidad is None:
            modalidad = self.instance.modalidad if self.instance.pk else 0
        datos["modalidad"] = modalidad
        if minimo is None:
            minimo = {0: 0, 5: 3, 7: 5, 11: 7}.get(modalidad, 0)
        if modalidad == 0:
            minimo = 0
        elif modalidad == 11 and minimo != 7:
            self.add_error("minimo_jugadores", "Fútbol 11 exige un mínimo de siete jugadores.")
        elif modalidad in (5, 7) and not 3 <= minimo <= modalidad:
            self.add_error("minimo_jugadores", "El mínimo debe estar entre tres y la cantidad de titulares.")
        datos["minimo_jugadores"] = minimo
        datos["diferencia_reglamentaria"] = diferencia if diferencia is not None else 3
        for campo in ("limite_sustituciones", "permitir_reingreso"):
            if campo not in self.data:
                datos[campo] = getattr(self.instance, campo)
        if self.instance.pk and Partido.objects.filter(id_campeonato=self.instance).exclude(estado="programado").exists():
            anterior = Campeonato.objects.get(pk=self.instance.pk)
            if any(datos.get(campo) != getattr(anterior, campo) for campo in ("modalidad", "minimo_jugadores", "diferencia_reglamentaria", "limite_sustituciones", "permitir_reingreso")):
                raise ValidationError("No puedes modificar el reglamento después de iniciar partidos.")
        return datos


def _guardar_modelo(
    request,
    modelo,
    campos,
    plantilla,
    contexto,
    nombre_url,
    instancia=None,
):
    """Crea o actualiza registros mediante formularios de Django."""

    if modelo is Partido:
        Formulario = modelform_factory(
            modelo,
            form=PartidoFormBase,
            fields=campos,
        )
    elif modelo is Campeonato:
        Formulario = modelform_factory(modelo, form=CampeonatoReglamentoForm, fields=campos)
    else:
        Formulario = modelform_factory(
            modelo,
            fields=campos,
        )

    form = Formulario(
        request.POST or None,
        instance=instancia
    )

    if modelo in (Partido, Estadistica):
        opciones = {
            "id_campeonato": filtrar_por_propietario(Campeonato.objects.all(), request.user),
            "equipo_local": _equipos_permitidos(request.user),
            "equipo_visitante": _equipos_permitidos(request.user),
            "arbitro": filtrar_por_propietario(Arbitro.objects.all(), request.user),
            "cancha": filtrar_por_propietario(Cancha.objects.all(), request.user),
            "id_partido": partidos_permitidos(request.user),
            "id_jugador": Jugador.objects.filter(id_equipo__in=_equipos_permitidos(request.user)),
        }
        for campo, opciones_campo in opciones.items():
            if campo in form.fields:
                form.fields[campo].queryset = form.fields[campo].queryset.filter(pk__in=opciones_campo.values("pk"))

    if request.method == "POST":
        valido = form.is_valid()
        if valido and modelo is Estadistica:
            partido = form.cleaned_data["id_partido"]
            jugador = form.cleaned_data["id_jugador"]
            if jugador.id_equipo_id not in (partido.equipo_local_id, partido.equipo_visitante_id):
                form.add_error("id_jugador", "El jugador no pertenece a los equipos del partido.")
                valido = False
        if valido:
            try:
                with transaction.atomic():
                    if modelo is Campeonato and instancia is None:
                        propietario = obtener_propietario(request.user)
                        if propietario is None:
                            raise Http404
                        form.instance.administrador_propietario = propietario
                    form.save()

                _registrar_historial(request, modelo.__name__, ("Editar" if instancia is not None else "Crear"), 'Registro guardado correctamente.', form.instance)
                messages.success(
                    request,
                    "Registro guardado correctamente."
                )

                return redirect(nombre_url)

            except IntegrityError:
                messages.error(
                    request,
                    "No se pudo guardar el registro. "
                    "Comprueba los datos y las relaciones existentes."
                )
        else:
            messages.error(
                request,
                "No se pudo guardar el registro. "
                "Revisa los errores del formulario."
            )

    contexto.update({
        "form": form,
        "objeto": instancia,
        "editando": instancia is not None,
    })

    return render(request, plantilla, contexto)


def _eliminar_modelo(request, objeto, nombre_url, descripcion):
    """Elimina un registro y controla errores de integridad."""

    try:
        with transaction.atomic():
            objeto.delete()

        _registrar_historial(request, objeto.__class__.__name__, "Eliminar", f'{descripcion} eliminado correctamente.', objeto)
        messages.success(
            request,
            f"{descripcion} eliminado correctamente."
        )

    except IntegrityError:
        messages.error(
            request,
            f"No se pudo eliminar {descripcion.lower()} "
            "porque tiene registros relacionados."
        )

    return redirect(nombre_url)

def _total_equipos_inscritos(campeonato):
    """
    Cuenta los equipos inscritos sin duplicarlos.

    Considera:
    - Inscripciones mediante InscripcionEquipo.
    - Equipos asociados directamente mediante id_campeonato.
    """

    equipos_inscritos = set(
        InscripcionEquipo.objects.filter(
            campeonato=campeonato
        ).values_list("equipo_id", flat=True)
    )

    equipos_asociados = set(
        Equipo.objects.filter(
            id_campeonato=campeonato
        ).values_list("id_equipo", flat=True)
    )

    return len(equipos_inscritos | equipos_asociados)


# =========================================================
# CONTEXTO DEL INICIO
# =========================================================

def _contexto_inicio(usuario):
    """Prepara los datos generales para los paneles de inicio."""

    campeonatos = filtrar_por_propietario(Campeonato.objects.all(), usuario)
    equipos = _equipos_permitidos(usuario)
    jugadores = Jugador.objects.filter(id_equipo__in=equipos)
    partidos = partidos_permitidos(usuario)
    estadisticas = Estadistica.objects.filter(id_partido__in=partidos, id_jugador__in=jugadores)

    resumen = estadisticas.aggregate(
        total_goles=Sum("goles"),
        total_asistencias=Sum("asistencias"),
    )

    total_jugadores_estadisticas = (
        estadisticas
        .values("id_jugador")
        .distinct()
        .count()
    )

    goleadores = (
        estadisticas
        .values(
            "id_jugador",
            "id_jugador__nombre",
            "id_jugador__apellido",
            "id_jugador__id_equipo__nombre",
        )
        .annotate(goles=Sum("goles"))
        .filter(goles__gt=0)
        .order_by("-goles", "id_jugador__apellido")[:5]
    )

    asistidores = (
        estadisticas
        .values(
            "id_jugador",
            "id_jugador__nombre",
            "id_jugador__apellido",
            "id_jugador__id_equipo__nombre",
        )
        .annotate(asistencias=Sum("asistencias"))
        .filter(asistencias__gt=0)
        .order_by("-asistencias", "id_jugador__apellido")[:5]
    )

    sanciones_registradas = (
        estadisticas
        .select_related("id_jugador", "id_partido")
        .filter(
            Q(tarjetas_amarillas__gt=0)
            | Q(tarjetas_rojas__gt=0)
        )
        .order_by(
            "-id_partido__fecha",
            "-id_partido__hora"
        )[:10]
    )

    return {
        "total_campeonatos": campeonatos.count(),
        "total_equipos": equipos.count(),
        "total_jugadores": jugadores.count(),
        "total_partidos": partidos.count(),

        "campeonato_activo": campeonatos.first(),

        "equipos": (
            equipos
            .select_related("id_campeonato", "usuario_delegado")
            .order_by("nombre")
        ),

        "partidos": (
            partidos
            .select_related(
                "equipo_local",
                "equipo_visitante",
                "id_campeonato",
            )
            .order_by("-fecha", "-hora")
        ),

        "total_goles": resumen["total_goles"] or 0,
        "total_asistencias": resumen["total_asistencias"] or 0,

        "total_jugadores_estadisticas": (
            total_jugadores_estadisticas
        ),

        "goleadores": goleadores,
        "asistidores": asistidores,
        "sanciones": sanciones_registradas,
        
    }



@never_cache
def index(request):
    """Página principal pública y panel personalizado del delegado."""

    # Si es administrador, acceder a su panel.
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("indexadmin")

    # Información general visible para todos.
    contexto = _contexto_inicio(request.user)

    # Los visitantes sin sesión solamente ven información pública.
    if not request.user.is_authenticated:
        return render(request, "Index.html", contexto)

    # =========================================
    # EQUIPOS DEL DELEGADO
    # =========================================

    equipos_usuario = (
        _equipos_permitidos(request.user)
        .select_related("id_campeonato", "usuario_delegado")
        .order_by("nombre")
    )

    equipos_usuario_ids = set(
        equipos_usuario.values_list("id_equipo", flat=True)
    )

    contexto["equipos"] = equipos_usuario
    contexto["total_equipos"] = len(equipos_usuario_ids)

    # =========================================
    # JUGADORES DEL DELEGADO
    # =========================================

    jugadores_usuario = (
        Jugador.objects
        .filter(id_equipo__in=equipos_usuario_ids)
        .select_related("id_equipo")
        .order_by("apellido", "nombre")
    )

    contexto["jugadores"] = jugadores_usuario
    contexto["total_jugadores"] = jugadores_usuario.count()

    # =========================================
    # CAMPEONATOS DE SUS EQUIPOS
    # =========================================

    campeonatos_usuario = (
        filtrar_por_propietario(Campeonato.objects.all(), request.user)
        .filter(
            inscripciones__equipo__usuario_delegado=request.user
        )
        .distinct()
        .order_by("-fecha_inicio")
    )

    contexto["campeonatos"] = campeonatos_usuario
    contexto["total_campeonatos"] = campeonatos_usuario.count()

    # =========================================
    # PARTIDOS DE SUS EQUIPOS
    # =========================================

    partidos = (
        partidos_permitidos(request.user)
        .filter(
            Q(equipo_local__usuario_delegado=request.user)
            | Q(equipo_visitante__usuario_delegado=request.user)
        )
        .filter(estado__in=["en_juego", "finalizado"])
        .select_related(
            "id_campeonato",
            "equipo_local",
            "equipo_visitante",
            "jugador_destacado",
            "jugador_destacado__id_equipo",
        )
        .order_by("-fecha", "-hora")
        .distinct()
    )

    contexto["partidos"] = partidos
    contexto["total_partidos"] = partidos.count()

    # =========================================
    # ESTADÍSTICAS DE SUS JUGADORES
    # =========================================

    estadisticas = (
        Estadistica.objects
        .filter(
            id_jugador__in=jugadores_usuario,
            id_partido__in=partidos,
            id_partido__estado__in=["en_juego", "finalizado"],
        )
        .select_related(
            "id_jugador",
            "id_jugador__id_equipo",
            "id_partido",
            "id_partido__id_campeonato",
        )
    )

    resumen = estadisticas.aggregate(
        total_goles=Sum("goles"),
        total_asistencias=Sum("asistencias"),
    )

    contexto["estadisticas"] = estadisticas
    contexto["total_goles"] = resumen["total_goles"] or 0
    contexto["total_asistencias"] = resumen["total_asistencias"] or 0

    contexto["total_jugadores_estadisticas"] = (
        estadisticas.values("id_jugador").distinct().count()
    )

    # =========================================
    # GOLEADORES
    # =========================================

    contexto["goleadores"] = (
        estadisticas
        .values(
            "id_jugador",
            "id_jugador__nombre",
            "id_jugador__apellido",
            "id_jugador__id_equipo__nombre",
        )
        .annotate(goles=Sum("goles"))
        .filter(goles__gt=0)
        .order_by("-goles", "id_jugador__apellido")[:10]
    )

    # =========================================
    # ASISTIDORES
    # =========================================

    contexto["asistidores"] = (
        estadisticas
        .values(
            "id_jugador",
            "id_jugador__nombre",
            "id_jugador__apellido",
            "id_jugador__id_equipo__nombre",
        )
        .annotate(asistencias=Sum("asistencias"))
        .filter(asistencias__gt=0)
        .order_by("-asistencias", "id_jugador__apellido")[:10]
    )

    # =========================================
    # SANCIONES
    # =========================================

    sanciones = (
        estadisticas
        .filter(
            Q(tarjetas_amarillas__gt=0)
            | Q(tarjetas_rojas__gt=0)
        )
        .order_by("-id_partido__fecha", "-id_partido__hora")[:10]
    )

    contexto["sanciones"] = sanciones

    resumen_sanciones = sanciones.aggregate(
        total_amarillas=Sum("tarjetas_amarillas"),
        total_rojas=Sum("tarjetas_rojas"),
    )

    contexto["total_amarillas"] = (
        resumen_sanciones["total_amarillas"] or 0
    )
    contexto["total_rojas"] = (
        resumen_sanciones["total_rojas"] or 0
    )

    # =========================================
    # TABLAS DE POSICIONES
    # =========================================

    tablas_posiciones = []

    for campeonato in campeonatos_usuario:
        if campeonato.tipo != "liga":
            continue
        posiciones = _obtener_tabla_posiciones(
            campeonato,
            equipos_usuario_ids,
        )

        tablas_posiciones.append({
            "campeonato": campeonato,
            "equipos": posiciones,
        })

    contexto["tablas_posiciones"] = tablas_posiciones

    # =========================================
    # TÍTULOS GANADOS POR LOS EQUIPOS DEL DELEGADO
    # =========================================

    titulos_usuario = (
        filtrar_por_propietario(Campeonato.objects.all(), request.user)
        .filter(
            campeon__usuario_delegado=request.user,
            estado__iexact="finalizado",
        )
        .select_related("campeon")
        .order_by("-fecha_termino")
    )

    contexto["titulos"] = titulos_usuario
    contexto["total_titulos"] = titulos_usuario.count()
    

    # =========================================
    # BIENVENIDA
    # =========================================

    if not equipos_usuario_ids:
        messages.info(
            request,
            "¡Bienvenido a CHAMPMANAGER! Todavía no tienes equipos. "
            "Crea tu primer equipo para comenzar a registrar jugadores."
        )

    return render(request, "Index.html", contexto)


# =========================================================
# INICIO EXCLUSIVO DEL ADMINISTRADOR
# =========================================================
@admin_required
@never_cache
def indexadmin(request):
    """Página principal exclusiva del administrador."""

    contexto = _contexto_inicio(request.user)

    solicitudes_pendientes = (
        SolicitudCampeonato.objects.all()
        .filter(estado="pendiente", campeonato__administrador_propietario=obtener_propietario(request.user))
        .select_related("equipo", "campeonato", "usuario")
        .order_by("-fecha_solicitud")
    )

    contexto.update({
        "solicitudes_pendientes": solicitudes_pendientes[:5],
        "total_solicitudes_pendientes": solicitudes_pendientes.count(),
    })

    return render(request, "Indexadmin.html", contexto)


# =========================================================
# CAMPEONATOS
# =========================================================

@login_required(login_url="login")
def lista_campeonatos(request):
    """Muestra los campeonatos y sus inscripciones."""

    campeonatos_permitidos = filtrar_por_propietario(
        Campeonato.objects.all(),
        request.user    
    )

    campeonatos = list(
        campeonatos_permitidos.order_by("-fecha_inicio")
    )

    equipos_delegado = Equipo.objects.none()

    for campeonato in campeonatos:

        campeonato.total_equipos = _total_equipos_inscritos(
            campeonato
        )

        campeonato.cupos_disponibles = max(
            campeonato.cantidad_equipos - campeonato.total_equipos,
            0
        )

        campeonato.esta_completo = (
            campeonato.total_equipos >= campeonato.cantidad_equipos
        )

    if not request.user.is_staff:

        equipos_delegado = filtrar_por_propietario(Equipo.objects.all(), request.user).filter(
            usuario_delegado=request.user
        ).order_by("nombre")

        for campeonato in campeonatos:

            campeonato.equipos_inscritos_usuario = set(
                InscripcionEquipo.objects.filter(
                    equipo__in=equipos_delegado,
                    campeonato=campeonato
                ).values_list("equipo_id", flat=True)
            )

            campeonato.equipos_pendientes_usuario = set(
                SolicitudCampeonato.objects.filter(
                    equipo__in=equipos_delegado,
                    campeonato=campeonato,
                    estado="pendiente"
                ).values_list("equipo_id", flat=True)
            )

    for campeonato in campeonatos:
        if campeonato.tipo in ("copa", "grupos"):
            campeonato.equipos_copa = list(_equipos_copa(campeonato))
        if campeonato.tipo == "grupos":
            campeonato.grupos_guardados = list(campeonato.grupos.prefetch_related("integrantes__equipo"))
            campeonato.tablas_grupos = [_tabla_grupo(g) for g in campeonato.grupos_guardados]
            campeonato.eliminatorias_generadas = Partido.objects.filter(id_campeonato=campeonato).exclude(ronda="grupos").exists()
            campeonato.grupos_completos = bool(campeonato.tablas_grupos) and all(t["completa"] for t in campeonato.tablas_grupos)
            campeonato.grupos_formulario = [dict(nombre=chr(65+i), plazas=range(campeonato.equipos_por_grupo)) for i in range(campeonato.cantidad_equipos // campeonato.equipos_por_grupo)] if campeonato.equipos_por_grupo else []

    seleccionado = request.GET.get("programacion", "")
    torneo_programacion = next((c for c in campeonatos if str(c.pk) == seleccionado), None)
    partidos_programacion = Partido.objects.none()
    if torneo_programacion:
        partidos_programacion = Partido.objects.filter(id_campeonato=torneo_programacion).select_related(
            "equipo_local", "equipo_visitante", "arbitro", "cancha", "grupo"
        ).order_by("fecha", "hora", "pk")
    pagina_programacion = Paginator(partidos_programacion, 6).get_page(request.GET.get("pagina_programacion"))
    contexto = {
        "torneo_programacion": torneo_programacion,
        "pagina_programacion": pagina_programacion,
        "arbitros": filtrar_por_propietario(Arbitro.objects.all(), request.user).order_by("apellido", "nombre") if request.user.is_staff else [],
        "canchas": filtrar_por_propietario(Cancha.objects.all(), request.user).order_by("nombre") if request.user.is_staff else [],
        "campeonatos": campeonatos,
        "equipos_delegado": equipos_delegado,


        "total_campeonatos": campeonatos_permitidos.count(),

        "total_en_curso": campeonatos_permitidos.filter(
            Q(estado__iexact="en_curso")
            | Q(estado__iexact="en curso")
        ).count(),

        "total_planificados": campeonatos_permitidos.filter(
            Q(estado__iexact="planificacion")
            | Q(estado__iexact="planificación")
            | Q(estado__iexact="planificado")
        ).count(),

        "total_finalizados": campeonatos_permitidos.filter(
            estado__iexact="finalizado"
        ).count(),

    }

    return render(request, "Campeonatos.html", contexto)

@login_required(login_url="login")
@require_POST
def solicitar_campeonato(request, pk):
    """Permite al delegado solicitar la inscripción de uno de sus equipos."""

    if request.user.is_staff:
        messages.error(
            request,
            "Los administradores no necesitan solicitar inscripciones."
        )
        return redirect("campeonatos")

    campeonato = get_object_or_404(
        filtrar_por_propietario(Campeonato.objects.all(), request.user),
        pk=pk
    )

    equipo_id = request.POST.get("equipo")

    if not equipo_id:
        messages.error(
            request,
            "Debes seleccionar un equipo."
        )
        return redirect("campeonatos")

    equipo = get_object_or_404(
        filtrar_por_propietario(Equipo.objects.all(), request.user),
        pk=equipo_id,
        usuario_delegado=request.user
    )

    # Comprobar si el equipo ya está inscrito.
    if InscripcionEquipo.objects.filter(
        equipo=equipo,
        campeonato=campeonato
    ).exists():
        messages.warning(
            request,
            "Este equipo ya participa en el campeonato."
        )
        return redirect("campeonatos")

    # Comprobar si ya existe una solicitud.
    solicitud = SolicitudCampeonato.objects.filter(
        equipo=equipo,
        campeonato=campeonato
    ).first()

    if solicitud:

        if solicitud.estado == "pendiente":
            messages.warning(
                request,
                "Ya existe una solicitud pendiente para este equipo."
            )
            return redirect("campeonatos")

        if solicitud.estado == "aprobada":
            messages.warning(
                request,
                "Esta solicitud ya fue aprobada."
            )
            return redirect("campeonatos")

    # Comprobar la capacidad del campeonato.
    total_inscritos = _total_equipos_inscritos(campeonato)

    if total_inscritos >= campeonato.cantidad_equipos:
        messages.error(
            request,
            f"El campeonato {campeonato.nombre} "
            f"ya alcanzó su capacidad máxima de "
            f"{campeonato.cantidad_equipos} equipos."
        )
        return redirect("campeonatos")

    # Crear una solicitud nueva o reactivar una rechazada.
    if solicitud:

        solicitud.estado = "pendiente"
        solicitud.usuario = request.user
        solicitud.fecha_solicitud = timezone.now()

        solicitud.save(
            update_fields=[
                "estado",
                "usuario",
                "fecha_solicitud"
            ]
        )

    else:

        SolicitudCampeonato.objects.create(
            equipo=equipo,
            campeonato=campeonato,
            usuario=request.user,
            estado="pendiente"
        )

    _registrar_historial(request, 'Campeonato', 'Solicitar campeonato', f'Solicitud enviada correctamente para el equipo {equipo.nombre}.', equipo)
    messages.success(
        request,
        f"Solicitud enviada correctamente para el equipo {equipo.nombre}."
    )

    return redirect("campeonatos")


# =========================================================
# SOLICITUDES: PANEL DEL ADMINISTRADOR
# =========================================================

@admin_required
def lista_solicitudes(request):
    """Muestra las solicitudes de inscripción de los delegados."""

    solicitudes = (
        SolicitudCampeonato.objects.filter(
            campeonato__in=filtrar_por_propietario(Campeonato.objects.all(), request.user),
            equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user),
        )
        .select_related(
            "equipo",
            "campeonato",
            "usuario"
        )
        .order_by("-fecha_solicitud")
    )

    contexto = {
        "solicitudes": solicitudes,
        "total_solicitudes": solicitudes.count(),

        "total_pendientes": solicitudes.filter(
            estado="pendiente"
        ).count(),

        "total_aprobadas": solicitudes.filter(
            estado="aprobada"
        ).count(),

        "total_rechazadas": solicitudes.filter(
            estado="rechazada"
        ).count(),
    }

    return render(
        request,
        "solicitudes_campeonato.html",
        contexto
    )


@admin_required
@require_POST
def gestionar_solicitud(request, pk):
    """Aprueba o rechaza solicitudes respetando la capacidad del campeonato."""

    accion = request.POST.get("accion")

    try:

        with transaction.atomic():

            solicitud = get_object_or_404(
                SolicitudCampeonato.objects.filter(
                    campeonato__in=filtrar_por_propietario(Campeonato.objects.all(), request.user),
                    equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user),
                ).select_related(
                    "equipo",
                    "campeonato"
                ),
                pk=pk
            )

            if solicitud.estado != "pendiente":
                messages.warning(
                    request,
                    "Esta solicitud ya fue gestionada."
                )
                return redirect("solicitudes_campeonato")

            # =========================================
            # APROBAR SOLICITUD
            # =========================================

            if accion == "aprobar":

                campeonato = Campeonato.objects.select_for_update().get(
                    pk=solicitud.campeonato_id
                )

                ya_inscrito = InscripcionEquipo.objects.filter(
                    equipo=solicitud.equipo,
                    campeonato=campeonato
                ).exists()

                if not ya_inscrito:

                    total_inscritos = _total_equipos_inscritos(
                        campeonato
                    )

                    if total_inscritos >= campeonato.cantidad_equipos:

                        messages.error(
                            request,
                            "No se puede aprobar la solicitud. "
                            "El campeonato alcanzó su límite de "
                            f"{campeonato.cantidad_equipos} equipos."
                        )

                        return redirect("solicitudes_campeonato")

                    InscripcionEquipo.objects.create(
                        equipo=solicitud.equipo,
                        campeonato=campeonato
                    )

                solicitud.estado = "aprobada"

                solicitud.save(
                    update_fields=["estado"]
                )

                _registrar_historial(request, 'Solicitud', accion, f'El equipo {solicitud.equipo.nombre} fue inscrito en {campeonato.nombre}.', solicitud)
                messages.success(
                    request,
                    f"El equipo {solicitud.equipo.nombre} "
                    f"fue inscrito en {campeonato.nombre}."
                )

            # =========================================
            # RECHAZAR SOLICITUD
            # =========================================

            elif accion == "rechazar":

                solicitud.estado = "rechazada"

                solicitud.save(
                    update_fields=["estado"]
                )

                _registrar_historial(request, 'Solicitud', accion, 'La solicitud fue rechazada.', solicitud)
                messages.success(
                    request,
                    "La solicitud fue rechazada."
                )

            else:

                messages.error(
                    request,
                    "Acción no válida."
                )

    except IntegrityError:

        messages.error(
            request,
            "No se pudo gestionar la solicitud. "
            "Comprueba los datos e inténtalo nuevamente."
        )

    return redirect("solicitudes_campeonato")


# =========================================================
# CREAR, EDITAR Y ELIMINAR CAMPEONATOS
# =========================================================


@admin_required
def crear_campeonato(request):
    """Registra un campeonato nuevo y valida su formato."""

    contexto = {
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("-fecha_inicio"),
    }

    if request.method == "POST":
        tipo = request.POST.get("tipo", "").strip()
        cantidad = request.POST.get("cantidad_equipos", "").strip()

        # Validar tipo de campeonato.
        if tipo not in ["copa", "liga", "grupos"]:
            messages.error(
                request,
                "Debes seleccionar un tipo de campeonato válido."
            )
            return render(request, "crear_campeonatos.html", contexto)

        # Validar que la cantidad sea un entero.
        try:
            cantidad = int(cantidad)
        except (TypeError, ValueError):
            messages.error(
                request,
                "La cantidad de equipos debe ser un número entero."
            )
            return render(request, "crear_campeonatos.html", contexto)

        # Validaciones para Copa.
        if tipo == "copa" and cantidad not in [2, 4, 8, 16, 32]:
            messages.error(
                request,
                "Una Copa debe tener 2, 4, 8, 16 o 32 equipos."
            )
            return render(request, "crear_campeonatos.html", contexto)

        # Validaciones para Liga.
        if tipo == "liga" and not 2 <= cantidad <= 64:
            messages.error(
                request,
                "Una Liga debe tener entre 2 y 64 equipos."
            )
            return render(request, "crear_campeonatos.html", contexto)

    return _guardar_modelo(
        request,
        Campeonato,
        [
            "nombre",
            "fecha_inicio",
            "fecha_termino",
            "estado",
            "tipo",
            "cantidad_equipos",
            "modalidad",
            "minimo_jugadores",
            "diferencia_reglamentaria",
            "equipos_por_grupo",
            "clasificados_por_grupo",
            "limite_sustituciones",
            "permitir_reingreso",
            "minutos_tiempo",
            "minutos_alargue",
        ],
        "crear_campeonatos.html",
        contexto,
        "campeonatos",
    )



RONDAS_COPA = {32: "dieciseisavos", 16: "octavos", 8: "cuartos", 4: "semifinal", 2: "final"}


def _equipos_copa(campeonato):
    return Equipo.objects.filter(Q(inscripciones__campeonato=campeonato) | Q(id_campeonato=campeonato), administrador_propietario_id=campeonato.administrador_propietario_id).distinct().order_by("nombre", "pk")


def _cantidad_eliminatoria(c):
    return c.cantidad_equipos if c.tipo == "copa" else c.cantidad_equipos // c.equipos_por_grupo * c.clasificados_por_grupo


def _es_eliminatoria(p):
    return p.id_campeonato.tipo in ("copa", "grupos") and p.ronda not in ("liga", "grupos")


def _rondas_copa(campeonato):
    partidos = {p.numero_partido: p for p in Partido.objects.filter(id_campeonato=campeonato).exclude(ronda="grupos").select_related("equipo_local", "equipo_visitante", "equipo_clasificado")}
    cantidad, inicio = _cantidad_eliminatoria(campeonato), 1
    rondas = []
    while cantidad in RONDAS_COPA:
        n = cantidad // 2
        rondas.append({"nombre": dict(Partido.RONDAS)[RONDAS_COPA[cantidad]], "encuentros": [{"numero": i, "partido": partidos.get(i)} for i in range(inicio, inicio+n)]})
        inicio += n
        cantidad //= 2
    return rondas


@admin_required
@require_POST
def sortear_grupos(request, pk):
    import random
    with transaction.atomic():
        c = get_object_or_404(filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user), pk=pk)
        equipos = list(_equipos_copa(c).values_list("pk", flat=True))
        n, tam, clas = c.cantidad_equipos, c.equipos_por_grupo, c.clasificados_por_grupo
        if (c.tipo != "grupos" or c.estado == "finalizado" or c.fixture_generado or c.grupos.exists()
                or Partido.objects.filter(id_campeonato=c).exists() or len(equipos) != n
                or not (6 <= n <= 64 and tam in (3,4,6,8) and n % tam == 0 and n // tam >= 2
                        and clas in (1,2,4) and clas < tam and n // tam * clas in (2,4,8,16,32))):
            messages.error(request, "El campeonato debe estar completo, con formato válido y sin sorteo previo.")
            return redirect("campeonatos")
        modo = request.POST.get("modo")
        if modo == "manual":
            try:
                orden = [int(x) for x in request.POST.getlist("equipo")]
            except ValueError:
                orden = []
            if len(orden) != n or set(orden) != set(equipos):
                messages.error(request, "Selecciona cada equipo inscrito exactamente una vez.")
                return redirect("campeonatos")
        elif modo == "sorteo":
            orden = equipos[:]
            random.SystemRandom().shuffle(orden)
        else:
            messages.error(request, "Modalidad inválida.")
            return redirect("campeonatos")
        for i in range(n // tam):
            grupo = GrupoCampeonato.objects.create(campeonato=c, nombre=chr(65+i))
            IntegranteGrupo.objects.bulk_create([IntegranteGrupo(grupo=grupo, campeonato=c, equipo_id=e) for e in orden[i*tam:(i+1)*tam]])
        _registrar_historial(request, "Campeonato", "Sortear grupos", "Grupos asignados correctamente.", c)
    messages.success(request, "Grupos asignados correctamente. La generación de partidos es el siguiente paso.")
    return redirect("campeonatos")


@admin_required
@require_POST
def generar_llaves_copa(request, pk):
    import random
    with transaction.atomic():
        copa = get_object_or_404(filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user), pk=pk)
        equipos = list(_equipos_copa(copa).values_list("pk", flat=True))
        if copa.tipo != "copa" or copa.cantidad_equipos not in RONDAS_COPA or copa.fixture_generado or copa.estado == "finalizado" or Partido.objects.filter(id_campeonato=copa).exists() or len(equipos) != copa.cantidad_equipos:
            messages.error(request, "La Copa debe estar completa y sin partidos previos.")
            return redirect("campeonatos")
        modo = request.POST.get("modo")
        if modo == "manual":
            try:
                orden = [int(x) for x in request.POST.getlist("equipo")]
            except ValueError:
                orden = []
            if len(orden) != len(equipos) or set(orden) != set(equipos):
                messages.error(request, "Selecciona cada equipo exactamente una vez.")
                return redirect("campeonatos")
        elif modo == "sorteo":
            orden = equipos[:]
            random.SystemRandom().shuffle(orden)
        else:
            messages.error(request, "Modalidad inválida.")
            return redirect("campeonatos")
        Partido.objects.bulk_create([Partido(id_campeonato=copa, fecha=copa.fecha_inicio, ronda=RONDAS_COPA[len(orden)], numero_partido=i//2+1, equipo_local_id=orden[i], equipo_visitante_id=orden[i+1]) for i in range(0,len(orden),2)])
        copa.fixture_generado = True
        copa.save(update_fields=["fixture_generado"])
    _registrar_historial(request, 'Campeonato', 'Generar llaves copa', 'Llaves de Copa generadas correctamente.', copa)
    messages.success(request, "Llaves de Copa generadas correctamente.")
    return redirect("campeonatos")


def _avanzar_copa(partido):
    copa = Campeonato.objects.select_for_update().get(pk=partido.id_campeonato_id)
    if not _es_eliminatoria(partido) or partido.estado != "finalizado":
        return
    ganador = partido.equipo_clasificado_id
    if partido.resultado_local != partido.resultado_visitante:
        ganador = partido.equipo_local_id if partido.resultado_local > partido.resultado_visitante else partido.equipo_visitante_id
    if ganador not in (partido.equipo_local_id, partido.equipo_visitante_id):
        return
    partido.equipo_clasificado_id = ganador
    partido.save(update_fields=["equipo_clasificado"])
    if not copa.fixture_generado or not partido.numero_partido or partido.ronda == "final":
        return
    cantidad, inicio = _cantidad_eliminatoria(copa), 1
    while cantidad in RONDAS_COPA and RONDAS_COPA[cantidad] != partido.ronda:
        inicio += cantidad//2
        cantidad //= 2
    if cantidad not in RONDAS_COPA or cantidad <= 2:
        return
    indice = partido.numero_partido - inicio
    if not 0 <= indice < cantidad//2:
        return
    primero = inicio + (indice//2)*2
    previos = list(Partido.objects.filter(id_campeonato=copa, ronda=partido.ronda, numero_partido__in=[primero, primero+1], estado="finalizado").order_by("numero_partido"))
    if len(previos) != 2 or not all(p.equipo_clasificado_id for p in previos):
        return
    siguiente, _ = Partido.objects.get_or_create(id_campeonato=copa, ronda=RONDAS_COPA[cantidad//2], numero_partido=inicio+cantidad//2+indice//2, defaults={ "fecha": min(copa.fecha_termino, max(p.fecha for p in previos)+timezone.timedelta(days=1)), "equipo_local_id": previos[0].equipo_clasificado_id, "equipo_visitante_id": previos[1].equipo_clasificado_id})
    for anterior, posicion in zip(previos, ("local", "visitante")):
        anterior.siguiente_partido = siguiente
        anterior.siguiente_posicion = posicion
        anterior.save(update_fields=["siguiente_partido", "siguiente_posicion"])


@admin_required
@require_POST
def resolver_desempate_grupo(request, pk):
    import random
    with transaction.atomic():
        referencia = get_object_or_404(GrupoCampeonato.objects.filter(campeonato__in=filtrar_por_propietario(Campeonato.objects.all(), request.user)), pk=pk)
        c = get_object_or_404(filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user), pk=referencia.campeonato_id)
        grupo = get_object_or_404(GrupoCampeonato.objects.select_for_update(), pk=pk, campeonato=c)
        tabla = _tabla_grupo(grupo)
        if (c.tipo != 'grupos' or c.estado == 'finalizado' or not tabla['completa']
                or not tabla['pendientes'] or Partido.objects.filter(id_campeonato=c).exclude(ronda='grupos').exists()):
            messages.error(request, 'No hay desempates disponibles para sortear.')
            return redirect('campeonatos')
        ordenes = dict(grupo.desempates.get('ordenes', {})) if grupo.desempates.get('firma') == tabla['firma'] else {}
        for ids in tabla['pendientes']:
            ordenes[','.join(map(str, ids))] = random.SystemRandom().sample(ids, len(ids))
        grupo.desempates = {'firma': tabla['firma'], 'ordenes': ordenes}
        grupo.save(update_fields=['desempates'])
        nombres = {f['equipo'].pk: f['equipo'].nombre for f in tabla['posiciones']}
        detalle = '; '.join(' > '.join(nombres[i] for i in orden) for orden in ordenes.values())
        _registrar_historial(request, 'Campeonato', 'Desempate por sorteo', f'Grupo {grupo.nombre}: {detalle}', c)
    messages.success(request, 'Desempate por sorteo registrado.')
    return redirect('campeonatos')


@admin_required
@require_POST
def generar_eliminatorias_grupos(request, pk):
    import random
    with transaction.atomic():
        c = get_object_or_404(filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user), pk=pk)
        partidos = Partido.objects.filter(id_campeonato=c)
        grupos = list(c.grupos.order_by("nombre"))
        k = c.clasificados_por_grupo
        if (c.tipo != "grupos" or not c.fixture_generado or c.estado == "finalizado"
                or partidos.exclude(ronda="grupos").exists() or len(grupos) < 2
                or len(grupos)*c.equipos_por_grupo != c.cantidad_equipos
                or k not in (1,2,4) or k >= c.equipos_por_grupo
                or len(grupos)*k not in RONDAS_COPA):
            messages.error(request, "No corresponde generar eliminatorias.")
            return redirect("campeonatos")
        tablas = [_tabla_grupo(g) for g in grupos]
        if not all(t["completa"] for t in tablas):
            messages.error(request, "Finaliza todos los partidos de grupos.")
            return redirect("campeonatos")
        if any(f["empate_pendiente"] for t in tablas for f in t["posiciones"]):
            messages.error(request, "Hay igualdades absolutas pendientes de resolución.")
            return redirect("campeonatos")
        clasificados = [[f["equipo"].pk for f in t["posiciones"][:k]] for t in tablas]
        cruces = []
        # Grupos vecinos; primeros contra últimos clasificados del otro grupo.
        for a,b in zip(clasificados[::2], clasificados[1::2]):
            cruces.extend(zip(a, reversed(b)))
        # Separar los cruces recíprocos en mitades distintas del cuadro.
        cruces = cruces[::2] + cruces[1::2] if k > 1 else cruces
        fecha = min(c.fecha_termino, max(p.fecha for p in partidos)+timezone.timedelta(days=1))
        Partido.objects.bulk_create([Partido(id_campeonato=c, ronda=RONDAS_COPA[len(grupos)*k], numero_partido=i+1, fecha=fecha, equipo_local_id=a, equipo_visitante_id=b) for i,(a,b) in enumerate(cruces)])
        _registrar_historial(request, "Campeonato", "Generar eliminatorias", "Llaves generadas según clasificación de grupos.", c)
    messages.success(request, "Eliminatorias generadas. Configura la programación.")
    return redirect("campeonatos")


@admin_required
@require_POST
def generar_fixture_grupos(request, pk):
    try:
        with transaction.atomic():
            c = get_object_or_404(filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user), pk=pk)
            grupos = list(c.grupos.prefetch_related("integrantes").order_by("nombre"))
            tam = c.equipos_por_grupo
            if (c.tipo != "grupos" or c.estado == "finalizado" or c.fixture_generado
                    or Partido.objects.filter(id_campeonato=c).exists()
                    or tam not in (3, 4, 6, 8) or len(grupos) < 2
                    or len(grupos)*tam != c.cantidad_equipos):
                raise ValueError("Se requiere un sorteo válido y sin partidos previos.")
            listas = [list(g.integrantes.all()) for g in grupos]
            ids = [i.equipo_id for lista in listas for i in lista]
            if (any(len(lista) != tam for lista in listas)
                    or any(i.campeonato_id != c.pk for lista in listas for i in lista)
                    or len(set(ids)) != c.cantidad_equipos
                    or set(ids) != set(_equipos_copa(c).values_list("pk", flat=True))):
                raise ValueError("Los integrantes del sorteo no coinciden con los inscritos.")
            jornadas = tam if tam % 2 else tam - 1
            if c.fecha_inicio + timezone.timedelta(weeks=jornadas-1) > c.fecha_termino:
                raise ValueError("Amplía las fechas para programar todas las jornadas semanales.")
            partidos = []
            for grupo, lista in zip(grupos, listas):
                rotacion = sorted(i.equipo_id for i in lista)
                if tam % 2:
                    rotacion.append(None)
                for j in range(jornadas):
                    for k in range(len(rotacion)//2):
                        a, b = rotacion[k], rotacion[-k-1]
                        if a is None or b is None:
                            continue
                        if (j+k)%2:
                            a,b = b,a
                        partidos.append(Partido(id_campeonato=c, grupo=grupo, ronda="grupos",
                            jornada=j+1, numero_partido=len(partidos)+1,
                            fecha=c.fecha_inicio+timezone.timedelta(weeks=j),
                            equipo_local_id=a, equipo_visitante_id=b))
                    rotacion = [rotacion[0], rotacion[-1], *rotacion[1:-1]]
            Partido.objects.bulk_create(partidos)
            c.fixture_generado = True
            c.save(update_fields=["fixture_generado"])
            _registrar_historial(request, "Campeonato", "Generar fixture grupos", f"{len(partidos)} partidos generados.", c)
        messages.success(request, f"Fixture generado: {len(partidos)} partidos en {jornadas} jornadas.")
    except (ValueError, IntegrityError) as error:
        messages.error(request, str(error) if isinstance(error, ValueError) else "No se pudo guardar el fixture.")
    return redirect(f"{reverse('campeonatos')}?programacion={pk}#programacion")


@admin_required
@require_POST
def generar_fixture_liga(request, pk):
    """
    Genera automáticamente el fixture de una Liga:
    - Todos contra todos.
    - Primera y segunda rueda.
    - Localías invertidas en la segunda rueda.
    - Una semana de diferencia entre jornadas.
    """

    try:
        with transaction.atomic():

            campeonato = get_object_or_404(
                filtrar_por_propietario(Campeonato.objects.select_for_update(), request.user),
                pk=pk
            )

            # Verificar que sea una Liga.
            if campeonato.tipo != "liga":
                messages.error(
                    request,
                    "El fixture automático solamente está disponible para Ligas."
                )
                return redirect("campeonatos")

            # Evitar generar el fixture dos veces.
            if campeonato.fixture_generado:
                messages.warning(
                    request,
                    "El fixture de esta Liga ya fue generado."
                )
                return redirect("campeonatos")

            if Partido.objects.filter(
                id_campeonato=campeonato
            ).exists():
                messages.error(
                    request,
                    "Este campeonato ya tiene partidos registrados. "
                    "No se puede generar el fixture automáticamente."
                )
                return redirect("campeonatos")

            # Obtener equipos inscritos o asociados directamente.
            equipos = list(
                Equipo.objects.filter(
                    Q(inscripciones__campeonato=campeonato)
                    | Q(id_campeonato=campeonato)
                )
                .distinct()
                .order_by("nombre")
            )

            total_equipos = len(equipos)

            # Validar cantidad de equipos.
            if total_equipos != campeonato.cantidad_equipos:
                messages.error(
                    request,
                    f"No se puede generar el fixture. "
                    f"Se necesitan {campeonato.cantidad_equipos} equipos "
                    f"y actualmente hay {total_equipos} inscritos."
                )
                return redirect("campeonatos")

            # Preparar equipos. Si es impar, agregar una fecha libre.
            participantes = equipos.copy()

            if total_equipos % 2 != 0:
                participantes.append(None)

            total_jornadas_por_rueda = len(participantes) - 1
            partidos_por_jornada = len(participantes) // 2

            partidos_creados = []
            numero_partido = 1

            # Generar las dos ruedas.
            for rueda in range(2):

                rotacion = participantes.copy()

                for jornada in range(total_jornadas_por_rueda):

                    numero_jornada = (
                        rueda * total_jornadas_por_rueda
                        + jornada
                        + 1
                    )

                    fecha_partido = (
                        campeonato.fecha_inicio
                        + timezone.timedelta(
                            weeks=numero_jornada - 1
                        )
                    )

                    if fecha_partido > campeonato.fecha_termino:
                        raise ValueError(
                            "Las fechas del campeonato no alcanzan "
                            "para programar todas las jornadas. "
                            "Amplía la fecha de término."
                        )

                    for indice in range(partidos_por_jornada):

                        equipo_a = rotacion[indice]
                        equipo_b = rotacion[-(indice + 1)]

                        # Un equipo libre no genera partido.
                        if equipo_a is None or equipo_b is None:
                            continue

                        # Alternar localías en la primera rueda.
                        if (jornada + indice) % 2 == 0:
                            local = equipo_a
                            visitante = equipo_b
                        else:
                            local = equipo_b
                            visitante = equipo_a

                        # Segunda rueda: invertir local y visitante.
                        if rueda == 1:
                            local, visitante = visitante, local

                        partidos_creados.append(
                            Partido(
                                fecha=fecha_partido,
                                hora=None,
                                ronda="liga",
                                numero_partido=numero_partido,
                                jornada=numero_jornada,
                                es_vuelta=(rueda == 1),
                                resultado_local=0,
                                resultado_visitante=0,
                                estado="programado",
                                periodo="primer_tiempo",
                                id_campeonato=campeonato,
                                equipo_local=local,
                                equipo_visitante=visitante,
                            )
                        )

                        numero_partido += 1

                    # Rotación del sistema todos contra todos.
                    rotacion = [
                        rotacion[0],
                        rotacion[-1],
                        *rotacion[1:-1],
                    ]

            # Guardar todos los encuentros.
            Partido.objects.bulk_create(partidos_creados)

            # Marcar el fixture como generado.
            campeonato.fixture_generado = True
            campeonato.save(
                update_fields=["fixture_generado"]
            )

        _registrar_historial(request, 'Campeonato', 'Generar fixture liga', f'Fixture generado correctamente. Se crearon {len(partidos_creados)} partidos en {total_jornadas_por_rueda * 2} jornadas.', campeonato)
        messages.success(
            request,
            f"Fixture generado correctamente. "
            f"Se crearon {len(partidos_creados)} partidos "
            f"en {total_jornadas_por_rueda * 2} jornadas."
        )

    except ValueError as error:
        messages.error(request, str(error))

    except IntegrityError:
        messages.error(
            request,
            "Ocurrió un problema al guardar el fixture. "
            "No se realizaron cambios."
        )

    return redirect("campeonatos")


@admin_required
def editar_campeonato(request, pk):
    """Actualiza un campeonato y valida su capacidad."""

    campeonato = get_object_or_404(
        filtrar_por_propietario(Campeonato.objects.all(), request.user),
        pk=pk
    )

    Formulario = modelform_factory(
        Campeonato,
        form=CampeonatoReglamentoForm,
        fields=[
            "nombre",
            "fecha_inicio",
            "fecha_termino",
            "estado",
            "tipo",
            "cantidad_equipos",
            "modalidad",
            "minimo_jugadores",
            "diferencia_reglamentaria",
            "equipos_por_grupo",
            "clasificados_por_grupo",
            "limite_sustituciones",
            "permitir_reingreso",
            "minutos_tiempo",
            "minutos_alargue",
        ]
    )

    formulario = Formulario(
        request.POST or None,
        instance=campeonato
    )

    if request.method == "POST" and formulario.is_valid():

        nueva_capacidad = formulario.cleaned_data["cantidad_equipos"]

        total_inscritos = _total_equipos_inscritos(
            campeonato
        )

        if nueva_capacidad < total_inscritos:

            formulario.add_error(
                "cantidad_equipos",
                f"No puedes establecer una capacidad de "
                f"{nueva_capacidad} equipos porque actualmente "
                f"hay {total_inscritos} equipos inscritos."
            )

        else:

            try:

                with transaction.atomic():
                    formulario.save()

                _registrar_historial(request, 'Campeonato', 'Editar campeonato', 'El campeonato se actualizó correctamente.', formulario.instance)
                messages.success(
                    request,
                    "El campeonato se actualizó correctamente."
                )

                return redirect("campeonatos")

            except IntegrityError:

                messages.error(
                    request,
                    "No se pudo actualizar el campeonato. "
                    "Comprueba los datos y las relaciones existentes."
                )

    contexto = {
        "form": formulario,
        "campeonato": campeonato,
        "objeto": campeonato,
        "editando": True,
    }

    return render(
        request,
        "editar_campeonatos.html",
        contexto
    )


@admin_required
@require_POST
def eliminar_campeonato(request, pk):
    """Elimina un campeonato mediante POST."""

    campeonato = get_object_or_404(
        filtrar_por_propietario(Campeonato.objects.all(), request.user),
        pk=pk
    )

    return _eliminar_modelo(
        request,
        campeonato,
        "campeonatos",
        "Campeonato",
    )


# =========================================================
# EQUIPOS
# =========================================================


@login_required(login_url="login")
def lista_equipos(request):
    """Muestra los equipos y sus campeonatos inscritos."""

    equipos = _equipos_permitidos(request.user)

    equipos = list(
        equipos
        .select_related("id_campeonato", "usuario_delegado")
        .annotate(
            total_jugadores=Count("jugador", distinct=True)
        )
        .order_by("nombre")
    )

    # Obtener las inscripciones de los equipos.
    inscripciones = (
        InscripcionEquipo.objects
        .filter(equipo__in=equipos, campeonato__administrador_propietario=obtener_propietario(request.user))
        .select_related("equipo", "campeonato")
        .order_by("campeonato__nombre")
    )

    # Agrupar los campeonatos por equipo.
    campeonatos_por_equipo = {}

    for inscripcion in inscripciones:
        equipo_id = inscripcion.equipo_id

        if equipo_id not in campeonatos_por_equipo:
            campeonatos_por_equipo[equipo_id] = []

        campeonatos_por_equipo[equipo_id].append(
            inscripcion.campeonato
        )

    # Entregar los campeonatos asociados a cada equipo.
    for equipo in equipos:

        campeonatos_equipo = campeonatos_por_equipo.get(
            equipo.pk,
            []
        )

        # Compatibilidad con equipos que tengan un campeonato
        # asociado directamente mediante id_campeonato.
        if equipo.id_campeonato_id and equipo.id_campeonato.administrador_propietario_id == equipo.administrador_propietario_id:
            if not any(
                campeonato.pk == equipo.id_campeonato_id
                for campeonato in campeonatos_equipo
            ):
                campeonatos_equipo.append(equipo.id_campeonato)

        equipo.campeonatos_inscritos = campeonatos_equipo

    contexto = {
        "equipos": equipos,
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),
        "total_equipos": len(equipos),

        "total_jugadores": Jugador.objects.filter(
            id_equipo__in=equipos
        ).count(),

        "total_campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).count(),
    }

    return render(request, "equipos.html", contexto)



def _equipos_permitidos(usuario):
    equipos = filtrar_por_propietario(Equipo.objects.all(), usuario)
    return equipos if usuario.is_staff else equipos.filter(usuario_delegado=usuario)


class EquipoIdentidadForm(forms.ModelForm):
    escudo = forms.FileField(required=False)
    quitar_escudo = forms.BooleanField(required=False)

    class Meta:
        model = Equipo
        fields = ["nombre", "color_camiseta"]

    def clean_escudo(self):
        archivo = self.cleaned_data.get("escudo")
        return _procesar_escudo(archivo) if archivo else None

    def clean(self):
        datos = super().clean()
        if datos.get("escudo") and datos.get("quitar_escudo"):
            raise ValidationError("Selecciona subir o quitar el escudo, no ambos.")
        return datos


def _guardar_identidad_equipo(request, equipo=None):
    propietario = obtener_propietario(request.user)
    if propietario is None:
        raise Http404
    editando = equipo is not None
    form = EquipoIdentidadForm(request.POST if request.method == "POST" else None,
                               request.FILES if request.method == "POST" else None, instance=equipo)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                objeto = form.save(commit=False)
                if not editando:
                    objeto.administrador_propietario = propietario
                    objeto.usuario_delegado = request.user
                    objeto.delegado = (request.user.get_full_name().strip() or request.user.username)[:100]
                    objeto.save()
                else:
                    bloqueado = get_object_or_404(_equipos_permitidos(request.user).select_for_update(), pk=equipo.pk)
                    if not request.user.is_staff and bloqueado.usuario_delegado_id != request.user.pk:
                        return HttpResponse("No tienes permiso.", status=403)
                    objeto.save(update_fields=["nombre", "color_camiseta"])
                if form.cleaned_data.get("escudo"):
                    EscudoEquipo.objects.update_or_create(equipo=objeto, defaults={"imagen": form.cleaned_data["escudo"]})
                elif form.cleaned_data.get("quitar_escudo"):
                    EscudoEquipo.objects.filter(equipo=objeto).delete()
                _registrar_historial(request, "Equipo", "Editar equipo" if editando else "Crear equipo", objeto.nombre, objeto)
            messages.success(request, "Equipo guardado correctamente.")
            return redirect("equipos")
        except IntegrityError:
            messages.error(request, "No se pudo guardar el equipo.")
    return render(request, "editar_equipos.html" if editando else "crear_equipos.html", {"form": form, "equipo": equipo, "editando": editando, "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre")})


@login_required(login_url="login")
def crear_equipo(request):
    return _guardar_identidad_equipo(request)


@login_required(login_url="login")
def editar_equipo(request, pk):
    equipo = get_object_or_404(filtrar_por_propietario(Equipo.objects.all(), request.user), pk=pk)
    if not request.user.is_staff and equipo.usuario_delegado_id != request.user.pk:
        messages.error(request, "No tienes permiso para editar este equipo.")
        return redirect("equipos")
    return _guardar_identidad_equipo(request, equipo)


@login_required(login_url="login")
@require_POST
def eliminar_equipo(request, pk):
    """Permite eliminar equipos al administrador o a su delegado."""

    equipo = get_object_or_404(_equipos_permitidos(request.user), pk=pk)

    return _eliminar_modelo(
        request,
        equipo,
        "equipos",
        "Equipo",
    )


# =========================================================
# JUGADORES
# =========================================================

@login_required(login_url="login")
def lista_jugadores(request):
    """
    Muestra los jugadores con búsqueda y paginación.
    El administrador ve todos los jugadores.
    Cada delegado ve únicamente sus propios jugadores.
    """

    equipos = _equipos_permitidos(request.user)
    jugadores = Jugador.objects.filter(id_equipo__in=equipos)

    # TOTAL DE JUGADORES DEL USUARIO
    total_jugadores = jugadores.count()

    # BUSCADOR POR NOMBRE, APELLIDO O EQUIPO
    busqueda = request.GET.get("q", "").strip()

    if busqueda:
        jugadores = jugadores.filter(
            Q(nombre__icontains=busqueda)
            | Q(apellido__icontains=busqueda)
            | Q(id_equipo__nombre__icontains=busqueda)
        )

    # ORDENAMIENTO Y OPTIMIZACIÓN
    jugadores = (
        jugadores
        .select_related("id_equipo")
        .order_by("apellido", "nombre")
    )

    # PAGINACIÓN: 6 JUGADORES POR PÁGINA
    paginador = Paginator(jugadores, 6)

    numero_pagina = request.GET.get("page")

    page_obj = paginador.get_page(numero_pagina)

    contexto = {
        "jugadores": page_obj.object_list,
        "page_obj": page_obj,
        "equipos": equipos.order_by("nombre"),
        "total_jugadores": total_jugadores,
        "busqueda": busqueda,
    }

    return render(
        request,
        "jugadores.html",
        contexto
    )


class JugadorRutForm(forms.ModelForm):
    rut = forms.CharField(max_length=20, required=True)

    class Meta:
        model = Jugador
        fields = ["nombre", "apellido", "rut", "id_equipo"]

    def clean_rut(self):
        return normalizar_rut(self.cleaned_data["rut"])

    def clean(self):
        datos = super().clean()
        rut, equipo = datos.get("rut"), datos.get("id_equipo")
        if rut and equipo and Jugador.objects.filter(rut=rut, id_equipo=equipo).exclude(pk=self.instance.pk).exists():
            self.add_error("rut", "Este RUT ya está registrado en el equipo.")
        return datos


@login_required(login_url="login")
def crear_jugador(request):
    """Permite registrar jugadores en los equipos propios del delegado."""

    equipos = _equipos_permitidos(request.user)

    Formulario = JugadorRutForm

    formulario = Formulario(request.POST if request.method == "POST" else None)

    formulario.fields["id_equipo"].queryset = equipos.order_by("nombre")

    if request.method == "POST" and formulario.is_valid():

        try:
            with transaction.atomic():
                formulario.save()

            _registrar_historial(request, 'Jugador', 'Crear jugador', 'Jugador registrado correctamente.', formulario.instance)
            messages.success(
                request,
                "Jugador registrado correctamente."
            )

            return redirect("jugadores")

        except IntegrityError:
            messages.error(
                request,
                "No se pudo registrar el jugador. Comprueba los datos."
            )

    contexto = {
        "form": formulario,
        "equipos": equipos.order_by("nombre"),
        "editando": False,
    }

    return render(request, "crear_jugador.html", contexto)


@login_required(login_url="login")
def editar_jugador(request, pk):
    """Permite editar jugadores propios o cualquier jugador al administrador."""

    equipos = _equipos_permitidos(request.user)
    jugador = get_object_or_404(Jugador, pk=pk, id_equipo__in=equipos)

    Formulario = JugadorRutForm

    formulario = Formulario(
        request.POST if request.method == "POST" else None,
        instance=jugador
    )

    formulario.fields["id_equipo"].queryset = equipos.order_by("nombre")

    if request.method == "POST" and formulario.is_valid():

        try:
            with transaction.atomic():
                formulario.save()

            _registrar_historial(request, 'Jugador', 'Editar jugador', 'Jugador actualizado correctamente.', formulario.instance)
            messages.success(
                request,
                "Jugador actualizado correctamente."
            )

            return redirect("jugadores")

        except IntegrityError:
            messages.error(
                request,
                "No se pudo actualizar el jugador."
            )

    contexto = {
        "form": formulario,
        "jugador": jugador,
        "equipos": equipos.order_by("nombre"),
        "editando": True,
    }

    return render(request, "editar_jugador.html", contexto)


@login_required(login_url="login")
@require_POST
def eliminar_jugador(request, pk):
    """Permite eliminar jugadores propios o cualquier jugador al administrador."""

    jugador = get_object_or_404(Jugador, pk=pk, id_equipo__in=_equipos_permitidos(request.user))

    return _eliminar_modelo(
        request,
        jugador,
        "jugadores",
        "Jugador",
    )




# =========================================================
# PARTIDOS
# =========================================================

def _en_cancha(partido, jugador):
    return (not partido.id_campeonato.modalidad or
            jugador.pk in partido.alineacion.get(str(jugador.id_equipo_id), {}).get("activos", []))


def _jugador_expulsado(partido, jugador):
    return Estadistica.objects.filter(id_partido=partido, id_jugador=jugador).filter(
        Q(tarjetas_rojas__gt=0) | Q(tarjetas_amarillas__gte=2)
    ).exists() or EventoPartido.objects.filter(partido=partido, jugador=jugador, tipo="tarjeta_roja").exists()


def _rotacion_penales(jugadores, lanzamientos, equipo_id):
    """Reconstruye los ciclos por equipo sin modificar el historial."""
    habilitados = {j.pk for j in jugadores}
    usados = set()
    ronda = 1
    for lanzamiento in sorted(lanzamientos, key=lambda l: l.orden):
        if lanzamiento.equipo_id != equipo_id:
            continue
        if lanzamiento.jugador_id in habilitados:
            usados.add(lanzamiento.jugador_id)
        if habilitados and usados == habilitados:
            usados.clear()
            ronda += 1
    return [j for j in jugadores if j.pk not in usados], len(usados), ronda


@login_required(login_url="login")
def lista_partidos(request):
    """
    El administrador puede consultar todos los partidos.
    El delegado solamente puede consultar los partidos
    en los que participa alguno de sus equipos.

    Carga también los jugadores, acontecimientos y sanciones
    para mostrar y gestionar los partidos en la plantilla.
    """

    # ESTADÍSTICAS DE TODOS LOS JUGADORES QUE PARTICIPARON EN CADA PARTIDO
    estadisticas_partido = (
        Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user))
        .select_related(
            "id_jugador",
            "id_jugador__id_equipo"
        )
        .order_by("id_jugador__apellido", "id_jugador__nombre")
    )

    # PARTIDOS, EQUIPOS, JUGADORES, EVENTOS Y SANCIONES
    partidos = (
        partidos_permitidos(request.user)
        .select_related(
            "id_campeonato",
            "equipo_local",
            "equipo_visitante",
            "jugador_destacado",
            "jugador_destacado__id_equipo",
            "arbitro", "cancha",
        )
        .prefetch_related(
            # Acontecimientos y jugador asociado
            "eventos__jugador",

            # Jugadores disponibles para registrar goles y tarjetas
            "equipo_local__jugador_set",
            "equipo_visitante__jugador_set",

            # Lanzamientos de penales y sus jugadores/equipos
            "lanzamientos_penales__jugador",
            "lanzamientos_penales__equipo",

            # Estadísticas completas para la tabla del detalle
            Prefetch(
                "estadistica_set",
                queryset=estadisticas_partido,
                to_attr="estadisticas_partido"
            )
        )
    )

    # FILTRAR PARTIDOS PARA DELEGADOS
    if not request.user.is_staff:
        partidos = partidos.filter(
            Q(equipo_local__usuario_delegado=request.user)
            | Q(equipo_visitante__usuario_delegado=request.user)
        )

    partidos = partidos.order_by(
        "-fecha",
        "-hora"
    ).distinct()

    # Mantener una lista separada de sanciones sin repetir consultas a la BD.
    for partido in partidos:
        partido.sanciones_partido = [
            estadistica
            for estadistica in partido.estadisticas_partido
            if estadistica.tarjetas_amarillas > 0 or estadistica.tarjetas_rojas > 0
        ]

        expulsados = {e.id_jugador_id for e in partido.estadisticas_partido
                      if e.tarjetas_rojas > 0 or e.tarjetas_amarillas >= 2}
        expulsados.update(e.jugador_id for e in partido.eventos.all() if e.tipo == "tarjeta_roja")
        partido.jugadores_local_habilitados = [j for j in partido.equipo_local.jugador_set.all() if j.pk not in expulsados]
        partido.jugadores_visitante_habilitados = [j for j in partido.equipo_visitante.jugador_set.all() if j.pk not in expulsados]

        partido.alineaciones_ui = []
        if partido.id_campeonato.modalidad:
            for equipo in (partido.equipo_local, partido.equipo_visitante):
                datos = partido.alineacion.get(str(equipo.pk), {})
                plantilla = list(equipo.jugador_set.all())
                activos = [j for j in plantilla if j.pk in datos.get("activos", []) and j.pk not in expulsados]
                suplentes = [j for j in plantilla if j.pk in datos.get("suplentes", []) and j.pk not in expulsados]
                usados = datos.get("cambios", 0)
                limite = partido.id_campeonato.limite_sustituciones
                partido.alineaciones_ui.append(dict(equipo=equipo, plantilla=plantilla, activos=activos, suplentes=suplentes, usados=usados, restantes=None if limite is None else max(0, limite-usados), puede_cambiar=bool(activos and suplentes and (limite is None or usados < limite))))
            partido.jugadores_local_habilitados = partido.alineaciones_ui[0]["activos"]
            partido.jugadores_visitante_habilitados = partido.alineaciones_ui[1]["activos"]

        # Preparar historial y siguiente equipo de la tanda de penales
        partido.lanzamientos_penales_lista = list(
            partido.lanzamientos_penales.all()
        )

        partido.es_copa_eliminatoria = (
            partido.id_campeonato
            and _es_eliminatoria(partido)
        )

        partido.equipo_siguiente_penal = None

        if partido.periodo == "penales" and partido.equipo_inicia_penales_id:
            cantidad_penales = len(partido.lanzamientos_penales_lista)

            if cantidad_penales % 2 == 0:
                equipo_id = partido.equipo_inicia_penales_id
            else:
                equipo_id = (
                    partido.equipo_visitante_id
                    if partido.equipo_inicia_penales_id == partido.equipo_local_id
                    else partido.equipo_local_id
                )

            partido.equipo_siguiente_penal = (
                partido.equipo_local
                if equipo_id == partido.equipo_local_id
                else partido.equipo_visitante
            )
            jugadores = (
                partido.jugadores_local_habilitados if equipo_id == partido.equipo_local_id
                else partido.jugadores_visitante_habilitados
            )
            (partido.jugadores_penal_habilitados, partido.penales_jugadores_usados,
             partido.penales_ronda_lanzadores) = _rotacion_penales(
                jugadores, partido.lanzamientos_penales_lista, equipo_id)
            partido.penales_total_habilitados = len(jugadores)

    # EQUIPOS DISPONIBLES SEGÚN EL USUARIO
    if request.user.is_staff:
        equipos = _equipos_permitidos(request.user).order_by("nombre")
    else:
        equipos = _equipos_permitidos(request.user).filter(
            usuario_delegado=request.user
        ).order_by("nombre")

    contexto = {
        "partidos": partidos,
        "total_partidos": partidos.count(),
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),
        "equipos": equipos,
        "arbitros": filtrar_por_propietario(Arbitro.objects.all(), request.user).order_by("apellido", "nombre") if request.user.is_staff else [],
        "canchas": filtrar_por_propietario(Cancha.objects.all(), request.user).order_by("nombre") if request.user.is_staff else [],
    }

    return render(
        request,
        "partidos.html",
        contexto
    )



# =========================================================
# CREAR PARTIDO
# =========================================================


@admin_required
def crear_partido(request):
    """Permite al administrador registrar un partido."""

    contexto = {
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),

        "inscripciones_equipos": (
            InscripcionEquipo.objects.filter(campeonato__in=filtrar_por_propietario(Campeonato.objects.all(), request.user), equipo__in=_equipos_permitidos(request.user))
            .select_related("equipo", "campeonato")
            .order_by("campeonato__nombre", "equipo__nombre")
        ),

        "equipos_legados": (
            _equipos_permitidos(request.user)
            .filter(id_campeonato__isnull=False)
            .select_related("id_campeonato")
            .order_by("nombre")
        ),

        "arbitros": filtrar_por_propietario(Arbitro.objects.all(), request.user).order_by("apellido", "nombre"),
        "canchas": filtrar_por_propietario(Cancha.objects.all(), request.user).order_by("nombre"),
    }

    return _guardar_modelo(
        request,
        Partido,
        [
            "fecha",
            "hora",
            "id_campeonato",
            "equipo_local",
            "equipo_visitante",
            "ronda",
            "arbitro",
            "cancha",
        ],
        "crear_partido.html",
        contexto,
        "partidos",
    )


# =========================================================
# EDITAR PARTIDO
# =========================================================

@admin_required
def editar_partido(request, pk):
    """Permite al administrador editar un partido."""

    partido = get_object_or_404(partidos_permitidos(request.user), pk=pk)
    if partido.derrota_reglamentaria:
        messages.error(request, "No puedes editar un resultado reglamentario.")
        return redirect("partidos")
    if partido.id_campeonato.fixture_generado:
        return redirect(f"{reverse('campeonatos')}?programacion={partido.id_campeonato_id}#programacion")

    contexto = {
        "partido": partido,

        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),

        "inscripciones_equipos": (
            InscripcionEquipo.objects.filter(campeonato__in=filtrar_por_propietario(Campeonato.objects.all(), request.user), equipo__in=_equipos_permitidos(request.user))
            .select_related("equipo", "campeonato")
            .order_by("campeonato__nombre", "equipo__nombre")
        ),

        "equipos_legados": (
            _equipos_permitidos(request.user)
            .filter(id_campeonato__isnull=False)
            .select_related("id_campeonato")
            .order_by("nombre")
        ),

        "arbitros": filtrar_por_propietario(Arbitro.objects.all(), request.user).order_by("apellido", "nombre"),
        "canchas": filtrar_por_propietario(Cancha.objects.all(), request.user).order_by("nombre"),
    }

    return _guardar_modelo(
        request,
        Partido,
        [
            "fecha",
            "hora",
            "resultado_local",
            "resultado_visitante",
            "id_campeonato",
            "equipo_local",
            "equipo_visitante",
            "ronda",
            "arbitro",
            "cancha",
        ],
        "editar_partido.html",
        contexto,
        "partidos",
        instancia=partido,
    )

# =========================================================
# ELIMINAR PARTIDO
# =========================================================

@admin_required
@require_POST
def eliminar_partido(request, pk):
    """Permite al administrador eliminar un partido mediante POST."""

    partido = get_object_or_404(partidos_permitidos(request.user),
        pk=pk
    )

    if partido.id_campeonato.tipo in ("copa", "grupos") and partido.id_campeonato.fixture_generado:
        messages.error(request, "No puedes eliminar un partido de una llave generada.")
        return redirect("partidos")

    return _eliminar_modelo(
        request,
        partido,
        "partidos",
        "Partido",
    )


# =========================================================
# GESTIÓN DE PARTIDOS EN VIVO
# =========================================================



def _derrota_por_minimo(request, partido, jugador, activos, minuto, causa):
    local_pierde = jugador.id_equipo_id == partido.equipo_local_id
    real_local, real_visita = partido.resultado_local, partido.resultado_visitante
    diferencia = partido.id_campeonato.diferencia_reglamentaria
    ventaja = real_visita - real_local if local_pierde else real_local - real_visita
    if ventaja < diferencia:
        partido.resultado_local = 0 if local_pierde else diferencia
        partido.resultado_visitante = diferencia if local_pierde else 0
    partido.derrota_reglamentaria = {
        "equipo_id": jugador.id_equipo_id, "equipo": jugador.id_equipo.nombre,
        "real_local": real_local, "real_visitante": real_visita,
        "minuto": minuto, "jugadores": len(activos),
        "minimo": partido.id_campeonato.minimo_jugadores, "causa": causa,
    }
    partido.estado = "descanso"
    partido.save(update_fields=["derrota_reglamentaria", "resultado_local", "resultado_visitante", "estado"])
    motivo = f"Derrota reglamentaria: {jugador.id_equipo.nombre} queda con {len(activos)} jugadores."
    EventoPartido.objects.create(partido=partido, tipo="derrota_reglamentaria", minuto=minuto, descripcion=motivo)
    _registrar_historial(request, "Partido", "derrota_reglamentaria", motivo, partido)
    return motivo + " Selecciona el MVP para finalizar."

@admin_required
@require_POST
def gestionar_evento_partido(request, pk):
    """
    Gestiona goles, asistencias, tarjetas y períodos del encuentro.
    También determina automáticamente al campeón de Copa o Liga
    cuando corresponde finalizar el campeonato.
    """

    accion = request.POST.get("accion", "").strip()

    mensaje_notificacion = None
    minuto = None
    jugador_nombre = None
    asistente_nombre = None

    try:
        with transaction.atomic():

            referencia = get_object_or_404(partidos_permitidos(request.user), pk=pk)
            Campeonato.objects.select_for_update().get(pk=referencia.id_campeonato_id)
            partido = get_object_or_404(
                partidos_permitidos(request.user, Partido.objects.select_for_update()),
                pk=pk
            )

            if partido.derrota_reglamentaria and accion != "partido_finalizado":
                messages.error(request, "Encuentro detenido por derrota reglamentaria. Selecciona el MVP y finaliza.")
                return redirect("partidos")

            # =========================================
            # INICIAR PARTIDO
            # =========================================

            if accion == "iniciar":

                if partido.estado != "programado":
                    messages.warning(
                        request,
                        "Este partido no se encuentra programado."
                    )
                    return redirect("partidos")

                if partido.hora is None or not partido.arbitro_id or not partido.cancha_id:
                    messages.error(request, "Configura la hora, el árbitro y la cancha antes de iniciar el partido.")
                    return redirect("partidos")

                if partido.id_campeonato.modalidad:
                    alineacion = {}
                    for equipo in (partido.equipo_local, partido.equipo_visitante):
                        validos = set(equipo.jugador_set.values_list("pk", flat=True))
                        try:
                            titulares = [int(x) for x in request.POST.getlist(f"titulares_{equipo.pk}")]
                            suplentes = [int(x) for x in request.POST.getlist(f"suplentes_{equipo.pk}")]
                        except ValueError:
                            messages.error(request, "Alineación inválida.")
                            return redirect("partidos")
                        todos = titulares + suplentes
                        if (len(set(todos)) != len(todos) or not set(todos) <= validos or
                            not partido.id_campeonato.minimo_jugadores <= len(titulares) <= partido.id_campeonato.modalidad):
                            messages.error(request, "Revisa los titulares, suplentes y mínimo de jugadores de ambos equipos.")
                            return redirect("partidos")
                        alineacion[str(equipo.pk)] = {"activos": titulares, "suplentes": suplentes, "cambios": 0, "titulares_iniciales": list(titulares), "suplentes_iniciales": list(suplentes)}
                    partido.alineacion = alineacion
                    partido.save(update_fields=["alineacion"])

                partido.estado = "en_juego"
                partido.periodo = "primer_tiempo"

                partido.save(
                    update_fields=["estado", "periodo"]
                )

                mensaje_notificacion = "¡El partido ha comenzado!"

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="iniciar",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # REGISTRAR GOLES Y ASISTENCIAS
            # =========================================

            elif accion == "lesion":
                if not partido.id_campeonato.modalidad or partido.estado != "en_juego" or partido.periodo == "penales":
                    messages.error(request, "Salida por lesión no permitida.")
                    return redirect("partidos")
                try:
                    sale = int(request.POST.get("sale", ""))
                    entra = int(request.POST.get("entra") or 0)
                except ValueError:
                    messages.error(request, "Selecciona jugadores válidos.")
                    return redirect("partidos")
                jugador = Jugador.objects.filter(pk=sale, id_equipo_id__in=[partido.equipo_local_id, partido.equipo_visitante_id]).first()
                datos = partido.alineacion.get(str(jugador.id_equipo_id), {}) if jugador else {}
                activos = datos.get("activos", [])
                if sale not in activos or _jugador_expulsado(partido, jugador):
                    messages.error(request, "El jugador debe estar en cancha.")
                    return redirect("partidos")
                limite = partido.id_campeonato.limite_sustituciones
                reemplazo = None
                if entra:
                    reemplazo = Jugador.objects.filter(pk=entra, id_equipo_id=jugador.id_equipo_id).first()
                    if entra not in datos.get("suplentes", []) or not reemplazo or _jugador_expulsado(partido, reemplazo) or (limite is not None and datos.get("cambios", 0) >= limite):
                        messages.error(request, "Reemplazo no habilitado.")
                        return redirect("partidos")
                activos.remove(sale)
                datos.setdefault("lesionados", []).append(sale)
                minuto = partido.reloj_minuto()
                mensaje_notificacion = f"Salida por lesión: {jugador}."
                if reemplazo:
                    activos.append(entra)
                    datos["suplentes"].remove(entra)
                    datos["cambios"] = datos.get("cambios", 0) + 1
                    mensaje_notificacion += f" Entra {reemplazo}."
                partido.save(update_fields=["alineacion"])
                EventoPartido.objects.create(partido=partido, jugador=jugador, tipo="lesion", minuto=minuto, descripcion=mensaje_notificacion[:255])
                if len(activos) < partido.id_campeonato.minimo_jugadores:
                    mensaje_notificacion += " " + _derrota_por_minimo(request, partido, jugador, activos, minuto, "lesion")
                messages.success(request, mensaje_notificacion)

            elif accion == "sustitucion":
                if not partido.id_campeonato.modalidad or partido.estado != "en_juego" or partido.periodo == "penales":
                    messages.error(request, "Sustitución no permitida.")
                    return redirect("partidos")
                try:
                    sale, entra = int(request.POST.get("sale", "")), int(request.POST.get("entra", ""))
                except ValueError:
                    messages.error(request, "Selecciona ambos jugadores.")
                    return redirect("partidos")
                for equipo_id in (partido.equipo_local_id, partido.equipo_visitante_id):
                    datos = partido.alineacion.get(str(equipo_id), {})
                    if sale in datos.get("activos", []) and entra in datos.get("suplentes", []):
                        limite = partido.id_campeonato.limite_sustituciones
                        if limite is not None and datos.get("cambios", 0) >= limite:
                            messages.error(request, "El equipo agotó sus sustituciones permitidas.")
                            return redirect("partidos")
                        saliente = Jugador.objects.filter(pk=sale, id_equipo_id=equipo_id).first()
                        entrante = Jugador.objects.filter(pk=entra, id_equipo_id=equipo_id).first()
                        if saliente and entrante and not _jugador_expulsado(partido, saliente) and not _jugador_expulsado(partido, entrante):
                            datos["activos"].remove(sale)
                            datos["activos"].append(entra)
                            datos["suplentes"].remove(entra)
                            if partido.id_campeonato.reingreso_habilitado:
                                datos["suplentes"].append(sale)
                            datos["cambios"] = datos.get("cambios", 0) + 1
                            partido.save(update_fields=["alineacion"])
                            minuto = partido.reloj_minuto()
                            mensaje_notificacion = f"Sustitución: sale {saliente}, entra {entrante}."[:255]
                            EventoPartido.objects.create(partido=partido, tipo="sustitucion", descripcion=mensaje_notificacion, minuto=minuto)
                            messages.success(request, mensaje_notificacion)
                            break
                if not mensaje_notificacion:
                    messages.error(request, "Los jugadores no están habilitados para esta sustitución.")
                    return redirect("partidos")

            elif accion in ("gol_local", "gol_visitante"):

                if partido.estado != "en_juego" or partido.periodo == "penales":
                    messages.error(
                        request,
                        "Solo puedes registrar goles durante el partido."
                    )
                    return redirect("partidos")

                jugador_id = (
                    request.POST.get("id_jugador")
                    or request.POST.get("jugador_id")
                    or ""
                ).strip()

                if not jugador_id:
                    messages.error(
                        request,
                        "Debes seleccionar al goleador."
                    )
                    return redirect("partidos")

                equipo_id = (
                    partido.equipo_local_id
                    if accion == "gol_local"
                    else partido.equipo_visitante_id
                )

                jugador = Jugador.objects.filter(
                    pk=jugador_id,
                    id_equipo_id=equipo_id
                ).first()

                if not jugador:
                    messages.error(
                        request,
                        "El jugador no pertenece al equipo correspondiente."
                    )
                    return redirect("partidos")

                if _jugador_expulsado(partido, jugador) or not _en_cancha(partido, jugador):
                    messages.error(request, "El jugador no está habilitado en cancha.")
                    return redirect("partidos")

                # VALIDAR ASISTENTE

                asistente_id = request.POST.get(
                    "id_asistente", ""
                ).strip()

                asistente = None

                if asistente_id:

                    asistente = Jugador.objects.filter(
                        pk=asistente_id,
                        id_equipo_id=equipo_id
                    ).first()

                    if not asistente:
                        messages.error(
                            request,
                            "El asistente debe pertenecer al mismo equipo."
                        )
                        return redirect("partidos")

                    if _jugador_expulsado(partido, asistente) or not _en_cancha(partido, asistente):
                        messages.error(request, "El asistente está expulsado.")
                        return redirect("partidos")

                    if asistente.pk == jugador.pk:
                        messages.error(
                            request,
                            "El goleador no puede ser su propio asistente."
                        )
                        return redirect("partidos")

                    asistente_nombre = str(asistente)

                # VALIDAR MINUTO

                minuto_texto = request.POST.get(
                    "minuto", ""
                ).strip()

                if not minuto_texto:
                    messages.error(request, "Debes ingresar el minuto exacto del acontecimiento.")
                    return redirect("partidos")
                if minuto_texto:
                    try:
                        minuto = int(minuto_texto)
                    except (ValueError, TypeError):
                        messages.error(
                            request,
                            "El minuto debe ser un número válido."
                        )
                        return redirect("partidos")

                    if not 0 <= minuto <= 32767:
                        messages.error(
                            request,
                            "El minuto debe estar entre 0 y 32767."
                        )
                        return redirect("partidos")

                # ACTUALIZAR MARCADOR

                if accion == "gol_local":
                    partido.resultado_local += 1
                    equipo_nombre = partido.equipo_local.nombre
                else:
                    partido.resultado_visitante += 1
                    equipo_nombre = partido.equipo_visitante.nombre

                partido.save(
                    update_fields=[
                        "resultado_local",
                        "resultado_visitante"
                    ]
                )

                # SUMAR GOL AL GOLEADOR

                estadistica, creada = Estadistica.objects.get_or_create(
                    id_partido=partido,
                    id_jugador=jugador
                )

                estadistica.goles += 1

                estadistica.save(
                    update_fields=["goles"]
                )

                # SUMAR ASISTENCIA

                if asistente:

                    estadistica_asistente, creada = (
                        Estadistica.objects.get_or_create(
                            id_partido=partido,
                            id_jugador=asistente
                        )
                    )

                    estadistica_asistente.asistencias += 1

                    estadistica_asistente.save(
                        update_fields=["asistencias"]
                    )

                # REGISTRAR ACONTECIMIENTO

                jugador_nombre = str(jugador)

                descripcion = (
                    f"¡GOOOL de {equipo_nombre}! "
                    f"Anotado por {jugador_nombre}"
                )

                if asistente:
                    descripcion += (
                        f". Asistencia de {asistente_nombre}"
                    )

                if minuto is not None:
                    descripcion += f" al minuto {minuto}'"

                EventoPartido.objects.create(
                    partido=partido,
                    jugador=jugador,
                    tipo=accion,
                    minuto=minuto,
                    descripcion=descripcion
                )

                mensaje_notificacion = (
                    f"{descripcion}. Marcador: "
                    f"{partido.resultado_local} - "
                    f"{partido.resultado_visitante}"
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # REGISTRAR TARJETAS
            # =========================================

            elif accion in (
                "tarjeta_amarilla",
                "tarjeta_roja"
            ):

                if partido.estado != "en_juego" or partido.periodo == "penales":
                    messages.error(
                        request,
                        "Solo puedes registrar tarjetas durante el partido."
                    )
                    return redirect("partidos")

                jugador_id = (
                    request.POST.get("id_jugador")
                    or request.POST.get("jugador_id")
                    or ""
                ).strip()

                if not jugador_id:
                    messages.error(
                        request,
                        "Debes seleccionar al jugador sancionado."
                    )
                    return redirect("partidos")

                jugador = Jugador.objects.filter(
                    pk=jugador_id,
                    id_equipo_id__in=[
                        partido.equipo_local_id,
                        partido.equipo_visitante_id
                    ]
                ).select_related("id_equipo").first()

                if not jugador:
                    messages.error(
                        request,
                        "El jugador no pertenece a los equipos del encuentro."
                    )
                    return redirect("partidos")

                if _jugador_expulsado(partido, jugador):
                    messages.error(request, "El jugador ya está expulsado.")
                    return redirect("partidos")

                minuto_texto = request.POST.get(
                    "minuto", ""
                ).strip()

                if not minuto_texto:
                    messages.error(request, "Debes ingresar el minuto exacto del acontecimiento.")
                    return redirect("partidos")
                if minuto_texto:
                    try:
                        minuto = int(minuto_texto)
                    except (ValueError, TypeError):
                        messages.error(
                            request,
                            "El minuto debe ser un número válido."
                        )
                        return redirect("partidos")

                    if not 0 <= minuto <= 32767:
                        messages.error(
                            request,
                            "El minuto debe estar entre 0 y 32767."
                        )
                        return redirect("partidos")

                estadistica, creada = Estadistica.objects.get_or_create(
                    id_partido=partido,
                    id_jugador=jugador
                )

                if accion == "tarjeta_amarilla":
                    estadistica.tarjetas_amarillas += 1
                    tipo_tarjeta = "Tarjeta amarilla"
                    if estadistica.tarjetas_amarillas == 2:
                        estadistica.tarjetas_rojas += 1
                        tipo_tarjeta = "Segunda tarjeta amarilla (expulsión)"
                else:
                    estadistica.tarjetas_rojas += 1
                    tipo_tarjeta = "Tarjeta roja"

                estadistica.save(
                    update_fields=[
                        "tarjetas_amarillas",
                        "tarjetas_rojas"
                    ]
                )

                jugador_nombre = str(jugador)

                descripcion = (
                    f"{tipo_tarjeta} para {jugador_nombre} "
                    f"({jugador.id_equipo.nombre})"
                )

                if minuto is not None:
                    descripcion += f" al minuto {minuto}'"

                EventoPartido.objects.create(
                    partido=partido,
                    jugador=jugador,
                    tipo=accion,
                    minuto=minuto,
                    descripcion=descripcion
                )

                mensaje_notificacion = descripcion
                if accion == "tarjeta_amarilla" and estadistica.tarjetas_amarillas == 2:
                    descripcion_roja = (
                        f"Tarjeta roja automática por doble amarilla para {jugador_nombre} "
                        f"({jugador.id_equipo.nombre}) al minuto {minuto}'"
                    )
                    EventoPartido.objects.create(
                        partido=partido, jugador=jugador, tipo="tarjeta_roja",
                        minuto=minuto, descripcion=descripcion_roja
                    )
                    _registrar_historial(request, "Partido", "tarjeta_roja", descripcion_roja, partido)
                    mensaje_notificacion += ". " + descripcion_roja

                if partido.id_campeonato.modalidad and estadistica.tarjetas_rojas:
                    alineacion = partido.alineacion.get(str(jugador.id_equipo_id), {})
                    activos = alineacion.get("activos", [])
                    estaba_en_cancha = jugador.pk in activos
                    if estaba_en_cancha:
                        activos.remove(jugador.pk)
                    if jugador.pk in alineacion.get("suplentes", []):
                        alineacion["suplentes"].remove(jugador.pk)
                    partido.save(update_fields=["alineacion"])
                    if estaba_en_cancha and len(activos) < partido.id_campeonato.minimo_jugadores:
                        mensaje_notificacion += ". " + _derrota_por_minimo(request, partido, jugador, activos, minuto, "expulsion")
                messages.success(request, mensaje_notificacion)

            # =========================================
            # FINALIZAR PRIMER TIEMPO REGLAMENTARIO
            # =========================================

            elif accion == "fin_primer_tiempo":

                if (
                    partido.estado != "en_juego"
                    or partido.periodo != "primer_tiempo"
                ):
                    messages.error(
                        request,
                        "No corresponde finalizar el primer tiempo."
                    )
                    return redirect("partidos")

                partido.estado = "descanso"

                partido.save(update_fields=["estado"])

                mensaje_notificacion = (
                    "Final del primer tiempo. Marcador: "
                    f"{partido.resultado_local} - "
                    f"{partido.resultado_visitante}"
                )

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="fin_primer_tiempo",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # INICIAR SEGUNDO TIEMPO REGLAMENTARIO
            # =========================================

            elif accion == "iniciar_segundo_tiempo":

                if (
                    partido.estado != "descanso"
                    or partido.periodo != "primer_tiempo"
                ):
                    messages.error(
                        request,
                        "No corresponde iniciar el segundo tiempo."
                    )
                    return redirect("partidos")

                partido.estado = "en_juego"
                partido.periodo = "segundo_tiempo"

                partido.save(
                    update_fields=["estado", "periodo"]
                )

                mensaje_notificacion = "¡Comenzó el segundo tiempo!"

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="iniciar_segundo_tiempo",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # INICIAR PRIMER TIEMPO DEL ALARGUE
            # =========================================

            elif accion in ("fin_segundo_tiempo", "fin_alargue_segundo_tiempo"):
                periodo_esperado = (
                    "segundo_tiempo" if accion == "fin_segundo_tiempo"
                    else "alargue_segundo_tiempo"
                )
                if partido.estado != "en_juego" or partido.periodo != periodo_esperado:
                    messages.error(request, "No corresponde finalizar este período.")
                    return redirect("partidos")

                partido.estado = "descanso"
                partido.save(update_fields=["estado"])
                nombre_periodo = (
                    "segundo tiempo" if accion == "fin_segundo_tiempo"
                    else "segundo tiempo del alargue"
                )
                mensaje_notificacion = (
                    f"Final del {nombre_periodo}. Marcador: "
                    f"{partido.resultado_local} - {partido.resultado_visitante}"
                )
                EventoPartido.objects.create(
                    partido=partido, tipo=accion, descripcion=mensaje_notificacion
                )
                messages.success(request, mensaje_notificacion)

            elif accion == "iniciar_alargue_primer_tiempo":

                if not _es_eliminatoria(partido):
                    messages.error(request, "El alargue solo corresponde a eliminatorias de Copa.")
                    return redirect("partidos")

                if (
                    partido.estado != "descanso"
                    or partido.periodo != "segundo_tiempo"
                ):
                    messages.error(
                        request,
                        "No corresponde iniciar el alargue."
                    )
                    return redirect("partidos")

                if (
                    partido.resultado_local
                    != partido.resultado_visitante
                ):
                    messages.error(
                        request,
                        "El alargue solamente puede iniciarse "
                        "si el encuentro termina empatado."
                    )
                    return redirect("partidos")

                partido.estado = "en_juego"
                partido.periodo = "alargue_primer_tiempo"

                partido.save(update_fields=["estado", "periodo"])

                mensaje_notificacion = (
                    "¡Comenzó el primer tiempo del alargue!"
                )

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="iniciar_alargue_primer_tiempo",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # FINALIZAR PRIMER TIEMPO DEL ALARGUE
            # =========================================

            elif accion == "fin_alargue_primer_tiempo":

                if (
                    partido.estado != "en_juego"
                    or partido.periodo != "alargue_primer_tiempo"
                ):
                    messages.error(
                        request,
                        "No corresponde finalizar el primer tiempo del alargue."
                    )
                    return redirect("partidos")

                partido.estado = "descanso"

                partido.save(update_fields=["estado"])

                mensaje_notificacion = (
                    "Finalizó el primer tiempo del alargue."
                )

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="fin_alargue_primer_tiempo",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # INICIAR SEGUNDO TIEMPO DEL ALARGUE
            # =========================================

            elif accion == "iniciar_alargue_segundo_tiempo":

                if (
                    partido.estado != "descanso"
                    or partido.periodo != "alargue_primer_tiempo"
                ):
                    messages.error(
                        request,
                        "No corresponde iniciar el segundo tiempo del alargue."
                    )
                    return redirect("partidos")

                partido.estado = "en_juego"
                partido.periodo = "alargue_segundo_tiempo"

                partido.save(
                    update_fields=["estado", "periodo"]
                )

                mensaje_notificacion = (
                    "¡Comenzó el segundo tiempo del alargue!"
                )

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="iniciar_alargue_segundo_tiempo",
                    descripcion=mensaje_notificacion
                )

                messages.success(request, mensaje_notificacion)


            elif accion == "iniciar_penales":
                if (
                    partido.estado != "descanso"
                    or partido.periodo != "alargue_segundo_tiempo"
                    or not _es_eliminatoria(partido)
                    or partido.resultado_local != partido.resultado_visitante
                    or partido.lanzamientos_penales.exists()
                ):
                    messages.error(request, "No corresponde iniciar la tanda de penales.")
                    return redirect("partidos")

                equipo_texto = (request.POST.get("equipo_inicia_penales") or request.POST.get("equipo_inicia_penales_id") or request.POST.get("equipo_id") or "").strip()
                if equipo_texto not in (str(partido.equipo_local_id), str(partido.equipo_visitante_id)):
                    messages.error(request, "Selecciona el equipo que ejecutará primero.")
                    return redirect("partidos")

                partido.equipo_inicia_penales_id = int(equipo_texto)
                partido.estado = "en_juego"
                partido.periodo = "penales"
                partido.penales_local = 0
                partido.penales_visitante = 0
                partido.equipo_clasificado = None
                partido.save(update_fields=["estado", "equipo_inicia_penales", "periodo", "penales_local", "penales_visitante", "equipo_clasificado"])
                mensaje_notificacion = "¡Comenzó la tanda de penales!"
                EventoPartido.objects.create(partido=partido, tipo="iniciar_penales", descripcion=mensaje_notificacion)
                messages.success(request, mensaje_notificacion)

            # =========================================
            # REGISTRAR LANZAMIENTO DE PENAL
            # =========================================

            elif accion == "registrar_penal":

                if (
                    partido.estado != "en_juego"
                    or partido.periodo != "penales"
                    or not partido.equipo_inicia_penales_id
                ):
                    messages.error(
                        request,
                        "El partido no se encuentra en una tanda de penales."
                    )
                    
                    return redirect("partidos")

                # Evitar registrar lanzamientos si la tanda ya tiene ganador.
                if partido.equipo_clasificado_id:
                    messages.error(
                        request,
                        "La tanda de penales ya tiene un ganador."
                    )
                    return redirect("partidos")


                # Obtener los lanzamientos anteriores.
                lanzamientos = list(
                    LanzamientoPenal.objects
                    .filter(partido=partido)
                    .order_by("orden")
                )

                cantidad = len(lanzamientos)

                # Determinar automáticamente el equipo que ejecuta.
                if cantidad % 2 == 0:
                    equipo_id = partido.equipo_inicia_penales_id
                else:
                    equipo_id = (
                        partido.equipo_visitante_id
                        if partido.equipo_inicia_penales_id
                        == partido.equipo_local_id
                        else partido.equipo_local_id
                    )

                # Validar jugador.
                jugador_id = request.POST.get("id_jugador", "").strip()
                jugador = None
                if jugador_id.isascii() and jugador_id.isdecimal() and len(jugador_id) <= 10:
                    jugador = Jugador.objects.filter(
                        pk=jugador_id, id_equipo_id=equipo_id
                    ).select_related("id_equipo").first()

                if not jugador:
                    messages.error(request, "Debes seleccionar un jugador del equipo que debe ejecutar el penal.")
                    return redirect("partidos")

                if _jugador_expulsado(partido, jugador):
                    messages.error(request, "El jugador está expulsado y no puede ejecutar penales.")
                    return redirect("partidos")

                expulsados = set(Estadistica.objects.filter(id_partido=partido).filter(
                    Q(tarjetas_rojas__gt=0) | Q(tarjetas_amarillas__gte=2)
                ).values_list("id_jugador_id", flat=True))
                expulsados.update(EventoPartido.objects.filter(partido=partido, tipo="tarjeta_roja").values_list("jugador_id", flat=True))
                jugadores = [j for j in Jugador.objects.filter(id_equipo_id=equipo_id).exclude(pk__in=expulsados) if _en_cancha(partido, j)]
                disponibles, _, _ = _rotacion_penales(jugadores, lanzamientos, equipo_id)
                if jugador.pk not in {j.pk for j in disponibles}:
                    messages.error(request, "Este jugador ya lanzó. Deben ejecutar los demás jugadores habilitados antes de repetir.")
                    return redirect("partidos")

                jugador_nombre = str(jugador)
                convertido_texto = request.POST.get("convertido", "").strip()

                if convertido_texto not in ["1", "0"]:
                    messages.error(
                        request,
                        "Debes indicar si el penal fue convertido o fallado."
                    )
                    return redirect("partidos")

                convertido = convertido_texto == "1"

                # Registrar lanzamiento.
                lanzamiento = LanzamientoPenal.objects.create(
                    partido=partido,
                    orden=cantidad + 1,
                    equipo_id=equipo_id,
                    jugador=jugador,
                    convertido=convertido
                )

                lanzamientos.append(lanzamiento)

                # Calcular intentos y goles de cada equipo.
                intentos_local = sum(
                    1 for p in lanzamientos
                    if p.equipo_id == partido.equipo_local_id
                )

                intentos_visitante = sum(
                    1 for p in lanzamientos
                    if p.equipo_id == partido.equipo_visitante_id
                )

                goles_local = sum(
                    1 for p in lanzamientos
                    if p.equipo_id == partido.equipo_local_id
                    and p.convertido
                )

                goles_visitante = sum(
                    1 for p in lanzamientos
                    if p.equipo_id == partido.equipo_visitante_id
                    and p.convertido
                )

                partido.penales_local = goles_local
                partido.penales_visitante = goles_visitante

                # Determinar si ya existe un ganador.
                ganador_id = None

                if intentos_local <= 5 and intentos_visitante <= 5:
                    restantes_local = 5 - intentos_local
                    restantes_visitante = 5 - intentos_visitante
                    if goles_local > goles_visitante + restantes_visitante:
                        ganador_id = partido.equipo_local_id
                    elif goles_visitante > goles_local + restantes_local:
                        ganador_id = partido.equipo_visitante_id
                elif intentos_local == intentos_visitante and goles_local != goles_visitante:
                    ganador_id = (
                        partido.equipo_local_id if goles_local > goles_visitante
                        else partido.equipo_visitante_id
                    )

                # Registrar acontecimiento en el historial.
                tipo_evento = (
                    "penal_convertido"
                    if convertido
                    else "penal_fallado"
                )

                resultado_texto = (
                    "convertido"
                    if convertido
                    else "fallado"
                )

                mensaje_notificacion = (
                    f"Penal {resultado_texto}: {jugador} "
                    f"({jugador.id_equipo.nombre}). "
                    f"Resultado de penales: "
                    f"{goles_local} - {goles_visitante}"
                )

                EventoPartido.objects.create(
                    partido=partido,
                    jugador=jugador,
                    tipo=tipo_evento,
                    descripcion=mensaje_notificacion
                )

                # Finalizar si existe un ganador.
                if ganador_id is not None:

                    partido.equipo_clasificado_id = ganador_id
                    partido.estado = "descanso"
                    ganador = partido.equipo_local if ganador_id == partido.equipo_local_id else partido.equipo_visitante
                    mensaje_notificacion += f". ¡{ganador.nombre} gana la tanda de penales! Selecciona el MVP y finaliza el partido."

                partido.save(
                    update_fields=[
                        "penales_local",
                        "penales_visitante",
                        "equipo_clasificado",
                        "estado"
                    ]
                )

                messages.success(
                    request,
                    mensaje_notificacion
                )

            # =========================================
            # FINALIZAR PARTIDO Y DETERMINAR CAMPEÓN
            # =========================================

            elif accion == "partido_finalizado":

                penales_resueltos = partido.periodo == "penales" and partido.equipo_clasificado_id in (partido.equipo_local_id, partido.equipo_visitante_id)
                if partido.estado != "descanso" or (partido.periodo not in ("segundo_tiempo", "alargue_segundo_tiempo") and not penales_resueltos and not partido.derrota_reglamentaria):
                    messages.error(request, "No corresponde finalizar el partido en este momento.")
                    return redirect("partidos")
                if not Jugador.objects.filter(pk=partido.jugador_destacado_id, id_equipo_id__in=[partido.equipo_local_id, partido.equipo_visitante_id]).exists():
                    messages.error(request, "Debes seleccionar el MVP antes de finalizar el partido.")
                    return redirect("partidos")

                # Evitar finalizar una eliminatoria de Copa empatada
                # sin completar el alargue y la tanda de penales.

                campeonato_validacion = (
                    Campeonato.objects
                    .filter(pk=partido.id_campeonato_id)
                    .first()
                )

                es_copa_eliminatoria = (
                    campeonato_validacion
                    and _es_eliminatoria(partido)
                )

                if (
                    es_copa_eliminatoria
                    and partido.resultado_local == partido.resultado_visitante
                    and partido.periodo == "segundo_tiempo"
                ):
                    messages.error(
                        request,
                        "El partido está empatado. Debes completar "
                        "el alargue antes de finalizarlo."
                    )
                    return redirect("partidos")

                if (
                    es_copa_eliminatoria
                    and partido.resultado_local == partido.resultado_visitante
                    and partido.periodo == "alargue_segundo_tiempo"
                ):
                    messages.error(
                        request,
                        "El partido continúa empatado. Debes iniciar "
                        "la tanda de penales."
                    )
                    return redirect("partidos")

                # Guardar el partido como finalizado.

                partido.estado = "finalizado"

                partido.save(
                    update_fields=["estado"]
                )

                mensaje_notificacion = (
                    "¡Partido finalizado! Resultado: "
                    f"{partido.resultado_local} - "
                    f"{partido.resultado_visitante}"
                )

                # Registrar el evento de finalización.

                EventoPartido.objects.create(
                    partido=partido,
                    tipo="partido_finalizado",
                    descripcion=mensaje_notificacion
                )

                # Obtener el campeonato correspondiente.

                campeonato = (
                    Campeonato.objects
                    .select_for_update()
                    .filter(pk=partido.id_campeonato_id)
                    .first()
                )

                if campeonato:

                    # =================================
                    # CAMPEONATO TIPO COPA
                    # =================================

                    if (
                        campeonato.tipo in ("copa", "grupos")
                        and partido.ronda == "final"
                    ):

                        ganador_id = None
                        ganador_nombre = None

                        # Determinar ganador por marcador.

                        if (
                            partido.resultado_local
                            > partido.resultado_visitante
                        ):
                            ganador_id = partido.equipo_local_id
                            ganador_nombre = partido.equipo_local.nombre

                        elif (
                            partido.resultado_visitante
                            > partido.resultado_local
                        ):
                            ganador_id = partido.equipo_visitante_id
                            ganador_nombre = partido.equipo_visitante.nombre

                        # Si hay empate, revisar penales
                        # o equipo clasificado.

                        else:

                            if partido.equipo_clasificado_id in [
                                partido.equipo_local_id,
                                partido.equipo_visitante_id
                            ]:
                                ganador_id = partido.equipo_clasificado_id

                            elif (
                                partido.penales_local is not None
                                and partido.penales_visitante is not None
                                and partido.penales_local
                                != partido.penales_visitante
                            ):
                                ganador_id = (
                                    partido.equipo_local_id
                                    if partido.penales_local
                                    > partido.penales_visitante
                                    else partido.equipo_visitante_id
                                )

                            if ganador_id == partido.equipo_local_id:
                                ganador_nombre = partido.equipo_local.nombre

                            elif ganador_id == partido.equipo_visitante_id:
                                ganador_nombre = partido.equipo_visitante.nombre

                        # Guardar automáticamente al campeón.

                        if ganador_id is not None:

                            campeonato.campeon_id = ganador_id
                            campeonato.estado = "finalizado"

                            campeonato.save(
                                update_fields=[
                                    "campeon",
                                    "estado"
                                ]
                            )

                            mensaje_notificacion += (
                                f" ¡{ganador_nombre} es el campeón de "
                                f"{campeonato.nombre}!"
                            )

                        else:

                            mensaje_notificacion += (
                                " La final terminó empatada y no se pudo "
                                "determinar al campeón. Debes registrar "
                                "el ganador de los penales o el equipo clasificado."
                            )

                    # =================================
                    # CAMPEONATO TIPO LIGA
                    # =================================

                    elif campeonato.tipo == "liga":

                        # Comprobar si quedan partidos pendientes.

                        partidos_pendientes = (
                            Partido.objects
                            .filter(id_campeonato=campeonato)
                            .exclude(estado="finalizado")
                            .exists()
                        )

                        if not partidos_pendientes:

                            # Obtener los equipos inscritos.

                            equipos_inscritos_ids = set(
                                InscripcionEquipo.objects
                                .filter(campeonato=campeonato)
                                .values_list(
                                    "equipo_id",
                                    flat=True
                                )
                            )

                            # Calcular la tabla de posiciones.

                            posiciones = _obtener_tabla_posiciones(
                                campeonato,
                                equipos_inscritos_ids
                            )

                            if posiciones:

                                campeon = posiciones[0]["equipo"]

                                campeonato.campeon = campeon
                                campeonato.estado = "finalizado"

                                campeonato.save(
                                    update_fields=[
                                        "campeon",
                                        "estado"
                                    ]
                                )

                                mensaje_notificacion += (
                                    f" ¡{campeon.nombre} es el campeón de "
                                    f"{campeonato.nombre}!"
                                )

                            else:

                                mensaje_notificacion += (
                                    " No se pudo determinar el campeón: "
                                    "el campeonato no tiene equipos inscritos."
                                )

                        else:

                            mensaje_notificacion += (
                                " Todavía quedan partidos pendientes "
                                "en el campeonato."
                            )

                messages.success(request, mensaje_notificacion)

            # =========================================
            # ACCIÓN NO RECONOCIDA
            # =========================================

            else:

                messages.error(
                    request,
                    "La acción solicitada no es válida."
                )
                return redirect("partidos")

            # =========================================
            # NOTIFICAR POR WEBSOCKET
            # =========================================

            
            # Persistir el reloj únicamente en transiciones válidas.
            inicios = {"iniciar", "iniciar_segundo_tiempo", "iniciar_alargue_primer_tiempo", "iniciar_alargue_segundo_tiempo"}
            finales = {"fin_primer_tiempo", "fin_segundo_tiempo", "fin_alargue_primer_tiempo", "fin_alargue_segundo_tiempo", "iniciar_penales", "partido_finalizado"}
            if accion in inicios:
                if accion == "iniciar":
                    partido.reloj_tiempo = partido.id_campeonato.minutos_tiempo
                    partido.reloj_alargue = partido.id_campeonato.minutos_alargue
                t, a = partido.reloj_tiempo * 60, partido.reloj_alargue * 60
                partido.reloj_base, partido.reloj_limite = {
                    "iniciar": (0, t), "iniciar_segundo_tiempo": (t, t),
                    "iniciar_alargue_primer_tiempo": (2*t, a),
                    "iniciar_alargue_segundo_tiempo": (2*t+a, a),
                }[accion]
                partido.reloj_segundos = 0
                partido.reloj_inicio = timezone.now()
                partido.save(update_fields=["reloj_tiempo", "reloj_alargue", "reloj_base", "reloj_limite", "reloj_segundos", "reloj_inicio"])
            elif accion in finales or partido.estado == "finalizado" or partido.derrota_reglamentaria:
                if partido.reloj_inicio:
                    partido.reloj_segundos += max(0, int((timezone.now() - partido.reloj_inicio).total_seconds()))
                    partido.reloj_inicio = None
                    partido.save(update_fields=["reloj_segundos", "reloj_inicio"])

            if partido.estado == "finalizado":
                _avanzar_copa(partido)

            if mensaje_notificacion:
                _registrar_historial(request, "Partido", tipo_evento if accion == "registrar_penal" else accion, mensaje_notificacion, partido)
                datos = {
                    "tipo": tipo_evento if accion == "registrar_penal" else accion,
                    "mensaje": mensaje_notificacion,
                    "partido_id": partido.pk,
                    "equipo_local": partido.equipo_local.nombre,
                    "equipo_visitante": partido.equipo_visitante.nombre,
                    "resultado_local": partido.resultado_local,
                    "resultado_visitante": partido.resultado_visitante,
                    "penales_local": partido.penales_local,
                    "penales_visitante": partido.penales_visitante,
                    "equipo_clasificado": partido.equipo_clasificado_id,
                    "estado": partido.estado,
                    "periodo": partido.periodo,
                    "reloj": partido.reloj_datos(),
                    "derrota_reglamentaria": partido.derrota_reglamentaria,
                    "minuto": minuto,
                    "jugador": jugador_nombre,
                    "asistente": asistente_nombre,
                }
                if accion == "tarjeta_amarilla" and estadistica.tarjetas_amarillas == 2:
                    datos["roja_automatica"] = descripcion_roja
                    datos["mensaje_amarilla"] = descripcion

                print("========== ENVIANDO ACTUALIZACION ==========")
                print("PARTIDO:", partido.pk)
                print("DATOS:", datos)

                def enviar_actualizacion(
                    datos=datos,
                    id_partido=partido.pk
                ):
                    channel_layer = get_channel_layer()

                    if channel_layer is not None:
                        async_to_sync(channel_layer.group_send)(
                            f"partido_{id_partido}",
                            {
                                "type": "partido_actualizado",
                                "data": datos
                            }
                        )
                        print(
                            "ACTUALIZACION ENVIADA AL GRUPO:",
                            id_partido
                        )
                    else:
                        print(
                            "ERROR: NO HAY CHANNEL LAYER CONFIGURADO"
                        )

                transaction.on_commit(enviar_actualizacion)

    except IntegrityError:
        messages.error(
            request,
            "No se pudo registrar el acontecimiento. "
            "Inténtalo nuevamente."
        )

    return redirect("partidos")


# ESTADÍSTICAS
# =========================================================



@login_required(login_url="login")
def lista_estadisticas(request):
    """Muestra las estadísticas y el MVP de cada partido."""

    # Obtener estadísticas de los jugadores.
    estadisticas = (
        Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user))
        .select_related(
            "id_jugador",
            "id_partido",
            "id_jugador__id_equipo",
            "id_partido__id_campeonato",
            "id_partido__equipo_local",
            "id_partido__equipo_visitante",
        )
        .order_by(
            "-goles",
            "-asistencias",
            "id_jugador__apellido",
            "id_jugador__nombre",
        )
    )

    # Calcular totales generales.
    totales = estadisticas.aggregate(
        total_goles=Sum("goles"),
        total_asistencias=Sum("asistencias"),
    )

    # Obtener los partidos.
    partidos_query = (
        partidos_permitidos(request.user)
        .select_related(
            "equipo_local",
            "equipo_visitante",
            "id_campeonato",
            "jugador_destacado",
            "jugador_destacado__id_equipo",
        )
    )

    # El administrador puede ver todos los partidos.
    # El delegado solamente ve los partidos de sus equipos.
    if not request.user.is_staff:
        partidos_query = partidos_query.filter(
            Q(equipo_local__usuario_delegado=request.user)
            | Q(equipo_visitante__usuario_delegado=request.user)
        )

    partidos = list(
        partidos_query
        .order_by("-fecha", "-hora")
        .distinct()
    )

    # Cada partido tendrá disponibles solamente
    # los jugadores de sus dos equipos.
    for partido in partidos:
        partido.jugadores_disponibles = (
            Jugador.objects.filter(id_equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user))
            .filter(
                id_equipo__in=[
                    partido.equipo_local_id,
                    partido.equipo_visitante_id,
                ]
            )
            .select_related("id_equipo")
            .order_by("apellido", "nombre")
        )

    # Preparar información para el template.
    contexto = {
        "estadisticas": estadisticas,
        "jugadores": Jugador.objects.filter(id_equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user)).order_by(
            "apellido",
            "nombre"
        ),
        "partidos": partidos,
        "total_registros": estadisticas.count(),
        "total_goles": totales["total_goles"] or 0,
        "total_asistencias": totales["total_asistencias"] or 0,
    }

    return render(
        request,
        "estadisticas.html",
        contexto
    )



@admin_required
@require_POST
def asignar_jugador_destacado(request, pk):
    """Asigna, cambia o quita el MVP de un partido."""

    partido = get_object_or_404(
        partidos_permitidos(request.user).select_related(
            "equipo_local",
            "equipo_visitante",
        ),
        pk=pk,
    )

    destino = "partidos" if request.POST.get("origen") == "partidos" else "estadisticas"

    if partido.estado not in ("en_juego", "descanso", "finalizado"):
        messages.error(request, "El MVP se puede seleccionar después de iniciar el partido.")
        return redirect(destino)
    jugador_id = request.POST.get("jugador_destacado", "").strip()
    if not jugador_id.isdecimal() or len(jugador_id) > 10:
        messages.error(request, "Debes seleccionar un jugador destacado válido.")
        return redirect(destino)

    # El jugador debe pertenecer a uno de los dos equipos del encuentro.
    jugador = Jugador.objects.filter(
        pk=jugador_id,
        id_equipo__in=[
            partido.equipo_local_id,
            partido.equipo_visitante_id,
        ],
    ).first()

    if jugador is None:
        messages.error(
            request,
            "El jugador seleccionado no pertenece a los equipos del partido."
        )
        return redirect(destino)

    partido.jugador_destacado = jugador
    partido.save(update_fields=["jugador_destacado"])

    _registrar_historial(request, 'Jugador', 'Asignar jugador destacado', f'{jugador.nombre} {jugador.apellido} fue seleccionado como MVP.', partido)
    messages.success(
        request,
        f"{jugador.nombre} {jugador.apellido} fue seleccionado como MVP."
    )

    return redirect(destino)



@admin_required
def crear_estadistica(request):
    """Registra las estadísticas de un jugador en un partido."""

    contexto = {
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),
        "jugadores": Jugador.objects.filter(id_equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user)).order_by("apellido", "nombre"),

        "partidos": (
            partidos_permitidos(request.user)
            .select_related(
                "equipo_local",
                "equipo_visitante",
                "id_campeonato",
            )
            .order_by("-fecha", "-hora")
        ),
    }

    return _guardar_modelo(
        request,
        Partido,
        [
            "fecha",
            "hora",
            "id_campeonato",
            "equipo_local",
             "equipo_visitante",
            "arbitro",
            "cancha",
        ],
        "crear_partido.html",
        contexto,
        "partidos",
    )   

@admin_required
def editar_estadistica(request, pk):
    """Actualiza las estadísticas de un jugador."""

    estadistica = get_object_or_404(Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user)), pk=pk)

    contexto = {
        "campeonatos": filtrar_por_propietario(Campeonato.objects.all(), request.user).order_by("nombre"),
        "jugadores": Jugador.objects.filter(id_equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user)).order_by("apellido", "nombre"),

        "partidos": (
            partidos_permitidos(request.user)
            .select_related(
                "equipo_local",
                "equipo_visitante",
                "id_campeonato",
            )
            .order_by("-fecha", "-hora")
        ),

        "estadistica": estadistica,
    }

    return _guardar_modelo(
        request,
        Estadistica,
        [
            "id_partido",
            "id_jugador",
            "goles",
            "asistencias",
            "tarjetas_amarillas",
            "tarjetas_rojas",
        ],
        "editar_estadistica.html",
        contexto,
        "estadisticas",
        instancia=estadistica,
    )


@admin_required
@require_POST
def eliminar_estadistica(request, pk):
    """Elimina una estadística mediante POST."""

    estadistica = get_object_or_404(Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user)), pk=pk)

    return _eliminar_modelo(
        request,
        estadistica,
        "estadisticas",
        "Estadística",
    )


# =========================================================
# SANCIONES: CONSULTAR
# =========================================================

@login_required(login_url="login")
def sanciones(request):
    """Consulta general de sanciones para delegados y administradores."""

    es_admin = request.user.is_staff

    registros = (
        Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user))
        .select_related(
            "id_jugador",
            "id_jugador__id_equipo",
            "id_partido",
            "id_partido__equipo_local",
            "id_partido__equipo_visitante",
        )
        .filter(
            Q(tarjetas_amarillas__gt=0)
            | Q(tarjetas_rojas__gt=0)
        )
        .order_by(
            "-id_partido__fecha",
            "-id_partido__hora"
        )
    )

    resumen = registros.aggregate(
        total_amarillas=Sum("tarjetas_amarillas"),
        total_rojas=Sum("tarjetas_rojas"),
    )

    contexto = {
        "sanciones": registros,
        "es_admin": es_admin,
        "total_amarillas": resumen["total_amarillas"] or 0,
        "total_rojas": resumen["total_rojas"] or 0,
    }

    if es_admin:
        contexto.update({
            "partidos": (
                partidos_permitidos(request.user)
                .select_related("equipo_local", "equipo_visitante")
                .order_by("-fecha", "-hora")
            ),

            "jugadores": (
                Jugador.objects.filter(id_equipo__in=filtrar_por_propietario(Equipo.objects.all(), request.user))
                .select_related("id_equipo")
                .order_by(
                    "id_equipo__nombre",
                    "apellido",
                    "nombre"
                )
            ),

            "equipos": _equipos_permitidos(request.user).order_by("nombre"),
        })

    return render(request, "sanciones.html", contexto)




# =========================================================
# SANCIONES: REGISTRAR
# =========================================================

@admin_required
@require_POST
def registrar_sancion(request):
    """Registra o actualiza las tarjetas de un jugador."""

    jugador_id = request.POST.get("id_jugador", "").strip()
    partido_id = request.POST.get("id_partido", "").strip()

    if not jugador_id or not partido_id:
        messages.error(
            request,
            "Debes seleccionar un partido y un jugador."
        )
        return redirect("sanciones")

    try:
        amarillas = int(
            request.POST.get("tarjetas_amarillas", "0")
        )

        rojas = int(
            request.POST.get("tarjetas_rojas", "0")
        )

        jugador_id = int(jugador_id)
        partido_id = int(partido_id)

        if (
            amarillas < 0
            or rojas < 0
            or jugador_id <= 0
            or partido_id <= 0
        ):
            raise ValueError

        if amarillas >= 2:
            rojas = max(rojas, 1)

    except (TypeError, ValueError):
        messages.error(
            request,
            "Ingresa cantidades enteras no negativas y "
            "selecciona un jugador y partido válidos."
        )
        return redirect("sanciones")

    jugador = get_object_or_404(Jugador.objects.filter(id_equipo__in=_equipos_permitidos(request.user)), pk=jugador_id)
    partido = get_object_or_404(partidos_permitidos(request.user), pk=partido_id)

    equipos_partido = {
        partido.equipo_local_id,
        partido.equipo_visitante_id,
    }

    if jugador.id_equipo_id not in equipos_partido:
        messages.error(
            request,
            "El jugador debe pertenecer a uno de los equipos del partido."
        )
        return redirect("sanciones")

    try:
        with transaction.atomic():

            registro, creado = Estadistica.objects.get_or_create(
                id_jugador=jugador,
                id_partido=partido,

                defaults={
                    "goles": 0,
                    "asistencias": 0,
                    "tarjetas_amarillas": amarillas,
                    "tarjetas_rojas": rojas,
                },
            )

            if not creado:
                registro.tarjetas_amarillas = amarillas
                registro.tarjetas_rojas = rojas

                registro.save(
                    update_fields=[
                        "tarjetas_amarillas",
                        "tarjetas_rojas",
                    ]
                )

    except IntegrityError:
        messages.error(
            request,
            "No fue posible guardar la sanción. Revisa la base de datos."
        )
        return redirect("sanciones")

    if creado:
        _registrar_historial(request, 'Sancion', 'Registrar sancion', 'Sanción registrada correctamente.', None)
        messages.success(
            request,
            "Sanción registrada correctamente."
        )
    else:
        _registrar_historial(request, 'Sancion', 'Registrar sancion', 'Sanción actualizada correctamente.', None)
        messages.success(
            request,
            "Sanción actualizada correctamente."
        )

    return redirect("sanciones")


# =========================================================
# SANCIONES: EDITAR
# =========================================================

@admin_required
def editar_sancion(request, pk):
    """Actualiza las tarjetas de una estadística existente."""

    sancion = get_object_or_404(Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user)), pk=pk)

    if request.method == "POST":

        try:
            amarillas = int(
                request.POST.get("tarjetas_amarillas", "0")
            )

            rojas = int(
                request.POST.get("tarjetas_rojas", "0")
            )

            if amarillas < 0 or rojas < 0:
                raise ValueError

            if amarillas >= 2:
                rojas = max(rojas, 1)

            sancion.tarjetas_amarillas = amarillas
            sancion.tarjetas_rojas = rojas

            sancion.save(
                update_fields=[
                    "tarjetas_amarillas",
                    "tarjetas_rojas",
                ]
            )

            _registrar_historial(request, 'Sancion', 'Editar sancion', 'La sanción se actualizó correctamente.', sancion)
            messages.success(
                request,
                "La sanción se actualizó correctamente."
            )

            return redirect("sanciones")

        except (TypeError, ValueError):
            messages.error(
                request,
                "Ingresa cantidades enteras no negativas."
            )

    return render(
        request,
        "editar_sancion.html",
        {"sancion": sancion},
    )


# =========================================================
# SANCIONES: ELIMINAR
# =========================================================

@admin_required
@require_POST
def eliminar_sancion(request, pk):
    """Elimina las tarjetas sin borrar goles ni asistencias."""

    sancion = get_object_or_404(Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user)), pk=pk)

    if not sancion.goles and not sancion.asistencias:
        sancion.delete()

    else:
        sancion.tarjetas_amarillas = 0
        sancion.tarjetas_rojas = 0

        sancion.save(
            update_fields=[
                "tarjetas_amarillas",
                "tarjetas_rojas",
            ]
        )

    _registrar_historial(request, 'Sancion', 'Eliminar sancion', 'La sanción se eliminó correctamente.', None)
    messages.success(
        request,
        "La sanción se eliminó correctamente."
    )

    return redirect("sanciones")


# =========================================================
# PANEL ADMINISTRATIVO PERSONALIZADO
# =========================================================

@admin_required
@never_cache
def panel_admin(request):
    """Panel administrativo con resumen y próximos partidos."""

    propietario = obtener_propietario(request.user)
    if propietario is None:
        raise Http404
    campeonatos = Campeonato.objects.filter(administrador_propietario=propietario)
    equipos = Equipo.objects.filter(administrador_propietario=propietario)
    jugadores = Jugador.objects.filter(id_equipo__in=equipos)
    partidos = partidos_permitidos(request.user)
    estadisticas = Estadistica.objects.filter(id_partido__in=partidos, id_jugador__in=jugadores)
    total_campeonatos = campeonatos.count()
    total_equipos = equipos.count()
    total_jugadores = jugadores.count()
    total_partidos = partidos.count()

    resumen = estadisticas.aggregate(
        total_goles=Sum("goles"),
        total_asistencias=Sum("asistencias"),
        total_amarillas=Sum("tarjetas_amarillas"),
        total_rojas=Sum("tarjetas_rojas"),
    )

    total_goles = resumen["total_goles"] or 0
    total_asistencias = resumen["total_asistencias"] or 0
    total_amarillas = resumen["total_amarillas"] or 0
    total_rojas = resumen["total_rojas"] or 0

    ultimos_partidos = (
        partidos
        .select_related(
            "equipo_local",
            "equipo_visitante",
            "id_campeonato",
        )
        .order_by("-fecha", "-hora")[:6]
    )

    hoy = timezone.localdate()

    proximos_partidos = (
        partidos
        .filter(fecha__gte=hoy)
        .select_related(
            "equipo_local",
            "equipo_visitante",
            "id_campeonato",
        )
        .order_by("fecha", "hora")[:5]
    )

    goleadores = (
        estadisticas
        .values(
            "id_jugador",
            "id_jugador__nombre",
            "id_jugador__apellido",
        )
        .annotate(total_goles=Sum("goles"))
        .filter(total_goles__gt=0)
        .order_by("-total_goles", "id_jugador__apellido")[:5]
    )

    equipos_destacados = (
        equipos
        .annotate(total_jugadores=Count("jugador"))
        .order_by("-total_jugadores", "nombre")[:5]
    )

    campeonatos_recientes = (
        campeonatos
        .order_by("-fecha_inicio")[:5]
    )

    alertas = []

    if total_campeonatos == 0:
        alertas.append({
            "tipo": "advertencia",
            "titulo": "No hay campeonatos registrados",
            "mensaje": (
                "Crea un campeonato para comenzar a organizar "
                "la competición."
            ),
            "url": "crear_campeonato",
            "accion": "Crear campeonato",
        })

    if total_equipos == 0:
        alertas.append({
            "tipo": "advertencia",
            "titulo": "No hay equipos registrados",
            "mensaje": (
                "Registra los equipos que participarán "
                "en los campeonatos."
            ),
            "url": "crear_equipo",
            "accion": "Registrar equipo",
        })

    if total_jugadores == 0 and total_equipos > 0:
        alertas.append({
            "tipo": "informacion",
            "titulo": "Faltan jugadores",
            "mensaje": (
                "Todavía no hay jugadores registrados "
                "en el sistema."
            ),
            "url": "jugadores",
            "accion": "Ver jugadores",
        })

    if total_partidos == 0 and total_campeonatos > 0:
        alertas.append({
            "tipo": "informacion",
            "titulo": "No hay partidos programados",
            "mensaje": (
                "Puedes comenzar creando los partidos "
                "del campeonato."
            ),
            "url": "crear_partido",
            "accion": "Crear partido",
        })

    usuarios_administrados = list(User.objects.filter(perfil__administrador_propietario=propietario, is_superuser=False).select_related("perfil").order_by("username"))
    for cuenta in usuarios_administrados:
        cuenta.puede_revocar = cuenta.is_staff and cuenta.pk != request.user.pk and _puede_revocar_admin(request.user, propietario, cuenta)
    contexto = {
        "propietario": propietario,
        "usuarios_administrados": usuarios_administrados,

        "total_campeonatos": total_campeonatos,
        "total_equipos": total_equipos,
        "total_jugadores": total_jugadores,
        "total_partidos": total_partidos,

        "total_goles": total_goles,
        "total_asistencias": total_asistencias,
        "total_amarillas": total_amarillas,
        "total_rojas": total_rojas,

        "ultimos_partidos": ultimos_partidos,
        "proximos_partidos": proximos_partidos,
        "goleadores": goleadores,
        "equipos_destacados": equipos_destacados,
        "campeonatos_recientes": campeonatos_recientes,

        "alertas": alertas,
        "total_alertas": len(alertas),
    }

    return render(request, "panel_admin.html", contexto)


# =========================================================
# AUTENTICACIÓN: INICIAR SESIÓN
# =========================================================

@never_cache
def iniciar_sesion(request):
    """Inicia sesión y redirige según el tipo de usuario."""

    if request.user.is_authenticated:

        if request.user.is_staff:
            return redirect("indexadmin")

        return redirect("index")

    datos = (
        request.POST.copy()
        if request.method == "POST"
        else None
    )

    if request.method == "POST":

        identificador = request.POST.get(
            "username",
            ""
        ).strip()

        if "@" in identificador:

            usuario = User.objects.filter(
                email__iexact=identificador
            ).first()

            if usuario:
                datos["username"] = usuario.get_username()

    formulario = AuthenticationForm(
        request,
        data=datos
    )

    if request.method == "POST" and formulario.is_valid():

        usuario = formulario.get_user()

        from .permisos import suspension_activa
        from .middleware import aviso_suspension
        suspension = suspension_activa(usuario)
        if suspension:
            return aviso_suspension(request, suspension)
        login(request, usuario)

        messages.success(
            request,
            f"Bienvenido, {usuario.username}."
        )

        if usuario.is_staff:
            return redirect("indexadmin")

        return redirect("index")

    return render(
        request,
        "iniciarsesion.html",
        {"form": formulario},
    )


# =========================================================
# AUTENTICACIÓN: REGISTRARSE
# =========================================================

def normalizar_rut(valor):
    limpio = re.sub(r"[.\s-]", "", valor).upper()
    if not re.fullmatch(r"[0-9]{7,8}[0-9K]", limpio):
        raise ValidationError("Ingresa un RUT chileno válido.")
    cuerpo, dv = limpio[:-1], limpio[-1]
    cuerpo = str(int(cuerpo))
    if len(cuerpo) < 7:
        raise ValidationError("Ingresa un RUT chileno válido.")
    suma = sum(int(n) * (2 + i % 6) for i, n in enumerate(reversed(cuerpo)))
    esperado = "0123456789K"[(11 - suma % 11) % 11]
    if dv != esperado:
        raise ValidationError("El dígito verificador del RUT no es válido.")
    return f"{cuerpo}-{dv}"


class RegistroDelegadoForm(UserCreationForm):
    first_name = forms.CharField(max_length=150, required=True)
    last_name = forms.CharField(max_length=150, required=True)
    email = forms.EmailField(max_length=254, required=True)
    rut = forms.CharField(max_length=20, required=True)
    telefono = forms.CharField(max_length=25, required=True)

    def clean_email(self):
        correo = self.cleaned_data["email"]
        if User.objects.filter(email__iexact=correo).exists():
            raise ValidationError("Este correo electrónico ya está registrado.")
        return correo

    def clean_rut(self):
        rut = normalizar_rut(self.cleaned_data["rut"])
        if PerfilUsuario.objects.filter(rut=rut).exists():
            raise ValidationError("Este RUT ya está registrado.")
        return rut

    def clean_telefono(self):
        numero = re.sub(r"[\s()-]", "", self.cleaned_data["telefono"])
        if re.fullmatch(r"[2-9][0-9]{8}", numero):
            numero = "+56" + numero
        if not re.fullmatch(r"\+56[2-9][0-9]{8}", numero):
            raise ValidationError("Ingresa un teléfono chileno válido, por ejemplo +56 9 1234 5678.")
        return numero


@never_cache
def registrarse(request):
    if request.user.is_authenticated:
        return redirect("indexadmin" if request.user.is_staff else "index")
    formulario = RegistroDelegadoForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and formulario.is_valid():
        try:
            with transaction.atomic():
                usuario = formulario.save(commit=False)
                for campo in ("first_name", "last_name", "email"):
                    setattr(usuario, campo, formulario.cleaned_data[campo])
                usuario.is_staff = False
                usuario.is_superuser = False
                usuario.save()
                PerfilUsuario.objects.update_or_create(usuario=usuario, defaults={
                    "rol": "delegado", "rut": formulario.cleaned_data["rut"],
                    "telefono": formulario.cleaned_data["telefono"],
                })
            login(request, usuario)
            messages.success(request, "Tu cuenta de delegado fue creada correctamente.")
            return redirect("index")
        except IntegrityError:
            messages.error(request, "No se pudo crear la cuenta. Comprueba que los datos no estén registrados.")
    return render(request, "registrarse.html", {"form": formulario})


# =========================================================
# AUTENTICACIÓN: CERRAR SESIÓN
# =========================================================

@require_POST
def cerrar_sesion(request):
    """Cierra la sesión del usuario actual."""

    logout(request)

    messages.success(
        request,
        "Has cerrado sesión correctamente."
    )

    return redirect("login")

# =========================================================
# FUNCIONES AUXILIARES DEL PANEL DEL DELEGADO
# =========================================================


def _tabla_grupo(grupo):
    """Clasificación calculada exclusivamente con resultados oficiales finalizados."""
    filas = {i.equipo_id: dict(equipo=i.equipo, pj=0, pg=0, pe=0, pp=0,
             gf=0, gc=0, dg=0, pts=0, disciplina=0) for i in grupo.integrantes.all()}
    partidos = list(grupo.partidos.filter(id_campeonato_id=grupo.campeonato_id, ronda="grupos"))
    validos = [p for p in partidos if p.equipo_local_id in filas and p.equipo_visitante_id in filas and p.equipo_local_id != p.equipo_visitante_id]
    finales = [p for p in validos if p.estado == "finalizado"]
    def acumular(tabla, p):
        for a,b,gf,gc in ((p.equipo_local_id,p.equipo_visitante_id,p.resultado_local,p.resultado_visitante), (p.equipo_visitante_id,p.equipo_local_id,p.resultado_visitante,p.resultado_local)):
            f = tabla[a]
            f['pj'] += 1; f['gf'] += gf; f['gc'] += gc; f['dg'] += gf-gc
            f['pg'] += int(gf>gc); f['pe'] += int(gf==gc); f['pp'] += int(gf<gc)
            f['pts'] += 3 if gf>gc else int(gf==gc)
    for p in finales:
        acumular(filas,p)
    for s in Estadistica.objects.filter(id_partido_id__in=[p.pk for p in finales]).values('id_jugador__id_equipo_id').annotate(ta=Sum('tarjetas_amarillas'),tr=Sum('tarjetas_rojas')):
        if s['id_jugador__id_equipo_id'] in filas:
            filas[s['id_jugador__id_equipo_id']]['disciplina'] = s['ta'] + 3*s['tr']
    n = len(filas)
    pares = {frozenset((p.equipo_local_id,p.equipo_visitante_id)) for p in validos}
    completa = bool(grupo.campeonato.fixture_generado and n == grupo.campeonato.equipos_por_grupo and len(partidos)==len(finales)==len(pares)==n*(n-1)//2)
    import hashlib
    import json
    firma = hashlib.sha256(json.dumps([sorted((p.pk,p.equipo_local_id,p.equipo_visitante_id,p.resultado_local,p.resultado_visitante) for p in finales), sorted((i,f['disciplina']) for i,f in filas.items())]).encode()).hexdigest()
    guardado = grupo.desempates if completa and grupo.desempates.get('firma') == firma else {}
    pendientes = []
    from itertools import groupby
    clave = lambda f: (f['pts'],f['dg'],f['gf'])
    orden = []
    for _, bloque in groupby(sorted(filas.values(),key=clave,reverse=True),key=clave):
        bloque = list(bloque)
        mini = {f['equipo'].pk: dict(pj=0,pg=0,pe=0,pp=0,gf=0,gc=0,dg=0,pts=0) for f in bloque}
        for p in finales:
            if p.equipo_local_id in mini and p.equipo_visitante_id in mini:
                acumular(mini,p)
        def desempate(f):
            m = mini[f['equipo'].pk]
            return (m['pts'],m['dg'],m['gf'],-f['disciplina'])
        for _, iguales in groupby(sorted(bloque,key=desempate,reverse=True),key=desempate):
            iguales = sorted(iguales,key=lambda f:(f['equipo'].nombre.casefold(),f['equipo'].pk))
            ids = sorted(f['equipo'].pk for f in iguales)
            llave = ','.join(map(str, ids))
            resultado = guardado.get('ordenes', {}).get(llave, [])
            resuelto = len(ids)>1 and sorted(resultado)==ids
            if resuelto:
                iguales.sort(key=lambda f: resultado.index(f['equipo'].pk))
            elif len(ids)>1:
                pendientes.append(ids)
            for f in iguales:
                f['empate_pendiente'] = len(iguales)>1 and not resuelto
                f['posicion'] = len(orden)+1
                orden.append(f)
    cupos = grupo.campeonato.clasificados_por_grupo
    for f in orden:
        f['zona_clasificacion'] = f['posicion'] <= cupos
        f['clasificado'] = completa and f['zona_clasificacion'] and not f['empate_pendiente']
    return dict(nombre=grupo.nombre, posiciones=orden, completa=completa, jugados=len(finales), total=len(partidos), grupo_id=grupo.pk, firma=firma, pendientes=pendientes, sorteo_resuelto=bool(guardado))


def _obtener_tabla_posiciones(campeonato, equipos_usuario_ids):
    """
    Calcula la tabla general de un campeonato.
    Incluye todos los equipos inscritos y destaca
    los equipos pertenecientes al delegado.

    Solamente considera partidos finalizados.
    """

    # =========================================
    # OBTENER EQUIPOS INSCRITOS
    # =========================================

    inscripciones = (
        InscripcionEquipo.objects
        .filter(campeonato=campeonato)
        .select_related("equipo")
    )

    tabla = {}

    for inscripcion in inscripciones:

        equipo = inscripcion.equipo
        equipo_id = equipo.id_equipo

        tabla[equipo_id] = {
            "equipo": equipo,
            "pj": 0,
            "pg": 0,
            "pe": 0,
            "pp": 0,
            "gf": 0,
            "gc": 0,
            "dg": 0,
            "pts": 0,
            "es_mio": equipo_id in equipos_usuario_ids,
        }

    # =========================================
    # OBTENER PARTIDOS FINALIZADOS
    # =========================================

    partidos = (
        Partido.objects
        .filter(
            id_campeonato=campeonato,
            estado="finalizado",
        )
        .select_related(
            "equipo_local",
            "equipo_visitante",
        )
    )

    # =========================================
    # CALCULAR ESTADÍSTICAS
    # =========================================

    for partido in partidos:

        local_id = partido.equipo_local_id
        visitante_id = partido.equipo_visitante_id

        if local_id not in tabla or visitante_id not in tabla:
            continue

        goles_local = partido.resultado_local
        goles_visitante = partido.resultado_visitante

        local = tabla[local_id]
        visitante = tabla[visitante_id]

        # Partidos jugados

        local["pj"] += 1
        visitante["pj"] += 1

        # Goles a favor y en contra

        local["gf"] += goles_local
        local["gc"] += goles_visitante

        visitante["gf"] += goles_visitante
        visitante["gc"] += goles_local

        # Resultados y puntos

        if goles_local > goles_visitante:

            local["pg"] += 1
            local["pts"] += 3

            visitante["pp"] += 1

        elif goles_local < goles_visitante:

            visitante["pg"] += 1
            visitante["pts"] += 3

            local["pp"] += 1

        else:

            local["pe"] += 1
            visitante["pe"] += 1

            local["pts"] += 1
            visitante["pts"] += 1

    # =========================================
    # CALCULAR DIFERENCIA DE GOLES
    # =========================================

    posiciones = list(tabla.values())

    for fila in posiciones:

        fila["dg"] = fila["gf"] - fila["gc"]

    # =========================================
    # ORDENAR TABLA DE POSICIONES
    # =========================================

    posiciones.sort(
        key=lambda fila: (
            -fila["pts"],
            -fila["dg"],
            -fila["gf"],
            fila["equipo"].nombre.lower(),
        )
    )

    # =========================================
    # ASIGNAR POSICIONES
    # =========================================

    for numero, fila in enumerate(posiciones, start=1):

        fila["posicion"] = numero

    return posiciones



# =========================================================
# INICIO DEL DELEGADO
# =========================================================




# =========================================================
# GESTIÓN DE ÁRBITROS Y CANCHAS
# =========================================================


@admin_required
@never_cache
def recursos_deportivos(request):
    """Permite administrar árbitros y canchas del campeonato."""

    propietario = obtener_propietario(request.user)
    if propietario is None:
        raise Http404
    arbitros = filtrar_por_propietario(Arbitro.objects.all(), request.user)
    canchas = filtrar_por_propietario(Cancha.objects.all(), request.user)

    if request.method == "POST":
        accion = request.POST.get("accion", "").strip()

        # -----------------------------------------
        # REGISTRAR ÁRBITRO
        # -----------------------------------------
        if accion == "crear_arbitro":
            arbitro = Arbitro(
                administrador_propietario=propietario,
                nombre=request.POST.get("nombre", "").strip(),
                apellido=request.POST.get("apellido", "").strip(),
                telefono=request.POST.get("telefono", "").strip(),
                correo=request.POST.get("correo", "").strip(),
            )

            try:
                arbitro.full_clean()
                arbitro.save()
                _registrar_historial(request, 'Recursos', accion, 'Árbitro registrado correctamente.', arbitro)
                messages.success(request, "Árbitro registrado correctamente.")
            except ValidationError as error:
                for mensaje in error.messages:
                    messages.error(request, mensaje)

        # -----------------------------------------
        # EDITAR ÁRBITRO
        # -----------------------------------------
        elif accion == "editar_arbitro":
            id_arbitro = request.POST.get("id_arbitro")
            arbitro = get_object_or_404(arbitros, pk=id_arbitro)

            arbitro.nombre = request.POST.get("nombre", "").strip()
            arbitro.apellido = request.POST.get("apellido", "").strip()
            arbitro.telefono = request.POST.get("telefono", "").strip()
            arbitro.correo = request.POST.get("correo", "").strip()

            try:
                arbitro.full_clean()
                arbitro.save()
                _registrar_historial(request, 'Recursos', accion, 'Árbitro actualizado correctamente.', arbitro)
                messages.success(request, "Árbitro actualizado correctamente.")
            except ValidationError as error:
                for mensaje in error.messages:
                    messages.error(request, mensaje)

        # -----------------------------------------
        # REGISTRAR CANCHA
        # -----------------------------------------
        elif accion == "crear_cancha":
            cancha = Cancha(
                administrador_propietario=propietario,
                nombre=request.POST.get("nombre", "").strip(),
                ubicacion=request.POST.get("ubicacion", "").strip(),
            )

            try:
                cancha.full_clean()
                cancha.save()
                _registrar_historial(request, 'Recursos', accion, 'Cancha registrada correctamente.', cancha)
                messages.success(request, "Cancha registrada correctamente.")
            except ValidationError as error:
                for mensaje in error.messages:
                    messages.error(request, mensaje)

        # -----------------------------------------
        # EDITAR CANCHA
        # -----------------------------------------
        elif accion == "editar_cancha":
            id_cancha = request.POST.get("id_cancha")
            cancha = get_object_or_404(canchas, pk=id_cancha)

            cancha.nombre = request.POST.get("nombre", "").strip()
            cancha.ubicacion = request.POST.get("ubicacion", "").strip()

            try:
                cancha.full_clean()
                cancha.save()
                _registrar_historial(request, 'Recursos', accion, 'Cancha actualizada correctamente.', cancha)
                messages.success(request, "Cancha actualizada correctamente.")
            except ValidationError as error:
                for mensaje in error.messages:
                    messages.error(request, mensaje)

        # -----------------------------------------
        # ELIMINAR ÁRBITRO
        # -----------------------------------------
        elif accion == "eliminar_arbitro":
            id_arbitro = request.POST.get("id_arbitro")
            arbitro = get_object_or_404(arbitros, pk=id_arbitro)

            if arbitro.partidos.exists():
                messages.error(
                    request,
                    "No puedes eliminar este árbitro porque está asignado a uno o más partidos."
                )
            else:
                arbitro.delete()
                _registrar_historial(request, 'Recursos', accion, 'Árbitro eliminado correctamente.', arbitro)
                messages.success(request, "Árbitro eliminado correctamente.")

        # -----------------------------------------
        # ELIMINAR CANCHA
        # -----------------------------------------
        elif accion == "eliminar_cancha":
            id_cancha = request.POST.get("id_cancha")
            cancha = get_object_or_404(canchas, pk=id_cancha)

            if cancha.partidos.exists():
                messages.error(
                    request,
                    "No puedes eliminar esta cancha porque está asignada a uno o más partidos."
                )
            else:
                cancha.delete()
                _registrar_historial(request, 'Recursos', accion, 'Cancha eliminada correctamente.', cancha)
                messages.success(request, "Cancha eliminada correctamente.")

        else:
            messages.error(request, "La acción solicitada no es válida.")

        return redirect("recursos_deportivos")

    contexto = {
        "arbitros": arbitros.order_by("apellido", "nombre"),
        "canchas": canchas.order_by("nombre"),
        "total_arbitros": arbitros.count(),
        "total_canchas": canchas.count(),
    }

    return render(request, "recursos_deportivos.html", contexto)


def inicio_publico(request):
    """Muestra la página de presentación pública de CHAMPMANAGER."""
    return render(request, "Inicio_publico.html")


@never_cache
@require_GET
def partidos_publicos(request):
    """Datos deportivos públicos, sin notificaciones ni operaciones de escritura."""
    estado = request.GET.get("estado", "en_vivo")
    estados = {"en_vivo": ["en_juego", "descanso"], "proximos": ["programado"], "finalizados": ["finalizado"]}
    if estado not in estados:
        return JsonResponse({"error": "Estado inválido"}, status=400)
    qs = Partido.objects.filter(estado__in=estados[estado]).select_related(
        "id_campeonato", "equipo_local", "equipo_visitante", "jugador_destacado", "cancha"
    ).prefetch_related(
        Prefetch("eventos", queryset=EventoPartido.objects.filter(tipo__in=["gol_local", "gol_visitante", "sustitucion", "lesion", "tarjeta_amarilla", "tarjeta_roja", "derrota_reglamentaria"]).order_by("fecha_hora", "pk")),
        Prefetch("estadistica_set", queryset=Estadistica.objects.filter(Q(goles__gt=0) | Q(asistencias__gt=0)).select_related("id_jugador", "id_jugador__id_equipo").order_by("-goles", "-asistencias", "pk"))
    ).order_by(*(["fecha", "hora", "pk"] if estado == "proximos" else ["-fecha", "-hora", "-pk"]))
    pagina = Paginator(qs, 6).get_page(request.GET.get("pagina", 1))
    datos = []
    partidos = list(pagina)
    claves = ("titulares_iniciales", "suplentes_iniciales", "activos", "suplentes", "lesionados")
    ids = {pk for partido in partidos for grupo in partido.alineacion.values()
           for clave in claves for pk in grupo.get(clave, [])}
    nombres = {j.pk: str(j) for j in Jugador.objects.filter(pk__in=ids).only("nombre", "apellido")}
    for partido in partidos:
        alineaciones = []
        for equipo in (partido.equipo_local, partido.equipo_visitante):
            grupo = partido.alineacion.get(str(equipo.pk), {})
            if not grupo:
                continue
            alineaciones.append({"equipo": equipo.nombre, "cambios": grupo.get("cambios", 0),
                "inicial_disponible": "titulares_iniciales" in grupo,
                **{clave: [nombres.get(pk, "Jugador sin registro") for pk in grupo.get(clave, [])] for clave in claves}})
        derrota = partido.derrota_reglamentaria
        datos.append({
            "modalidad": partido.id_campeonato.get_modalidad_display() if partido.id_campeonato.modalidad else None,
            "minimo": partido.id_campeonato.minimo_jugadores,
            "limite_sustituciones": partido.id_campeonato.limite_sustituciones,
            "alineaciones": alineaciones,
            "derrota_reglamentaria": {k: derrota.get(k) for k in ("equipo", "causa", "minuto", "jugadores", "minimo", "real_local", "real_visitante")} if derrota else None,
            "eventos_deportivos": [{"tipo": e.get_tipo_display(), "descripcion": e.descripcion, "minuto": e.minuto} for e in partido.eventos.all() if e.tipo not in ("gol_local", "gol_visitante")],
            "id": partido.pk, "campeonato": partido.id_campeonato.nombre,
            "local": partido.equipo_local.nombre, "visitante": partido.equipo_visitante.nombre,
            "escudo_local": reverse("ver_escudo", args=[partido.equipo_local_id]), "escudo_visitante": reverse("ver_escudo", args=[partido.equipo_visitante_id]),
            "fecha": partido.fecha.strftime("%d/%m/%Y"), "hora": partido.hora.strftime("%H:%M") if partido.hora else "Por definir",
            "cancha": partido.cancha.nombre if partido.cancha else "", "estado": partido.get_estado_display(),
            "reloj": partido.reloj_datos(), "periodo": partido.get_periodo_display(), "resultado_local": partido.resultado_local, "resultado_visitante": partido.resultado_visitante,
            "penales_local": partido.penales_local, "penales_visitante": partido.penales_visitante,
            "mvp": str(partido.jugador_destacado) if partido.jugador_destacado else None,
            "goles": [{"descripcion": e.descripcion, "minuto": e.minuto} for e in partido.eventos.all() if e.tipo in ("gol_local", "gol_visitante")],
            "estadisticas": [{"jugador": str(e.id_jugador), "equipo": e.id_jugador.id_equipo.nombre, "goles": e.goles, "asistencias": e.asistencias} for e in partido.estadistica_set.all()],
        })
    return JsonResponse({"partidos": datos, "pagina": pagina.number, "paginas": pagina.paginator.num_pages, "total": pagina.paginator.count})


@never_cache
@require_GET
def rankings_publicos(request):
    return _datos_rankings(request, Campeonato.objects.all())

@login_required(login_url='login')
@never_cache
@require_GET
def rankings_privados(request):
    return _datos_rankings(request, filtrar_por_propietario(Campeonato.objects.all(), request.user))

def _datos_rankings(request, campeonatos):
    campeonatos = campeonatos.order_by('-fecha_inicio', '-pk')
    opciones = list(campeonatos.values('id_campeonato', 'nombre', 'tipo'))
    respuesta = {'campeonatos': opciones, 'campeonato': None}
    if not opciones:
        return JsonResponse(respuesta)
    elegido = request.GET.get('campeonato') or str(opciones[0]['id_campeonato'])
    if not elegido.isdecimal() or len(elegido) > 10:
        return JsonResponse({'error': 'Campeonato inválido'}, status=400)
    c = get_object_or_404(campeonatos, pk=int(elegido))
    base = Estadistica.objects.filter(id_partido__id_campeonato=c, id_partido__estado='finalizado')
    campos = ('id_jugador', 'id_jugador__nombre', 'id_jugador__apellido', 'id_jugador__id_equipo__nombre')
    def ranking(campo):
        filas = base.values(*campos).annotate(total=Sum(campo)).filter(total__gt=0).order_by('-total', 'id_jugador__apellido', 'id_jugador')
        return [{'jugador': f"{f['id_jugador__nombre']} {f['id_jugador__apellido']}", 'equipo': f['id_jugador__id_equipo__nombre'], 'total': f['total']} for f in filas]
    mvp = Partido.objects.filter(id_campeonato=c, estado='finalizado', jugador_destacado__isnull=False).values('jugador_destacado', 'jugador_destacado__nombre', 'jugador_destacado__apellido', 'jugador_destacado__id_equipo__nombre').annotate(total=Count('pk')).order_by('-total', 'jugador_destacado__apellido', 'jugador_destacado')
    respuesta.update(campeonato=c.pk, tipo=c.tipo, goleadores=ranking('goles'), asistidores=ranking('asistencias'), mvp=[{'jugador': f"{f['jugador_destacado__nombre']} {f['jugador_destacado__apellido']}", 'equipo': f['jugador_destacado__id_equipo__nombre'], 'total': f['total']} for f in mvp], posiciones=[], rondas=[], campeon=c.campeon.nombre if c.campeon else None)
    if c.tipo == 'liga':
        respuesta['posiciones'] = [dict({k: f[k] for k in ('posicion','pj','pg','pe','pp','gf','gc','dg','pts')}, equipo=f['equipo'].nombre, escudo=reverse('ver_escudo', args=[f['equipo'].pk])) for f in _obtener_tabla_posiciones(c, set())]
    elif c.tipo == 'grupos':
        respuesta['grupos'] = []
        respuesta['clasificados_por_grupo'] = c.clasificados_por_grupo
        for g in c.grupos.prefetch_related('integrantes__equipo'):
            tabla = _tabla_grupo(g)
            tabla['posiciones'] = [dict(f, equipo=f['equipo'].nombre, escudo=reverse('ver_escudo', args=[f['equipo'].pk])) for f in tabla['posiciones']]
            respuesta['grupos'].append(tabla)
    if c.tipo in ("copa", "grupos") and c.fixture_generado and Partido.objects.filter(id_campeonato=c).exclude(ronda="grupos").exists():
        for ronda in _rondas_copa(c):
            encuentros = []
            for e in ronda['encuentros']:
                p = e['partido']
                encuentros.append({'numero': e['numero'], 'estado': p.get_estado_display() if p else 'Por definir', 'escudo_local': reverse('ver_escudo', args=[p.equipo_local_id]) if p else '', 'escudo_visitante': reverse('ver_escudo', args=[p.equipo_visitante_id]) if p else '', 'local': p.equipo_local.nombre if p else 'Por definir', 'visitante': p.equipo_visitante.nombre if p else 'Por definir', 'marcador': f'{p.resultado_local} - {p.resultado_visitante}' if p and p.estado != 'programado' else 'vs', 'penales': f'{p.penales_local} - {p.penales_visitante}' if p and p.penales_local is not None and p.penales_visitante is not None else None, 'clasificado': p.equipo_clasificado.nombre if p and p.equipo_clasificado else None})
            respuesta['rondas'].append({'nombre': ronda['nombre'], 'encuentros': encuentros})
    return JsonResponse(respuesta)

# ACTA PDF: acceso restringido a participantes y administradores.
@never_cache
@login_required(login_url="login")
@require_GET
def descargar_acta_partido(request, pk):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from django.http import FileResponse
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, Image as PDFImage

    partidos = partidos_permitidos(request.user).filter(estado="finalizado", jugador_destacado__isnull=False).select_related(
        "id_campeonato", "equipo_local", "equipo_visitante", "arbitro",
        "cancha", "jugador_destacado", "equipo_clasificado")
    if not request.user.is_staff:
        partidos = partidos.filter(Q(equipo_local__usuario_delegado=request.user) |
                                   Q(equipo_visitante__usuario_delegado=request.user))
    partido = get_object_or_404(partidos, pk=pk)
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=36, rightMargin=36,
                            topMargin=42, bottomMargin=42, title=f"Acta partido {pk}")
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="CeldaActa", fontName="Helvetica", fontSize=9, leading=12, splitLongWords=True))
    styles.add(ParagraphStyle(name="CabeceraActa", parent=styles["CeldaActa"], fontName="Helvetica-Bold", textColor=colors.white))
    styles["Heading2"].textColor = colors.HexColor("#b91c1c")
    story = []
    def p(value, style="BodyText"):
        return Paragraph(escape(str(value)), styles[style])
    def tabla(titulo, headers, rows, widths):
        story.append(p(titulo, "Heading2"))
        if not rows:
            story.append(p("Sin registros."))
            return
        data = [[p(x, "CabeceraActa") for x in headers]] + [[p(x, "CeldaActa") for x in row] for row in rows]
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#111827")),
            ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, colors.HexColor("#f3f4f6")]),
            ("VALIGN", (0,0), (-1,-1), "TOP"), ("BOTTOMPADDING", (0,0), (-1,-1), 7),
            ("TOPPADDING", (0,0), (-1,-1), 7)]))
        story.extend([t, Spacer(1, 8)])
    story.extend([p("CHAMPMANAGER", "Title"), p("ACTA OFICIAL DEL PARTIDO", "Heading2"),
                  p(f"{partido.id_campeonato.nombre} | {partido.get_ronda_display() or 'Sin ronda'} | Partido #{pk}"),
                  p(f"{partido.equipo_local}  {partido.resultado_local} - {partido.resultado_visitante}  {partido.equipo_visitante}", "Heading1")])
    escudos = []
    for equipo in (partido.equipo_local, partido.equipo_visitante):
        datos = EscudoEquipo.objects.filter(equipo=equipo).values_list("imagen", flat=True).first()
        escudos.append(PDFImage(BytesIO(bytes(datos)), width=36, height=36, kind="proportional") if datos else p("Escudo no registrado"))
    story.append(Table([escudos], colWidths=[250, 250]))
    if partido.penales_local is not None and partido.penales_visitante is not None:
        story.append(p(f"Tanda de penales: {partido.penales_local} - {partido.penales_visitante}"))
    ganador = partido.equipo_clasificado
    if not ganador:
        if partido.resultado_local > partido.resultado_visitante:
            ganador = partido.equipo_local
        elif partido.resultado_visitante > partido.resultado_local:
            ganador = partido.equipo_visitante
        elif partido.penales_local is not None and partido.penales_visitante is not None:
            if partido.penales_local != partido.penales_visitante:
                ganador = partido.equipo_local if partido.penales_local > partido.penales_visitante else partido.equipo_visitante
    for texto in [f"Estado: Finalizado", f"Fecha: {partido.fecha:%d/%m/%Y} | Hora: {partido.hora.strftime('%H:%M') if partido.hora else 'Sin asignar'}",
                  f"Cancha: {partido.cancha or 'Sin asignar'}", f"Árbitro: {partido.arbitro or 'Sin asignar'}",
                  f"Resultado: {ganador or 'Empate'}", f"MVP: {partido.jugador_destacado or 'Sin asignar'}"]:
        story.append(p(texto))
    if partido.derrota_reglamentaria:
        d = partido.derrota_reglamentaria
        causa = {"expulsion": "Expulsión", "lesion": "Lesión"}.get(d.get("causa"), "Inferioridad numérica")
        story.append(p("Derrota reglamentaria", "Heading2"))
        for texto in (
            f"Equipo afectado: {d.get('equipo', 'Sin registro')}",
            f"Causa: {causa} | Minuto: {d.get('minuto', '-')}",
            f"Jugadores disponibles: {d.get('jugadores', '-')} | Mínimo: {d.get('minimo', '-')}",
            f"Marcador real: {d.get('real_local', '-')} - {d.get('real_visitante', '-')}",
            f"Marcador oficial: {partido.resultado_local} - {partido.resultado_visitante}",
            "El resultado oficial se utiliza para la clasificación. Los goles administrativos no se asignan a jugadores.",
        ):
            story.append(p(texto))
    if partido.alineacion:
        story.append(p(f"Modalidad: {partido.id_campeonato.get_modalidad_display()} | Mínimo: {partido.id_campeonato.minimo_jugadores}"))
        for equipo in (partido.equipo_local, partido.equipo_visitante):
            datos = partido.alineacion.get(str(equipo.pk), {})
            if not datos:
                continue
            story.append(p(f"Sustituciones realizadas por {equipo}: {datos.get('cambios', 0)}"))
            grupos = [("Titular inicial", "titulares_iniciales"), ("Suplente inicial", "suplentes_iniciales"),
                      ("En cancha al cierre", "activos"), ("Suplente disponible al cierre", "suplentes"), ("Salida por lesión", "lesionados")]
            ids = {pk for _, clave in grupos for pk in datos.get(clave, [])}
            jugadores = Jugador.objects.in_bulk(ids)
            filas = [[etiqueta, str(jugadores[pk]) if pk in jugadores else f"Jugador #{pk} (sin registro actual)"]
                     for etiqueta, clave in grupos for pk in datos.get(clave, [])]
            if "titulares_iniciales" not in datos:
                story.append(p("No se conservó la alineación inicial de este encuentro; se muestra el registro disponible al cierre."))
            tabla(f"Alineación: {equipo}", ["Registro", "Jugador"], filas, [180, 323])
    tabla("Estadísticas individuales", ["Jugador", "Equipo", "G", "A", "TA", "TR"],
          [[s.id_jugador, s.id_jugador.id_equipo, s.goles, s.asistencias, s.tarjetas_amarillas, s.tarjetas_rojas]
           for s in Estadistica.objects.filter(id_partido__in=partidos_permitidos(request.user)).filter(id_partido=partido).select_related("id_jugador__id_equipo").order_by("id_jugador__id_equipo__nombre", "id_jugador__apellido")], [155, 168, 45, 45, 45, 45])
    story.append(p("G: goles | A: asistencias | TA: amarillas | TR: rojas. Los penales de la tanda se registran aparte."))
    tabla("Acontecimientos", ["Min.", "Evento", "Jugador / descripción"],
          [[e.minuto if e.minuto is not None else "-", e.get_tipo_display(), " | ".join(filter(None, [str(e.jugador) if e.jugador else "", e.descripcion])) or "-"]
           for e in partido.eventos.select_related("jugador").order_by("fecha_hora", "pk")], [40, 160, 303])
    penales = [[l.orden, l.equipo, l.jugador or "Sin registro", "Convertido" if l.convertido else "Fallado"]
               for l in partido.lanzamientos_penales.select_related("equipo", "jugador").order_by("orden")]
    if penales:
        tabla("Lanzamientos de penales", ["N°", "Equipo", "Jugador", "Resultado"], penales, [35, 155, 208, 105])
    story.append(KeepTogether([Spacer(1, 32), p("________________________        ________________________"), p("Firma del árbitro                                      Firma del administrador"), Spacer(1, 8), p("Acta generada a partir de los registros del sistema; pendiente de firma.")]))
    def pie(canvas, doc):
        canvas.setStrokeColor(colors.HexColor("#dc2626"))
        canvas.line(36, 32, A4[0]-36, 32)
        canvas.setFont("Helvetica", 8)
        canvas.drawString(36, 20, f"CHAMPMANAGER | Partido #{pk}")
        canvas.drawRightString(A4[0]-36, 20, f"Página {doc.page}")
    doc.build(story, onFirstPage=pie, onLaterPages=pie)
    buffer.seek(0)
    return FileResponse(buffer, as_attachment=True, filename=f"acta_partido_{pk}.pdf", content_type="application/pdf")


from .models import HistorialActividad
from django.utils.dateparse import parse_date


def _registrar_historial(request, modulo, accion, detalle, objeto=None):
    if not request.user.is_authenticated:
        return
    if objeto is not None:
        detalle = f"{detalle} | {objeto}"
    HistorialActividad.objects.create(
        administrador_propietario=obtener_propietario(request.user),
        usuario=request.user, nombre_usuario=request.user.get_username(),
        rol="Superadministrador" if request.user.is_superuser else "Administrador" if request.user.is_staff else "Delegado",
        modulo=modulo, accion=accion, detalle=str(detalle),
    )


@admin_required
@never_cache
@require_GET
def historial_actividad(request):
    base = filtrar_por_propietario(HistorialActividad.objects.all(), request.user)
    registros = base
    filtros = {k: request.GET.get(k, "").strip()[:150] for k in ("q", "modulo", "accion", "fecha")}
    if filtros["q"]:
        registros = registros.filter(Q(nombre_usuario__icontains=filtros["q"]) | Q(detalle__icontains=filtros["q"]))
    for campo in ("modulo", "accion"):
        if filtros[campo]:
            registros = registros.filter(**{campo: filtros[campo]})
    try:
        fecha = parse_date(filtros["fecha"])
    except ValueError:
        fecha = None
    if fecha:
        registros = registros.filter(fecha__date=fecha)
    pagina = Paginator(registros, 15).get_page(request.GET.get("pagina"))
    parametros = request.GET.copy()
    parametros.pop("pagina", None)
    return render(request, "Indexadmin.html", {
        "modo_historial": True, "historial": pagina, "filtros": filtros,
        "parametros": parametros.urlencode(),
        "modulos_historial": base.order_by("modulo").values_list("modulo", flat=True).distinct(),
        "acciones_historial": base.order_by("accion").values_list("accion", flat=True).distinct(),
    })


from .models import EscudoEquipo
from django.http import HttpResponse
from django.urls import reverse

@require_GET
def ver_escudo(request, pk):
    imagen = EscudoEquipo.objects.filter(equipo_id=pk).values_list("imagen", flat=True).first()
    if imagen:
        respuesta = HttpResponse(bytes(imagen), content_type="image/png")
    else:
        respuesta = HttpResponse('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><path fill="#e5e7eb" stroke="#64748b" stroke-width="3" d="M8 6h48v28c0 12-12 20-24 26C20 54 8 46 8 34Z"/><path fill="#94a3b8" d="M32 12v40C20 46 14 40 14 32V12Z"/></svg>', content_type="image/svg+xml")
    respuesta["Cache-Control"] = "no-cache"
    respuesta["X-Content-Type-Options"] = "nosniff"
    return respuesta

def _procesar_escudo(archivo):
    from io import BytesIO
    from PIL import Image, ImageOps, UnidentifiedImageError
    if not archivo or archivo.size > 2 * 1024 * 1024:
        raise ValidationError("Selecciona una imagen de hasta 2 MB.")
    try:
        with Image.open(archivo) as im:
            if im.format not in ("PNG", "JPEG", "WEBP") or im.width * im.height > 16000000:
                raise ValueError("Formato o dimensiones no permitidos")
            im = ImageOps.exif_transpose(im).convert("RGBA")
            im.thumbnail((256, 256), Image.Resampling.LANCZOS)
            buffer = BytesIO()
            im.save(buffer, format="PNG")
            return buffer.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError, UnidentifiedImageError):
        raise ValidationError("Imagen inválida. Usa PNG, JPG o WebP.")


@login_required(login_url="login")
@require_POST
def editar_escudo(request, pk):
    from io import BytesIO
    from PIL import Image, ImageOps, UnidentifiedImageError
    equipo = get_object_or_404(filtrar_por_propietario(Equipo.objects.all(), request.user), pk=pk)
    if not request.user.is_staff and equipo.usuario_delegado_id != request.user.pk:
        return HttpResponse("No tienes permiso.", status=403)
    if request.POST.get("accion") == "quitar":
        with transaction.atomic():
            EscudoEquipo.objects.filter(equipo=equipo).delete()
            _registrar_historial(request, "Equipo", "Quitar escudo", equipo.nombre)
        messages.success(request, "Escudo eliminado.")
        return redirect("equipos")
    try:
        datos = _procesar_escudo(request.FILES.get("escudo"))
    except ValidationError as error:
        messages.error(request, error.messages[0])
        return redirect("equipos")
    with transaction.atomic():
        EscudoEquipo.objects.update_or_create(equipo=equipo, defaults={"imagen": datos})
        _registrar_historial(request, "Equipo", "Cambiar escudo", equipo.nombre)
    messages.success(request, "Escudo actualizado correctamente.")
    return redirect("equipos")


@admin_required
@require_POST
def configurar_partido(request, pk):
    with transaction.atomic():
        partido = get_object_or_404(partidos_permitidos(request.user, Partido.objects.select_for_update()), pk=pk)
        destino = f"{reverse('campeonatos')}?programacion={partido.id_campeonato_id}#programacion"
        if partido.estado != "programado":
            messages.error(request, "Solo puedes configurar partidos programados.")
            return redirect(destino)
        Formulario = modelform_factory(Partido, fields=["fecha", "hora", "arbitro", "cancha"])
        form = Formulario(request.POST, instance=partido)
        for campo, modelo in (("arbitro", Arbitro), ("cancha", Cancha)):
            form.fields[campo].queryset = filtrar_por_propietario(modelo.objects.all(), request.user)
        for campo in ("hora", "arbitro", "cancha"):
            form.fields[campo].required = True
        if not form.is_valid():
            messages.error(request, "Programación inválida: " + "; ".join(str(error) for errores in form.errors.values() for error in errores))
            return redirect(destino)
        partido = form.save(commit=False)
        partido.save(update_fields=["fecha", "hora", "arbitro", "cancha"])
        _registrar_historial(request, "Partido", "Editar", "Programación actualizada: fecha, hora, árbitro y cancha.", partido)
    messages.success(request, "Programación guardada correctamente.")
    return redirect(destino)


@never_cache
@require_GET
def relojes_partidos(request):
    ids = request.GET.get("ids", "").split(",")[:100]
    ids = [int(i) for i in ids if i.isdecimal() and len(i) <= 10]
    qs = Partido.objects.filter(pk__in=ids)
    return JsonResponse({"ahora": timezone.now().isoformat(), "relojes": {str(p.pk): p.reloj_datos() for p in qs}})


from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.validators import UnicodeUsernameValidator

class CuentaForm(forms.Form):
    username = forms.CharField(label="Nombre de usuario", max_length=150, validators=[UnicodeUsernameValidator()])
    first_name = forms.CharField(label="Nombre", max_length=150)
    last_name = forms.CharField(label="Apellido", max_length=150)
    email = forms.EmailField(label="Correo electrónico", max_length=254)
    rut = forms.CharField(label="RUT", max_length=20)
    telefono = forms.CharField(label="Teléfono", max_length=25)

    def __init__(self, usuario, *args, **kwargs):
        self.usuario = usuario
        super().__init__(*args, **kwargs)
        if usuario.is_staff:
            self.fields['rut'].required = False
            self.fields['telefono'].required = False

    def clean_username(self):
        nombre = self.cleaned_data['username']
        if User.objects.exclude(pk=self.usuario.pk).filter(username__iexact=nombre).exists():
            raise ValidationError("Este usuario ya existe.")
        return nombre

    def clean_email(self):
        correo = self.cleaned_data['email']
        if User.objects.exclude(pk=self.usuario.pk).filter(email__iexact=correo).exists():
            raise ValidationError("Este correo ya está registrado.")
        return correo

    def clean_rut(self):
        valor = self.cleaned_data['rut']
        if not valor:
            return None
        rut = normalizar_rut(valor)
        if PerfilUsuario.objects.exclude(usuario=self.usuario).filter(rut=rut).exists():
            raise ValidationError("Este RUT ya está registrado.")
        return rut

    def clean_telefono(self):
        if not self.cleaned_data['telefono']:
            return ''
        return RegistroDelegadoForm.clean_telefono(self)


@login_required(login_url="login")
@never_cache
def configuracion(request):
    usuario = request.user
    perfil = PerfilUsuario.objects.filter(usuario=usuario).first()
    inicial = {campo: getattr(usuario, campo) for campo in ('username','first_name','last_name','email')}
    inicial.update(rut=perfil.rut if perfil else '', telefono=perfil.telefono if perfil else '')
    accion = request.POST.get('accion') if request.method == 'POST' else None
    form = CuentaForm(usuario, request.POST if accion == 'perfil' else None, initial=inicial)
    clave = PasswordChangeForm(usuario, request.POST if accion == 'clave' else None)
    if accion == 'perfil' and form.is_valid():
        try:
            with transaction.atomic():
                for campo in ('username','first_name','last_name','email'):
                    setattr(usuario, campo, form.cleaned_data[campo])
                usuario.save(update_fields=['username','first_name','last_name','email'])
                PerfilUsuario.objects.update_or_create(usuario=usuario, defaults={'rut':form.cleaned_data['rut'], 'telefono':form.cleaned_data['telefono'], 'rol':'administrador' if usuario.is_staff else 'delegado'})
                Equipo.objects.filter(usuario_delegado=usuario).update(delegado=usuario.get_full_name())
                _registrar_historial(request, 'Cuenta', 'Editar', 'Perfil actualizado.')
            messages.success(request, 'Datos actualizados correctamente.')
            return redirect('configuracion')
        except IntegrityError:
            form.add_error(None, 'No se pudo guardar. Comprueba los datos duplicados.')
    elif accion == 'clave' and clave.is_valid():
        clave.save()
        update_session_auth_hash(request, usuario)
        _registrar_historial(request, 'Cuenta', 'Editar', 'Contraseña actualizada.')
        messages.success(request, 'Contraseña actualizada correctamente.')
        return redirect('configuracion')
    elif accion == 'eliminar':
        if usuario.is_staff or usuario.is_superuser:
            messages.error(request, 'Las cuentas administrativas no se pueden eliminar desde esta sección.')
        elif not usuario.check_password(request.POST.get('password', '')) or request.POST.get('confirmar') != 'si':
            messages.error(request, 'Confirma la eliminación e ingresa tu contraseña correcta.')
        else:
            with transaction.atomic():
                _registrar_historial(request, 'Cuenta', 'Eliminar', 'Cuenta eliminada por su titular.')
                Equipo.objects.filter(usuario_delegado=usuario).update(delegado='Sin delegado asignado')
                usuario.delete()
            logout(request)
            return redirect('inicio_publico')
    return render(request, 'configuracion.html', {'form':form, 'clave':clave})


from .models import Reclamacion, EvidenciaReclamacion
from django.http import HttpResponse

@login_required(login_url="login")
@never_cache
def reclamaciones(request):
    propietario = obtener_propietario(request.user)
    if propietario is None:
        return HttpResponse(status=403)
    if request.method == "POST":
        if request.user.is_staff:
            return HttpResponse(status=403)
        titulo = request.POST.get("titulo", "").strip()
        descripcion = request.POST.get("descripcion", "").strip()
        adjuntos = request.FILES.getlist("evidencias")
        try:
            if not titulo or len(titulo)>150 or not descripcion or len(descripcion)>5000:
                raise ValidationError("Completa el título y la descripción dentro de los límites indicados.")
            if len(adjuntos)>3:
                raise ValidationError("Máximo tres evidencias.")
            preparados = []
            for archivo in adjuntos:
                if not archivo.size or archivo.size > 2*1024*1024:
                    raise ValidationError("Cada evidencia debe pesar como máximo 2 MB.")
                datos = archivo.read()
                if archivo.name.lower().endswith(".pdf") and datos.startswith(b"%PDF-"):
                    preparados.append((archivo.name[:150], datos, "application/pdf"))
                else:
                    from PIL import Image
                    from io import BytesIO
                    try:
                        with Image.open(BytesIO(datos)) as imagen:
                            if imagen.format not in ("PNG", "JPEG", "WEBP") or imagen.width*imagen.height>16000000:
                                raise ValueError()
                            imagen.thumbnail((1600,1600))
                            salida = BytesIO()
                            imagen.convert("RGB").save(salida, format="JPEG", quality=85)
                        preparados.append((archivo.name[:140]+".jpg", salida.getvalue(), "image/jpeg"))
                    except Exception:
                        raise ValidationError("Solo se permiten imágenes válidas o archivos PDF.")
            with transaction.atomic():
                reclamo = Reclamacion.objects.create(usuario=request.user, administrador_propietario=propietario, titulo=titulo, descripcion=descripcion)
                for nombre, datos, tipo in preparados:
                    EvidenciaReclamacion.objects.create(reclamacion=reclamo, nombre=nombre, contenido=datos, tipo=tipo)
                _registrar_historial(request, "Reclamaciones", "Crear", "Reclamación registrada", reclamo)
            messages.success(request, "Reclamación enviada correctamente.")
            return redirect("reclamaciones")
        except ValidationError as error:
            messages.error(request, error.messages[0])
    registros = filtrar_por_propietario(Reclamacion.objects.all(), request.user).select_related("usuario").order_by("-fecha", "-pk").prefetch_related(Prefetch("evidencias", queryset=EvidenciaReclamacion.objects.defer("contenido")))
    if not request.user.is_staff:
        registros = registros.filter(usuario=request.user)
    estado = request.GET.get("estado", "")
    if estado in ("pendiente", "aceptada", "rechazada"):
        registros = registros.filter(estado=estado)
    return render(request, "reclamaciones.html", {"pagina": Paginator(registros, 6).get_page(request.GET.get("page")), "estado": estado, "titulo": request.POST.get("titulo", ""), "descripcion": request.POST.get("descripcion", "")})

@admin_required
@require_POST
def resolver_reclamacion(request, pk):
    estado = request.POST.get("estado")
    respuesta = request.POST.get("respuesta", "").strip()
    with transaction.atomic():
        reclamo = get_object_or_404(filtrar_por_propietario(Reclamacion.objects.select_for_update(), request.user), pk=pk)
        if reclamo.estado != "pendiente" or estado not in ("aceptada", "rechazada") or not respuesta or len(respuesta)>5000:
            messages.error(request, "La reclamación debe estar pendiente y la resolución requiere una respuesta válida.")
        else:
            reclamo.estado = estado
            reclamo.respuesta = respuesta
            reclamo.resuelta = timezone.now()
            reclamo.resuelta_por = request.user
            reclamo.save()
            _registrar_historial(request, "Reclamaciones", "Resolver", estado, reclamo)
            messages.success(request, "Resolución registrada.")
    return redirect("reclamaciones")

@login_required(login_url="login")
@require_GET
@never_cache
def descargar_evidencia(request, pk):
    evidencias = EvidenciaReclamacion.objects.filter(reclamacion__in=filtrar_por_propietario(Reclamacion.objects.all(), request.user))
    if not request.user.is_staff:
        evidencias = evidencias.filter(reclamacion__usuario=request.user)
    evidencia = get_object_or_404(evidencias, pk=pk)
    from django.utils.http import content_disposition_header
    respuesta = HttpResponse(bytes(evidencia.contenido), content_type="application/octet-stream")
    respuesta["Content-Disposition"] = content_disposition_header(True, evidencia.nombre)
    respuesta["X-Content-Type-Options"] = "nosniff"
    return respuesta


@login_required(login_url="login")
@require_POST
def eliminar_reclamacion(request, pk):
    with transaction.atomic():
        registros = filtrar_por_propietario(Reclamacion.objects.select_for_update(), request.user)
        if not request.user.is_staff:
            registros = registros.filter(usuario=request.user)
        reclamo = get_object_or_404(registros, pk=pk)
        if not request.user.is_staff and reclamo.estado != "pendiente":
            return HttpResponse(status=403)
        detalle = f"Reclamación #{reclamo.pk} eliminada (estado: {reclamo.estado})."
        reclamo.delete()
        _registrar_historial(request, "Reclamaciones", "Eliminar", detalle)
    messages.success(request, "Reclamación y evidencias eliminadas correctamente.")
    return redirect("reclamaciones")


@admin_required
@require_POST
@transaction.atomic
def asociar_delegado(request):
    propietario = obtener_propietario(request.user)
    if propietario is None:
        raise Http404
    nombre = request.POST.get("username", "").strip()
    usuario = get_object_or_404(User.objects.select_for_update(), username=nombre, is_active=True, is_staff=False, is_superuser=False)
    perfil = get_object_or_404(PerfilUsuario.objects.select_for_update(), usuario=usuario, rol="delegado")
    if perfil.administrador_propietario_id not in (None, propietario.pk):
        raise Http404
    if Equipo.objects.filter(usuario_delegado=usuario).exclude(administrador_propietario=propietario).exists():
        raise Http404
    if perfil.administrador_propietario_id is None:
        perfil.administrador_propietario = propietario
        perfil.save(update_fields=["administrador_propietario"])
        _registrar_historial(request, "Permisos administrativos", "Asociar delegado", f"usuario_id={usuario.pk}")
    messages.success(request, "Delegado asociado correctamente.")
    return redirect("admin_panel")


# El historial de ascensos conserva el identificador estable del destinatario.
def _puede_revocar_admin(actor, propietario, cuenta):
    if cuenta.is_superuser or cuenta.pk == actor.pk:
        return False
    if actor.pk == propietario.pk:
        return True
    ultimo = HistorialActividad.objects.filter(
        administrador_propietario=propietario, modulo="Permisos administrativos",
        accion="Ascender administrador", detalle=f"usuario_id={cuenta.pk}"
    ).order_by("-fecha", "-pk").first()
    return ultimo is not None and ultimo.usuario_id == actor.pk


@admin_required
@require_POST
@transaction.atomic
def gestionar_permiso_administrador(request, pk):
    propietario = obtener_propietario(request.user)
    if propietario is None:
        raise Http404
    # Serializar cambios de permisos dentro de una misma administración.
    User.objects.select_for_update().get(pk=propietario.pk)
    actor = User.objects.get(pk=request.user.pk)
    if not actor.is_active or not actor.is_staff or obtener_propietario(actor) != propietario:
        raise Http404
    cuenta = get_object_or_404(User.objects.select_for_update(), pk=pk, is_superuser=False)
    perfil = get_object_or_404(PerfilUsuario.objects.select_for_update(), usuario=cuenta, administrador_propietario=propietario)
    if cuenta.pk == actor.pk:
        raise Http404
    accion = request.POST.get("accion")
    if accion == "ascender" and cuenta.is_active and not cuenta.is_staff and perfil.rol == "delegado":
        cuenta.is_staff = True
        perfil.rol = "administrador"
        evento = "Ascender administrador"
    elif accion == "revocar" and cuenta.is_staff and _puede_revocar_admin(actor, propietario, cuenta):
        cuenta.is_staff = False
        perfil.rol = "delegado"
        evento = "Revocar administrador"
    else:
        raise Http404
    cuenta.save(update_fields=["is_staff"])
    perfil.save(update_fields=["rol"])
    HistorialActividad.objects.create(
        administrador_propietario=propietario, usuario=actor,
        nombre_usuario=actor.get_username(), rol="Superadministrador" if actor.is_superuser else "Administrador",
        modulo="Permisos administrativos", accion=evento, detalle=f"usuario_id={cuenta.pk}"
    )
    messages.success(request, f"Permisos actualizados para {cuenta.username}.")
    return redirect("admin_panel")


@admin_required
@require_POST
@transaction.atomic
def controlar_cuenta(request, pk):
    from datetime import timedelta
    from django.db.models.deletion import ProtectedError
    propietario = get_object_or_404(User.objects.select_for_update(), pk=request.user.pk, is_superuser=True, is_staff=True, is_active=True)
    cuenta = get_object_or_404(User.objects.select_for_update(), pk=pk, is_superuser=False)
    perfil = get_object_or_404(PerfilUsuario.objects.select_for_update(), usuario=cuenta, administrador_propietario=propietario)
    accion = request.POST.get("accion")
    detalle = f"usuario_id={cuenta.pk}; usuario={cuenta.username}"
    if accion == "suspender":
        motivo = request.POST.get("motivo", "").strip()
        try:
            dias = int(request.POST.get("dias", ""))
        except (ValueError, TypeError):
            dias = 0
        if not motivo or len(motivo) > 500 or not 1 <= dias <= 3650 or not cuenta.is_active or perfil.suspendido:
            messages.error(request, "Indica un motivo válido y una duración de 1 a 3650 días para una cuenta activa no suspendida.")
            return redirect("admin_panel")
        perfil.suspendido_hasta = timezone.now() + timedelta(days=dias)
        perfil.motivo_suspension = motivo
        perfil.save(update_fields=["suspendido_hasta", "motivo_suspension"])
        detalle += f"; hasta={perfil.suspendido_hasta.isoformat()}; motivo={motivo}"
        evento = "Suspender cuenta"
    elif accion == "levantar":
        if not perfil.suspendido:
            raise Http404
        perfil.suspendido_hasta = None
        perfil.motivo_suspension = ""
        perfil.save(update_fields=["suspendido_hasta", "motivo_suspension"])
        evento = "Levantar suspensión"
    elif accion == "eliminar":
        if request.POST.get("confirmar") != "si" or not propietario.check_password(request.POST.get("password", "")):
            messages.error(request, "Confirma la eliminación e ingresa tu contraseña.")
            return redirect("admin_panel")
        if Equipo.objects.filter(usuario_delegado=cuenta).exclude(administrador_propietario=propietario).exists():
            raise Http404
        try:
            with transaction.atomic():
                Equipo.objects.filter(usuario_delegado=cuenta).update(delegado="Sin delegado asignado")
                cuenta.delete()
        except ProtectedError:
            messages.error(request, "La cuenta tiene relaciones protegidas y no se puede eliminar.")
            return redirect("admin_panel")
        evento = "Eliminar cuenta"
    else:
        raise Http404
    _registrar_historial(request, "Control de cuentas", evento, detalle)
    messages.success(request, "Acción aplicada correctamente.")
    return redirect("admin_panel")
