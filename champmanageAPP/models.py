
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.utils import timezone
from django.contrib.auth.models import User


class Campeonato(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )


    id_campeonato = models.AutoField(primary_key=True)

    nombre = models.CharField(max_length=100)
    fecha_inicio = models.DateField()
    fecha_termino = models.DateField()

    estado = models.CharField(
        max_length=20,
        default="planificación"
    )

    TIPOS_CAMPEONATO = [
        ("copa", "Copa"),
        ("grupos", "Copa con fase de grupos"),
        ("liga", "Liga"),
    ]

    tipo = models.CharField(
        max_length=10,
        choices=TIPOS_CAMPEONATO,
        default="liga"
    )

    MODALIDADES = [(0, "Sin reglamento configurado"), (5, "Fútbol 5"), (7, "Fútbol 7"), (11, "Fútbol 11")]
    modalidad = models.PositiveSmallIntegerField(choices=MODALIDADES, default=0, blank=True)
    minimo_jugadores = models.PositiveSmallIntegerField(default=0, blank=True)
    diferencia_reglamentaria = models.PositiveSmallIntegerField(default=3, blank=True, validators=[MinValueValidator(1), MaxValueValidator(10)])

    limite_sustituciones = models.PositiveSmallIntegerField(null=True, blank=True, default=None, validators=[MaxValueValidator(999)])
    permitir_reingreso = models.BooleanField(null=True, blank=True, default=None)

    @property
    def reingreso_habilitado(self):
        return self.modalidad != 11 if self.permitir_reingreso is None else self.permitir_reingreso

    minutos_tiempo = models.PositiveSmallIntegerField(default=45, validators=[MinValueValidator(1), MaxValueValidator(90)])
    minutos_alargue = models.PositiveSmallIntegerField(default=15, validators=[MinValueValidator(1), MaxValueValidator(45)])

    cantidad_equipos = models.PositiveIntegerField(default=8)

    equipos_por_grupo = models.PositiveSmallIntegerField(default=4, blank=True)
    clasificados_por_grupo = models.PositiveSmallIntegerField(default=2, blank=True)

    fixture_generado = models.BooleanField(default=False)

    campeon = models.ForeignKey(
        "Equipo",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campeonatos_ganados"
    )

    class Meta:
        db_table = "campeonato"

    def __str__(self):
        return self.nombre


class Equipo(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )


    id_equipo = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=100)
    delegado = models.CharField(max_length=100)
    color_camiseta = models.CharField(max_length=7, blank=True, default="", validators=[RegexValidator(r"^#[0-9a-fA-F]{6}\Z", "Color hexadecimal inválido.")])

    usuario_delegado = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="equipos_delegados"
    )

    id_campeonato = models.ForeignKey(
        Campeonato,
        on_delete=models.SET_NULL,
        db_column="id_campeonato",
        null=True,
        blank=True
    )

    class Meta:
        db_table = "equipo"

    def __str__(self):
        return self.nombre


class InscripcionEquipo(models.Model):

    equipo = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        related_name="inscripciones"
    )

    campeonato = models.ForeignKey(
        Campeonato,
        on_delete=models.CASCADE,
        related_name="inscripciones"
    )

    fecha_inscripcion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "inscripcion_equipo"
        constraints = [
            models.UniqueConstraint(
                fields=["equipo", "campeonato"],
                name="uq_inscripcion_equipo_campeonato"
            )
        ]

    def __str__(self):
        return f"{self.equipo} - {self.campeonato}"


class GrupoCampeonato(models.Model):
    desempates = models.JSONField(default=dict, blank=True)
    campeonato = models.ForeignKey(Campeonato, on_delete=models.CASCADE, related_name="grupos")
    nombre = models.CharField(max_length=4)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campeonato", "nombre"], name="uq_grupo_campeonato_nombre")]
        ordering = ["nombre"]


