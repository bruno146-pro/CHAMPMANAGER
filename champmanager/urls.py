
from django.urls import path
from champmanageAPP import views

urlpatterns = [
    path("configuracion/", views.configuracion, name="configuracion"),
    path("equipos/<int:pk>/escudo/", views.ver_escudo, name="ver_escudo"),
    path("equipos/<int:pk>/escudo/editar/", views.editar_escudo, name="editar_escudo"),
    path("historial/", views.historial_actividad, name="historial_actividad"),
    # AUTENTICACIÓN
    path("iniciar-sesion/", views.iniciar_sesion, name="login"),
    path("registrarse/", views.registrarse, name="registrarse"),
    path("cerrar-sesion/", views.cerrar_sesion, name="logout"),

    # Django Admin deshabilitado: los propietarios usan el panel aislado.

    # PORTADA PÚBLICA
    path("", views.inicio_publico, name="inicio_publico"),
    path("partidos-publicos/datos/", views.partidos_publicos, name="partidos_publicos"),

    path("rankings-privados/datos/", views.rankings_privados, name="rankings_privados"),
    path("rankings-publicos/datos/", views.rankings_publicos, name="rankings_publicos"),

    # INICIO DE DELEGADOS
    path("delegados/", views.index, name="index"),

    # INICIO DEL ADMINISTRADOR
    path("inicio-admin/", views.indexadmin, name="indexadmin"),

    path("panel/usuarios/<int:pk>/control/", views.controlar_cuenta, name="controlar_cuenta"),
    # PANEL PERSONALIZADO
    path("panel/", views.panel_admin, name="admin_panel"),
    path("panel/usuarios/<int:pk>/permisos/", views.gestionar_permiso_administrador, name="gestionar_permiso_administrador"),
    path("panel/asociar-delegado/", views.asociar_delegado, name="asociar_delegado"),

    path("campeonatos/partidos/<int:pk>/configurar/", views.configurar_partido, name="configurar_partido"),
    # CAMPEONATOS
    path("campeonatos/", views.lista_campeonatos, name="campeonatos"),
    path("campeonatos/crear/", views.crear_campeonato, name="crear_campeonato"),
    path("campeonatos/editar/<int:pk>/", views.editar_campeonato, name="editar_campeonato"),
    path("campeonatos/eliminar/<int:pk>/", views.eliminar_campeonato, name="eliminar_campeonato"),
    path(
        "campeonatos/<int:pk>/generar-fixture-liga/",
        views.generar_fixture_liga,
        name="generar_fixture_liga"
    ),

    path("campeonatos/<int:pk>/generar-llaves/", views.generar_llaves_copa, name="generar_llaves_copa"),

    path("campeonatos/<int:pk>/sortear-grupos/", views.sortear_grupos, name="sortear_grupos"),

    path("campeonatos/<int:pk>/generar-fixture-grupos/", views.generar_fixture_grupos, name="generar_fixture_grupos"),

    path("campeonatos/<int:pk>/generar-eliminatorias/", views.generar_eliminatorias_grupos, name="generar_eliminatorias_grupos"),

    path("campeonatos/grupos/<int:pk>/desempate/", views.resolver_desempate_grupo, name="resolver_desempate_grupo"),

    # SOLICITUDES DE INSCRIPCIÓN
    path(
        "campeonatos/<int:pk>/solicitar/",
        views.solicitar_campeonato,
        name="solicitar_campeonato"
    ),
    path(
        "solicitudes-campeonato/",
        views.lista_solicitudes,
        name="solicitudes_campeonato"
    ),
    path(
        "solicitudes-campeonato/<int:pk>/gestionar/",
        views.gestionar_solicitud,
        name="gestionar_solicitud"
    ),

    # EQUIPOS
    path("equipos/", views.lista_equipos, name="equipos"),
    path("equipos/crear/", views.crear_equipo, name="crear_equipo"),
    path("equipos/editar/<int:pk>/", views.editar_equipo, name="editar_equipo"),
    path("equipos/eliminar/<int:pk>/", views.eliminar_equipo, name="eliminar_equipo"),

    # JUGADORES
    path("jugadores/", views.lista_jugadores, name="jugadores"),
    path("jugadores/crear/", views.crear_jugador, name="crear_jugador"),
    path("jugadores/editar/<int:pk>/", views.editar_jugador, name="editar_jugador"),
    path("jugadores/eliminar/<int:pk>/", views.eliminar_jugador, name="eliminar_jugador"),

    # PARTIDOS
    path("partidos/relojes/", views.relojes_partidos, name="relojes_partidos"),
    path("partidos/<int:pk>/configurar/", views.configurar_partido, name="configurar_partido_legacy"),
    path("partidos/<int:pk>/acta/", views.descargar_acta_partido, name="descargar_acta_partido"),
    path("partidos/", views.lista_partidos, name="partidos"),
    path("partidos/crear/", views.crear_partido, name="crear_partido"),
    path("partidos/editar/<int:pk>/", views.editar_partido, name="editar_partido"),
    path("partidos/eliminar/<int:pk>/", views.eliminar_partido, name="eliminar_partido"),
    path(
        "partidos/<int:pk>/gestionar-evento/",
        views.gestionar_evento_partido,
        name="gestionar_evento_partido"
    ),

    # ESTADÍSTICAS
    path("estadisticas/", views.lista_estadisticas, name="estadisticas"),
    path("estadisticas/crear/", views.crear_estadistica, name="crear_estadistica"),
    path("estadisticas/editar/<int:pk>/", views.editar_estadistica, name="editar_estadistica"),
    path("estadisticas/eliminar/<int:pk>/", views.eliminar_estadistica, name="eliminar_estadistica"),
    path(
        "estadisticas/partido/<int:pk>/mvp/",
        views.asignar_jugador_destacado,
        name="asignar_jugador_destacado"
    ),

    # SANCIONES
    path("sanciones/", views.sanciones, name="sanciones"),
    path("sanciones/registrar/", views.registrar_sancion, name="registrar_sancion"),
    path("sanciones/editar/<int:pk>/", views.editar_sancion, name="editar_sancion"),
    path("sanciones/eliminar/<int:pk>/", views.eliminar_sancion, name="eliminar_sancion"),

    # RECURSOS DEPORTIVOS
    path(
        "recursos-deportivos/",
        views.recursos_deportivos,
        name="recursos_deportivos"
    ),
    path("reclamaciones/", views.reclamaciones, name="reclamaciones"),
    path("reclamaciones/<int:pk>/eliminar/", views.eliminar_reclamacion, name="eliminar_reclamacion"),
    path("reclamaciones/<int:pk>/resolver/", views.resolver_reclamacion, name="resolver_reclamacion"),
    path("reclamaciones/evidencia/<int:pk>/", views.descargar_evidencia, name="descargar_evidencia"),
]