class IntegranteGrupo(models.Model):
    grupo = models.ForeignKey(GrupoCampeonato, on_delete=models.CASCADE, related_name="integrantes")
    equipo = models.ForeignKey(Equipo, on_delete=models.PROTECT)
    campeonato = models.ForeignKey(Campeonato, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campeonato", "equipo"], name="uq_grupo_campeonato_equipo")]


class SolicitudCampeonato(models.Model):

    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("aprobada", "Aprobada"),
        ("rechazada", "Rechazada"),
    ]

    equipo = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        related_name="solicitudes_campeonato"
    )

    campeonato = models.ForeignKey(
        Campeonato,
        on_delete=models.CASCADE,
        related_name="solicitudes"
    )

    usuario = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="solicitudes_campeonato"
    )

    estado = models.CharField(
        max_length=20,
        choices=ESTADOS,
        default="pendiente"
    )

    fecha_solicitud = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "solicitud_campeonato"
        constraints = [
            models.UniqueConstraint(
                fields=["equipo", "campeonato"],
                name="uq_solicitud_equipo_campeonato"
            )
        ]

    def __str__(self):
        return f"{self.equipo} - {self.campeonato} ({self.estado})"


class Jugador(models.Model):

    id_jugador = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=80)
    apellido = models.CharField(max_length=80)
    numero_camiseta = models.IntegerField(null=True, blank=True)
    rut = models.CharField(max_length=10, null=True, blank=True)

    id_equipo = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        db_column="id_equipo"
    )

    class Meta:
        db_table = "jugador"
        constraints = [models.UniqueConstraint(fields=["id_equipo", "rut"], name="uq_jugador_equipo_rut")]

    def __str__(self):
        return f"{self.nombre} {self.apellido}"


class Arbitro(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )


    id_arbitro = models.AutoField(primary_key=True)

    nombre = models.CharField(max_length=80)
    apellido = models.CharField(max_length=80)

    telefono = models.CharField(
        max_length=20,
        blank=True,
        default=""
    )

    correo = models.EmailField(
        blank=True,
        default=""
    )

    class Meta:
        db_table = "arbitro"

    def __str__(self):
        return f"{self.nombre} {self.apellido}"


class Cancha(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )


    id_cancha = models.AutoField(primary_key=True)

    nombre = models.CharField(max_length=100)

    ubicacion = models.CharField(
        max_length=200,
        blank=True,
        default=""
    )

    class Meta:
        db_table = "cancha"

    def __str__(self):
        return self.nombre


class Partido(models.Model):

    ESTADOS = [
        ("programado", "Programado"),
        ("en_juego", "En juego"),
        ("descanso", "Descanso"),
        ("finalizado", "Finalizado"),
    ]

    PERIODOS = [
        ("primer_tiempo", "Primer tiempo"),
        ("segundo_tiempo", "Segundo tiempo"),
        ("alargue_primer_tiempo", "Primer tiempo del alargue"),
        ("alargue_segundo_tiempo", "Segundo tiempo del alargue"),
        ("penales", "Tanda de penales"),
    ]

    RONDAS = [
        ("dieciseisavos", "Dieciseisavos de final"),
        ("octavos", "Octavos de final"),
        ("cuartos", "Cuartos de final"),
        ("semifinal", "Semifinal"),
        ("final", "Final"),
        ("liga", "Liga"),
        ("grupos", "Fase de grupos"),
    ]

    POSICIONES_SIGUIENTE = [
        ("local", "Equipo local"),
        ("visitante", "Equipo visitante"),
    ]

    reloj_inicio = models.DateTimeField(null=True, blank=True)
    reloj_segundos = models.PositiveIntegerField(default=0)
    reloj_base = models.PositiveIntegerField(default=0)
    reloj_limite = models.PositiveIntegerField(default=0)
    reloj_tiempo = models.PositiveSmallIntegerField(default=45)
    reloj_alargue = models.PositiveSmallIntegerField(default=15)

    def reloj_datos(self):
        return {"inicio": self.reloj_inicio.isoformat() if self.reloj_inicio else None,
                "segundos": self.reloj_segundos, "base": self.reloj_base,
                "limite": self.reloj_limite, "estado": self.estado, "periodo": self.periodo}

    def reloj_minuto(self):
        segundos = self.reloj_segundos
        if self.reloj_inicio:
            segundos += max(0, int((timezone.now() - self.reloj_inicio).total_seconds()))
        return min(32767, (self.reloj_base + segundos + 59) // 60)

    id_partido = models.AutoField(primary_key=True)

    fecha = models.DateField()

    hora = models.TimeField(
        null=True,
        blank=True
    )

    ronda = models.CharField(
        max_length=20,
        choices=RONDAS,
        null=True,
        blank=True
    )

    numero_partido = models.PositiveIntegerField(
        null=True,
        blank=True
    )

    jornada = models.PositiveIntegerField(
        null=True,
        blank=True
    )

    grupo = models.ForeignKey(GrupoCampeonato, on_delete=models.CASCADE, null=True, blank=True, related_name="partidos")

    es_vuelta = models.BooleanField(default=False)

    alineacion = models.JSONField(default=dict, blank=True)
    derrota_reglamentaria = models.JSONField(default=dict, blank=True)

    resultado_local = models.IntegerField(default=0)

    resultado_visitante = models.IntegerField(default=0)

    penales_local = models.PositiveSmallIntegerField(
        null=True,
        blank=True
    )

    equipo_inicia_penales = models.ForeignKey(
    Equipo,
    on_delete=models.SET_NULL,
    null=True,
    blank=True,
    related_name="partidos_inicia_penales"
    )

    penales_visitante = models.PositiveSmallIntegerField(
        null=True,
        blank=True
    )

    equipo_clasificado = models.ForeignKey(
        Equipo,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="partidos_clasificados"
    )

    estado = models.CharField(
        max_length=20,
        choices=ESTADOS,
        default="programado"
    )

    periodo = models.CharField(
        max_length=30,
        choices=PERIODOS,
        default="primer_tiempo"
    )

    id_campeonato = models.ForeignKey(
        Campeonato,
        on_delete=models.CASCADE,
        db_column="id_campeonato"
    )

    equipo_local = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        related_name="partidos_locales",
        db_column="equipo_local"
    )

    equipo_visitante = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        related_name="partidos_visitantes",
        db_column="equipo_visitante"
    )

    arbitro = models.ForeignKey(
        Arbitro,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="partidos"
    )

    cancha = models.ForeignKey(
        Cancha,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="partidos"
    )

    siguiente_partido = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="partidos_anteriores"
    )

    siguiente_posicion = models.CharField(
        max_length=10,
        choices=POSICIONES_SIGUIENTE,
        null=True,
        blank=True
    )

    class Meta:
        db_table = "partido"

    def __str__(self):
        return (
            f"{self.equipo_local} vs. {self.equipo_visitante} "
            f"({self.fecha})"
        )

    jugador_destacado = models.ForeignKey(
        Jugador,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="partidos_mvp"
    )


class EventoPartido(models.Model):

    TIPOS_EVENTO = [
        ("iniciar", "Inicio del partido"),
        ("sustitucion", "Sustitución"),
        ("lesion", "Salida por lesión"),
        ("derrota_reglamentaria", "Derrota reglamentaria"),
        ("gol_local", "Gol del equipo local"),
        ("gol_visitante", "Gol del equipo visitante"),
        ("tarjeta_amarilla", "Tarjeta amarilla"),
        ("tarjeta_roja", "Tarjeta roja"),

        ("fin_primer_tiempo", "Final del primer tiempo"),
        ("iniciar_segundo_tiempo", "Inicio del segundo tiempo"),
        ("fin_segundo_tiempo", "Final del segundo tiempo"),

        ("iniciar_alargue_primer_tiempo", "Inicio del primer tiempo del alargue"),

        ("fin_alargue_primer_tiempo", "Final del primer tiempo del alargue"),
        ("iniciar_alargue_segundo_tiempo", "Inicio del segundo tiempo del alargue"),

        ("fin_alargue_segundo_tiempo", "Final del segundo tiempo del alargue"),
        ("iniciar_penales", "Inicio de tanda de penales"),
        ("penal_convertido", "Penal convertido"),
        ("penal_fallado", "Penal fallado"),

        ("partido_finalizado", "Partido finalizado"),
    ]

    id_evento = models.AutoField(primary_key=True)

    partido = models.ForeignKey(
        Partido,
        on_delete=models.CASCADE,
        related_name="eventos"
    )

    jugador = models.ForeignKey(
        Jugador,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="eventos_partido"
    )

    tipo = models.CharField(
        max_length=40,
        choices=TIPOS_EVENTO
    )

    minuto = models.PositiveSmallIntegerField(
        null=True,
        blank=True
    )

    descripcion = models.CharField(
        max_length=255,
        blank=True,
        default=""
    )

    fecha_hora = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "evento_partido"
        ordering = ["fecha_hora"]

    def __str__(self):
        if self.jugador:
            return (
                f"{self.get_tipo_display()} - "
                f"{self.jugador} - {self.partido}"
            )

        return f"{self.get_tipo_display()} - {self.partido}"


class Estadistica(models.Model):

    id_estadistica = models.AutoField(primary_key=True)

    id_partido = models.ForeignKey(
        Partido,
        on_delete=models.CASCADE,
        db_column="id_partido"
    )

    id_jugador = models.ForeignKey(
        Jugador,
        on_delete=models.CASCADE,
        db_column="id_jugador"
    )

    goles = models.PositiveIntegerField(default=0)
    asistencias = models.PositiveIntegerField(default=0)
    tarjetas_amarillas = models.PositiveIntegerField(default=0)
    tarjetas_rojas = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "estadistica"
        constraints = [
            models.UniqueConstraint(
                fields=["id_partido", "id_jugador"],
                name="uq_estadistica_partido_jugador"
            )
        ]

    def __str__(self):
        return f"{self.id_jugador} - {self.goles} goles"


class PerfilUsuario(models.Model):
    suspendido_hasta = models.DateTimeField(null=True, blank=True)
    motivo_suspension = models.CharField(max_length=500, blank=True, default="")

    @property
    def suspendido(self):
        return bool(self.suspendido_hasta and self.suspendido_hasta > timezone.now())


    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="usuarios_administrados"
    )


    ROLES = [
        ("delegado", "Delegado"),
        ("administrador", "Administrador"),
    ]

    usuario = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="perfil"
    )

    rol = models.CharField(
        max_length=20,
        choices=ROLES,
        default="delegado"
    )

    rut = models.CharField(max_length=10, unique=True, null=True, blank=True)
    telefono = models.CharField(max_length=12, blank=True, default="")

    class Meta:
        db_table = "perfil_usuario"

    def __str__(self):
        return f"{self.usuario.username} - {self.rol}"

class LanzamientoPenal(models.Model):

    partido = models.ForeignKey(
        Partido,
        on_delete=models.CASCADE,
        related_name="lanzamientos_penales"
    )

    orden = models.PositiveSmallIntegerField()

    equipo = models.ForeignKey(
        Equipo,
        on_delete=models.CASCADE,
        related_name="lanzamientos_penales"
    )

    jugador = models.ForeignKey(
        Jugador,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="penales_ejecutados"
    )

    convertido = models.BooleanField(default=False)

    fecha_hora = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "lanzamiento_penal"
        ordering = ["orden"]
        constraints = [
            models.UniqueConstraint(
                fields=["partido", "orden"],
                name="uq_lanzamiento_penal_orden"
            )
        ]

    def __str__(self):
        resultado = "Convertido" if self.convertido else "Fallado"
        return f"{self.jugador} - {resultado}"

class HistorialActividad(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )

    usuario = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    nombre_usuario = models.CharField(max_length=150)
    rol = models.CharField(max_length=30)
    modulo = models.CharField(max_length=60, db_index=True)
    accion = models.CharField(max_length=80, db_index=True)
    detalle = models.TextField()
    fecha = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "historial_actividad"
        ordering = ["-fecha", "-pk"]

    def __str__(self):
        return f"{self.nombre_usuario}: {self.accion}"


class EscudoEquipo(models.Model):
    equipo = models.OneToOneField(Equipo, on_delete=models.CASCADE, related_name="escudo_personalizado")
    imagen = models.BinaryField(editable=False)

    class Meta:
        db_table = "escudo_equipo"


class Reclamacion(models.Model):

    administrador_propietario = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+"
    )

    usuario = models.ForeignKey(User, null=True, on_delete=models.SET_NULL, related_name="reclamaciones")
    titulo = models.CharField(max_length=150)
    descripcion = models.TextField(max_length=5000)
    estado = models.CharField(max_length=10, choices=[("pendiente", "Pendiente"), ("aceptada", "Aceptada"), ("rechazada", "Rechazada")], default="pendiente")
    respuesta = models.TextField(max_length=5000, blank=True)
    fecha = models.DateTimeField(auto_now_add=True)
    resuelta = models.DateTimeField(null=True, blank=True)
    resuelta_por = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="reclamaciones_resueltas")


class EvidenciaReclamacion(models.Model):
    reclamacion = models.ForeignKey(Reclamacion, on_delete=models.CASCADE, related_name="evidencias")
    nombre = models.CharField(max_length=150)
    contenido = models.BinaryField()
    tipo = models.CharField(max_length=30)
