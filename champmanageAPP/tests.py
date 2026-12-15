from datetime import date, time, timedelta
from io import BytesIO
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    PerfilUsuario, GrupoCampeonato, IntegranteGrupo,
    Campeonato,
    Equipo,
    Jugador,
    Partido,
    Arbitro,
    Cancha,
    InscripcionEquipo,
    EventoPartido,
    Estadistica, SolicitudCampeonato, LanzamientoPenal, EscudoEquipo, HistorialActividad,
)

User = get_user_model()


class PruebasChampmanager(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(
            username="admin_prueba",
            password="ClavePrueba123",
            is_staff=True,
            is_superuser=True,
        )

        cls.delegado = User.objects.create_user(
            username="delegado_prueba",
            password="ClavePrueba123",
        )

        cls.otro_delegado = User.objects.create_user(
            username="otro_delegado",
            password="ClavePrueba123",
        )

        for delegado in (cls.delegado, cls.otro_delegado):
            PerfilUsuario.objects.update_or_create(usuario=delegado, defaults={"administrador_propietario": cls.admin})

        cls.campeonato = Campeonato.objects.create(
            administrador_propietario=cls.admin,
            nombre="Liga de prueba",
            tipo="liga",
            cantidad_equipos=2,
            fecha_inicio=date.today(),
            fecha_termino=date.today() + timedelta(days=60),
            minutos_tiempo=25,
            minutos_alargue=10,
        )

        cls.local = Equipo.objects.create(administrador_propietario=cls.admin,
            nombre="Equipo local",
            delegado="Delegado local",
            usuario_delegado=cls.delegado,
        )

        cls.visitante = Equipo.objects.create(administrador_propietario=cls.admin,
            nombre="Equipo visitante",
            delegado="Delegado visitante",
            usuario_delegado=cls.otro_delegado,
        )

        for equipo in (cls.local, cls.visitante):
            InscripcionEquipo.objects.create(
                equipo=equipo,
                campeonato=cls.campeonato,
            )

        cls.jugador = Jugador.objects.create(
            nombre="Jugador",
            apellido="Prueba",
            numero_camiseta=10,
            id_equipo=cls.local,
        )

        cls.arbitro = Arbitro.objects.create(administrador_propietario=cls.admin,
            nombre="Arbitro",
            apellido="Prueba",
        )

        cls.cancha = Cancha.objects.create(administrador_propietario=cls.admin,
            nombre="Cancha de prueba",
        )

        cls.partido = Partido.objects.create(
            fecha=date.today(),
            hora=time(15, 0),
            id_campeonato=cls.campeonato,
            equipo_local=cls.local,
            equipo_visitante=cls.visitante,
            arbitro=cls.arbitro,
            cancha=cls.cancha,
            ronda="liga",
        )

    def accion_partido(self, accion, **datos):
        return self.client.post(
            reverse(
                "gestionar_evento_partido",
                args=[self.partido.pk],
            ),
            {"accion": accion, **datos},
        )

    def test_01_autenticacion(self):
        self.assertTrue(
            self.client.login(
                username="admin_prueba",
                password="ClavePrueba123",
            )
        )

    def test_02_acceso_publico(self):
        respuesta = self.client.get(
            reverse("inicio_publico")
        )
        self.assertEqual(respuesta.status_code, 200)

    def test_03_api_partidos_publicos(self):
        respuesta = self.client.get(
            reverse("partidos_publicos")
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn(
            "application/json",
            respuesta["Content-Type"],
        )

    def test_04_delegado_no_puede_iniciar_partido(self):
        self.client.force_login(self.delegado)
        self.accion_partido("iniciar")

        self.partido.refresh_from_db()
        self.assertEqual(
            self.partido.estado, "programado"
        )

    def test_05_administrador_inicia_partido(self):
        self.client.force_login(self.admin)
        self.accion_partido("iniciar")

        self.partido.refresh_from_db()
        self.assertEqual(
            self.partido.estado, "en_juego"
        )

        self.assertTrue(
            EventoPartido.objects.filter(
                partido=self.partido,
                tipo="iniciar",
            ).exists()
        )

    def test_06_bloqueo_partido_sin_programacion(self):
        self.client.force_login(self.admin)

        self.partido.hora = None
        self.partido.save(update_fields=["hora"])

        self.accion_partido("iniciar")
        self.partido.refresh_from_db()

        self.assertEqual(
            self.partido.estado, "programado"
        )

    def test_07_duracion_configurable(self):
        self.client.force_login(self.admin)
        self.accion_partido("iniciar")

        self.partido.refresh_from_db()

        self.assertEqual(self.partido.reloj_tiempo, 25)
        self.assertEqual(self.partido.reloj_alargue, 10)
        self.assertEqual(self.partido.reloj_limite, 1500)

    def test_08_cronometro_iniciado(self):
        self.client.force_login(self.admin)
        self.accion_partido("iniciar")

        self.partido.refresh_from_db()
        self.assertIsNotNone(self.partido.reloj_inicio)

    def test_09_calculo_minuto(self):
        self.partido.reloj_inicio = (
            timezone.now() - timedelta(seconds=125)
        )

        self.partido.reloj_base = 0
        self.partido.reloj_segundos = 0

        self.assertEqual(self.partido.reloj_minuto(), 3)

    def test_10_descanso_detiene_cronometro(self):
        self.client.force_login(self.admin)

        self.accion_partido("iniciar")
        self.accion_partido("fin_primer_tiempo")

        self.partido.refresh_from_db()

        self.assertEqual(self.partido.estado, "descanso")
        self.assertIsNone(self.partido.reloj_inicio)

    def test_11_segundo_tiempo(self):
        self.client.force_login(self.admin)

        self.accion_partido("iniciar")
        self.accion_partido("fin_primer_tiempo")
        self.accion_partido("iniciar_segundo_tiempo")

        self.partido.refresh_from_db()

        self.assertEqual(self.partido.estado, "en_juego")
        self.assertEqual(
            self.partido.periodo, "segundo_tiempo"
        )
        self.assertEqual(self.partido.reloj_base, 1500)
        self.assertIsNotNone(self.partido.reloj_inicio)

    def test_12_historial_restringido(self):
        self.client.force_login(self.delegado)

        respuesta = self.client.get(reverse("historial_actividad"))

        self.assertEqual(respuesta.status_code, 302)

    def crear_torneo(self, tipo, equipos=()):
        torneo = Campeonato.objects.create(administrador_propietario=self.admin, nombre="Torneo adicional", tipo=tipo,
            cantidad_equipos=len(equipos) or 2, fecha_inicio=date.today(),
            fecha_termino=date.today()+timedelta(days=90))
        for equipo in equipos:
            InscripcionEquipo.objects.create(campeonato=torneo, equipo=equipo)
        return torneo

    def crear_por_formulario(self, tipo):
        self.client.force_login(self.admin)
        self.client.post(reverse("crear_campeonato"), dict(nombre="Nuevo torneo", tipo=tipo,
            cantidad_equipos=4, fecha_inicio=date.today().isoformat(),
            fecha_termino=(date.today()+timedelta(days=90)).isoformat(),
            estado="planificación", minutos_tiempo=25, minutos_alargue=10))
        self.assertTrue(Campeonato.objects.filter(nombre="Nuevo torneo", tipo=tipo).exists())

    def test_13_crear_liga(self):
        self.crear_por_formulario("liga")

    def test_14_crear_copa(self):
        self.crear_por_formulario("copa")

    def solicitar(self):
        torneo = self.crear_torneo("liga")
        self.client.force_login(self.delegado)
        self.client.post(reverse("solicitar_campeonato", args=[torneo.pk]), {"equipo":self.local.pk})
        return SolicitudCampeonato.objects.get(campeonato=torneo, equipo=self.local)

    def test_15_solicitud(self):
        self.assertEqual(self.solicitar().estado, "pendiente")

    def test_16_aprobacion(self):
        solicitud = self.solicitar()
        self.client.force_login(self.admin)
        self.client.post(reverse("gestionar_solicitud", args=[solicitud.pk]), {"accion":"aprobar"})
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado,"aprobada")
        self.assertTrue(InscripcionEquipo.objects.filter(campeonato=solicitud.campeonato,equipo=self.local).exists())

    def test_17_fixture_liga(self):
        torneo = self.crear_torneo("liga", [self.local,self.visitante])
        self.client.force_login(self.admin)
        url = reverse("generar_fixture_liga", args=[torneo.pk])
        self.client.post(url)
        self.client.post(url)
        torneo.refresh_from_db()
        self.assertTrue(torneo.fixture_generado)
        self.assertEqual(set(Partido.objects.filter(id_campeonato=torneo).values_list("equipo_local_id","equipo_visitante_id")), {(self.local.pk,self.visitante.pk),(self.visitante.pk,self.local.pk)})
        self.assertEqual(Partido.objects.filter(id_campeonato=torneo).count(),2)

    def generar_copa(self, modo, equipos):
        torneo = self.crear_torneo("copa", equipos)
        self.client.force_login(self.admin)
        self.client.post(reverse("generar_llaves_copa",args=[torneo.pk]), {"modo":modo,"equipo":[e.pk for e in equipos]})
        torneo.refresh_from_db()
        self.assertTrue(torneo.fixture_generado)
        return torneo

    def test_18_copa_manual(self):
        torneo = self.generar_copa("manual",[self.visitante,self.local])
        partido = Partido.objects.get(id_campeonato=torneo)
        self.assertEqual(partido.equipo_local_id,self.visitante.pk)
        self.assertEqual(partido.equipo_visitante_id,self.local.pk)

    def test_19_copa_sorteo(self):
        torneo = self.generar_copa("sorteo",[self.local,self.visitante])
        partido = Partido.objects.get(id_campeonato=torneo)
        self.assertEqual({partido.equipo_local_id,partido.equipo_visitante_id},{self.local.pk,self.visitante.pk})

    def iniciar(self):
        self.client.force_login(self.admin)
        self.accion_partido("iniciar")

    def test_20_gol(self):
        self.iniciar()
        self.accion_partido("gol_local",id_jugador=self.jugador.pk,minuto=5)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local,1)
        self.assertEqual(Estadistica.objects.get(id_partido=self.partido,id_jugador=self.jugador).goles,1)

    def test_21_asistencia(self):
        asistente = Jugador.objects.create(nombre="Asistente",apellido="Prueba",id_equipo=self.local)
        self.iniciar()
        self.accion_partido("gol_local",id_jugador=self.jugador.pk,id_asistente=asistente.pk,minuto=5)
        self.assertEqual(Estadistica.objects.get(id_partido=self.partido,id_jugador=asistente).asistencias,1)

    def comprobar_tarjeta(self, tipo, campo):
        self.iniciar()
        self.accion_partido(tipo,id_jugador=self.jugador.pk,minuto=5)
        self.assertEqual(getattr(Estadistica.objects.get(id_partido=self.partido,id_jugador=self.jugador),campo),1)
        self.assertTrue(EventoPartido.objects.filter(partido=self.partido,tipo=tipo).exists())

    def test_22_amarilla(self):
        self.comprobar_tarjeta("tarjeta_amarilla","tarjetas_amarillas")

    def test_23_roja(self):
        self.comprobar_tarjeta("tarjeta_roja","tarjetas_rojas")

    def preparar_penales(self):
        self.campeonato.tipo="copa"
        self.campeonato.save(update_fields=["tipo"])
        self.partido.ronda="final"
        self.partido.estado="descanso"
        self.partido.periodo="alargue_segundo_tiempo"
        self.partido.save()
        self.client.force_login(self.admin)
        self.accion_partido("iniciar_penales",equipo_inicia_penales=self.local.pk)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.periodo,"penales")

    def test_24_inicio_penales(self):
        self.preparar_penales()
        self.assertEqual((self.partido.penales_local,self.partido.penales_visitante),(0,0))

    def test_25_alternancia(self):
        self.preparar_penales()
        self.accion_partido("registrar_penal",id_jugador=self.jugador.pk,convertido=1)
        self.accion_partido("registrar_penal",id_jugador=self.jugador.pk,convertido=1)
        self.assertEqual(LanzamientoPenal.objects.filter(partido=self.partido).count(),1)

    def test_26_ganador_penales(self):
        self.preparar_penales()
        for i in range(3):
            local = Jugador.objects.create(nombre=f"Local {i}",apellido="Prueba",id_equipo=self.local)
            visita = Jugador.objects.create(nombre=f"Visita {i}",apellido="Prueba",id_equipo=self.visitante)
            self.accion_partido("registrar_penal",id_jugador=local.pk,convertido=1)
            self.accion_partido("registrar_penal",id_jugador=visita.pk,convertido=0)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado,"descanso")
        self.accion_partido("partido_finalizado")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado,"descanso")
        self.client.post(reverse("asignar_jugador_destacado",args=[self.partido.pk]),{"jugador_destacado":self.jugador.pk})
        self.accion_partido("partido_finalizado")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado,"finalizado")
        self.assertEqual(self.partido.equipo_clasificado_id,self.local.pk)
        self.assertEqual((self.partido.resultado_local,self.partido.resultado_visitante),(0,0))

    def finalizar_con_ganador(self, partido):
        self.partido=partido
        partido.estado="descanso"
        partido.periodo="segundo_tiempo"
        partido.resultado_local=1
        partido.jugador_destacado=Jugador.objects.filter(id_equipo=partido.equipo_local).first() or Jugador.objects.create(nombre="MVP",apellido="Prueba",id_equipo=partido.equipo_local)
        partido.save()
        self.client.force_login(self.admin)
        self.accion_partido("partido_finalizado")
        partido.refresh_from_db()
        self.assertEqual(partido.estado,"finalizado")

    def test_27_clasificacion_automatica(self):
        extras=[Equipo.objects.create(administrador_propietario=self.admin, nombre=f"Extra {i}",delegado="Prueba") for i in range(2)]
        torneo=self.generar_copa("manual",[self.local,self.visitante,*extras])
        partidos=list(Partido.objects.filter(id_campeonato=torneo).order_by("numero_partido"))
        for partido in partidos:
            self.finalizar_con_ganador(partido)
        final=Partido.objects.get(id_campeonato=torneo,ronda="final")
        self.assertEqual((final.equipo_local_id,final.equipo_visitante_id),(self.local.pk,extras[0].pk))

    def test_28_campeon(self):
        torneo=self.generar_copa("manual",[self.local,self.visitante])
        self.finalizar_con_ganador(Partido.objects.get(id_campeonato=torneo))
        torneo.refresh_from_db()
        self.assertEqual(torneo.campeon_id,self.local.pk)
        self.assertEqual(torneo.estado,"finalizado")

    def test_29_mvp(self):
        self.partido.estado="finalizado"
        self.partido.save()
        self.client.force_login(self.admin)
        self.client.post(reverse("asignar_jugador_destacado",args=[self.partido.pk]),{"jugador_destacado":self.jugador.pk})
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.jugador_destacado_id,self.jugador.pk)

    def test_30_rankings(self):
        self.partido.estado="finalizado"
        self.partido.save()
        Estadistica.objects.create(id_partido=self.partido,id_jugador=self.jugador,goles=2,asistencias=1)
        r=self.client.get(reverse("rankings_publicos"),{"campeonato":self.campeonato.pk})
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.json()["goleadores"][0]["total"],2)
        self.assertEqual(r.json()["asistidores"][0]["total"],1)

    def test_31_acta_pdf(self):
        self.partido.jugador_destacado=self.jugador
        self.partido.estado="finalizado"
        self.partido.save()
        self.client.force_login(self.admin)
        r=self.client.get(reverse("descargar_acta_partido",args=[self.partido.pk]))
        self.assertEqual(r.status_code,200)
        self.assertTrue(b"".join(r.streaming_content).startswith(b"%PDF-"))

    def test_32_permisos_acta(self):
        self.partido.jugador_destacado=self.jugador
        self.partido.estado="finalizado"
        self.partido.save()
        ajeno=User.objects.create_user(username="ajeno")
        self.client.force_login(ajeno)
        self.assertEqual(self.client.get(reverse("descargar_acta_partido",args=[self.partido.pk])).status_code,404)

    def imagen_prueba(self):
        buffer=BytesIO()
        Image.new("RGB",(32,32),"red").save(buffer,format="PNG")
        return SimpleUploadedFile("escudo.png",buffer.getvalue(),content_type="image/png")

    def test_33_escudo(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("editar_escudo",args=[self.local.pk]),{"escudo":self.imagen_prueba()})
        self.assertTrue(EscudoEquipo.objects.filter(equipo=self.local).exists())
        self.assertEqual(self.client.get(reverse("ver_escudo",args=[self.local.pk])).status_code,200)

    def test_34_escudo_ajeno(self):
        self.client.force_login(self.delegado)
        r=self.client.post(reverse("editar_escudo",args=[self.visitante.pk]),{"escudo":self.imagen_prueba()})
        self.assertEqual(r.status_code,403)
        self.assertFalse(EscudoEquipo.objects.filter(equipo=self.visitante).exists())

    def test_35_historial(self):
        self.iniciar()
        self.assertTrue(HistorialActividad.objects.filter(usuario=self.admin,modulo="Partido",accion="iniciar").exists())


    def test_36_expulsado_no_marca(self):
        self.iniciar()
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=5)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=6)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 0)
        self.assertEqual(Estadistica.objects.get(id_partido=self.partido, id_jugador=self.jugador).goles, 0)

    def test_37_expulsado_no_asiste(self):
        goleador = Jugador.objects.create(nombre="Otro", apellido="Jugador", id_equipo=self.local)
        self.iniciar()
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=5)
        self.accion_partido("gol_local", id_jugador=goleador.pk, id_asistente=self.jugador.pk, minuto=6)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 0)
        self.assertEqual(Estadistica.objects.get(id_partido=self.partido, id_jugador=self.jugador).asistencias, 0)

    def test_38_expulsado_no_patea(self):
        self.iniciar()
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=5)
        self.partido.refresh_from_db()
        self.preparar_penales()
        self.accion_partido("registrar_penal", id_jugador=self.jugador.pk, convertido=1)
        self.assertFalse(LanzamientoPenal.objects.filter(partido=self.partido).exists())

    def test_39_doble_amarilla(self):
        self.iniciar()
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=2)
        self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=3)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=4)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 1)
        estadistica = Estadistica.objects.get(id_partido=self.partido, id_jugador=self.jugador)
        self.assertEqual(estadistica.tarjetas_amarillas, 2)
        self.assertEqual(estadistica.tarjetas_rojas, 1)
        self.assertEqual(estadistica.goles, 1)


    def test_40_roja_automatica_mismo_minuto(self):
        self.iniciar()
        self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=5)
        self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=12)
        eventos = EventoPartido.objects.filter(partido=self.partido, jugador=self.jugador)
        self.assertEqual(list(eventos.filter(tipo="tarjeta_amarilla").values_list("minuto", flat=True)), [5, 12])
        self.assertEqual(eventos.get(tipo="tarjeta_roja").minuto, 12)

    def test_41_gol_sin_minuto_rechazado(self):
        self.iniciar()
        self.accion_partido("gol_local", id_jugador=self.jugador.pk)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 0)
        self.assertFalse(EventoPartido.objects.filter(partido=self.partido, tipo="gol_local").exists())

    def test_42_tarjetas_sin_minuto_rechazadas(self):
        self.iniciar()
        for accion in ("tarjeta_amarilla", "tarjeta_roja"):
            self.accion_partido(accion, id_jugador=self.jugador.pk, minuto="")
            self.assertFalse(EventoPartido.objects.filter(partido=self.partido, tipo=accion).exists())

    def test_43_no_duplica_sancion_tras_expulsion(self):
        self.iniciar()
        for minuto in (5, 12, 15):
            self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=minuto)
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=16)
        estadistica = Estadistica.objects.get(id_partido=self.partido, id_jugador=self.jugador)
        self.assertEqual((estadistica.tarjetas_amarillas, estadistica.tarjetas_rojas), (2, 1))
        self.assertEqual(EventoPartido.objects.filter(partido=self.partido, tipo="tarjeta_roja").count(), 1)

    def preparar_rotacion(self):
        segundo = Jugador.objects.create(nombre="Segundo", apellido="Local", id_equipo=self.local)
        visita = Jugador.objects.create(nombre="Primero", apellido="Visita", id_equipo=self.visitante)
        self.preparar_penales()
        return segundo, visita

    def test_44_penal_repetido_bloqueado(self):
        segundo, visita = self.preparar_rotacion()
        for jugador in (self.jugador, visita, self.jugador):
            self.accion_partido("registrar_penal", id_jugador=jugador.pk, convertido=1)
        self.assertEqual(LanzamientoPenal.objects.filter(partido=self.partido).count(), 2)
        self.partido.refresh_from_db()
        self.assertEqual((self.partido.penales_local, self.partido.penales_visitante), (1, 1))

    def test_45_penal_fallado_cuenta_rotacion(self):
        segundo, visita = self.preparar_rotacion()
        self.accion_partido("registrar_penal", id_jugador=self.jugador.pk, convertido=0)
        self.accion_partido("registrar_penal", id_jugador=visita.pk, convertido=0)
        self.accion_partido("registrar_penal", id_jugador=self.jugador.pk, convertido=1)
        self.assertEqual(LanzamientoPenal.objects.filter(partido=self.partido).count(), 2)

    def test_46_nuevo_ciclo_penales(self):
        segundo, visita = self.preparar_rotacion()
        for jugador in (self.jugador, visita, segundo, visita, self.jugador):
            self.accion_partido("registrar_penal", id_jugador=jugador.pk, convertido=1)
        self.assertEqual(LanzamientoPenal.objects.filter(partido=self.partido).count(), 5)

    def test_47_expulsado_no_impide_nuevo_ciclo(self):
        expulsado = Jugador.objects.create(nombre="Expulsado", apellido="Local", id_equipo=self.local)
        self.iniciar()
        self.accion_partido("tarjeta_roja", id_jugador=expulsado.pk, minuto=5)
        self.partido.refresh_from_db()
        visita = Jugador.objects.create(nombre="Primero", apellido="Visita", id_equipo=self.visitante)
        self.preparar_penales()
        for jugador in (self.jugador, visita, self.jugador):
            self.accion_partido("registrar_penal", id_jugador=jugador.pk, convertido=1)
        self.assertEqual(LanzamientoPenal.objects.filter(partido=self.partido).count(), 3)

    def test_48_finalizar_sin_mvp(self):
        self.client.force_login(self.admin)
        self.partido.estado="descanso"
        self.partido.periodo="segundo_tiempo"
        self.partido.save()
        self.accion_partido("partido_finalizado")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado,"descanso")

    def test_49_mvp_antes_de_finalizar(self):
        self.iniciar()
        self.client.post(reverse("asignar_jugador_destacado",args=[self.partido.pk]),{"jugador_destacado":self.jugador.pk})
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.jugador_destacado_id,self.jugador.pk)

    def test_50_pdf_sin_mvp(self):
        self.client.force_login(self.admin)
        self.partido.estado="finalizado"
        self.partido.save()
        self.assertEqual(self.client.get(reverse("descargar_acta_partido",args=[self.partido.pk])).status_code,404)

    def test_51_no_quitar_mvp(self):
        self.client.force_login(self.admin)
        self.partido.estado="finalizado"
        self.partido.jugador_destacado=self.jugador
        self.partido.save()
        self.client.post(reverse("asignar_jugador_destacado",args=[self.partido.pk]),{"jugador_destacado":""})
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.jugador_destacado_id,self.jugador.pk)

    def datos_programacion(self):
        return {"fecha": (date.today()+timedelta(days=1)).isoformat(), "hora": "17:30", "arbitro": self.arbitro.pk, "cancha": self.cancha.pk}

    def test_52_programacion_desde_campeonatos(self):
        self.client.force_login(self.admin)
        respuesta = self.client.post(reverse("configurar_partido", args=[self.partido.pk]), self.datos_programacion())
        self.assertIn(reverse("campeonatos"), respuesta.url)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.hora, time(17,30))
        self.assertEqual(self.partido.equipo_local_id, self.local.pk)

    def test_53_delegado_no_configura(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("configurar_partido", args=[self.partido.pk]), self.datos_programacion())
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.hora, time(15,0))

    def test_54_no_configurar_partido_iniciado(self):
        self.iniciar()
        self.client.post(reverse("configurar_partido", args=[self.partido.pk]), self.datos_programacion())
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.hora, time(15,0))

    def test_55_programacion_visible_en_campeonatos(self):
        self.client.force_login(self.admin)
        respuesta = self.client.get(reverse("campeonatos"), {"programacion": self.campeonato.pk})
        self.assertContains(respuesta, reverse("configurar_partido", args=[self.partido.pk]))
        self.client.force_login(self.delegado)
        respuesta = self.client.get(reverse("campeonatos"), {"programacion": self.campeonato.pk})
        self.assertContains(respuesta, "Equipo local")
        self.assertNotContains(respuesta, reverse("configurar_partido", args=[self.partido.pk]))


    def datos_registro(self, **cambios):
        datos = dict(username="nuevo_delegado", first_name="Nombre", last_name="Apellido", email="nuevo@example.com", rut="12.345.678-5", telefono="+56 9 1234 5678", password1="ClaveSegura987!", password2="ClaveSegura987!")
        datos.update(cambios)
        return datos

    def test_56_registro_delegado(self):
        self.client.post(reverse("registrarse"), self.datos_registro())
        usuario = User.objects.get(username="nuevo_delegado")
        self.assertEqual(usuario.first_name, "Nombre")
        self.assertFalse(usuario.is_staff)
        self.assertEqual(usuario.perfil.rut, "12345678-5")
        self.assertEqual(usuario.perfil.telefono, "+56912345678")

    def test_57_rut_invalido(self):
        self.client.post(reverse("registrarse"), self.datos_registro(rut="12345678-0"))
        self.assertFalse(User.objects.filter(username="nuevo_delegado").exists())

    def test_58_rut_duplicado(self):
        PerfilUsuario.objects.filter(usuario=self.delegado).update(rut="12345678-5")
        self.client.post(reverse("registrarse"), self.datos_registro())
        self.assertFalse(User.objects.filter(username="nuevo_delegado").exists())

    def test_59_telefono_invalido(self):
        self.client.post(reverse("registrarse"), self.datos_registro(telefono="123"))
        self.assertFalse(User.objects.filter(username="nuevo_delegado").exists())

    def test_60_datos_obligatorios(self):
        for campo in ("rut", "telefono", "first_name", "last_name"):
            self.client.post(reverse("registrarse"), self.datos_registro(**{campo: ""}))
            self.assertFalse(User.objects.filter(username="nuevo_delegado").exists())


    def test_61_configuracion_requiere_login(self):
        self.assertEqual(self.client.get(reverse('configuracion')).status_code,302)

    def test_62_editar_perfil_propio(self):
        self.client.force_login(self.delegado)
        datos=self.datos_registro(accion='perfil', username='editado', usuario_id=self.otro_delegado.pk)
        self.client.post(reverse('configuracion'),datos)
        self.delegado.refresh_from_db()
        self.assertEqual(self.delegado.username,'editado')
        self.assertEqual(self.delegado.perfil.rut,'12345678-5')
        self.otro_delegado.refresh_from_db()
        self.assertEqual(self.otro_delegado.username,'otro_delegado')

    def test_63_configuracion_rut_duplicado(self):
        PerfilUsuario.objects.filter(usuario=self.otro_delegado).update(rut='12345678-5')
        self.client.force_login(self.delegado)
        self.client.post(reverse('configuracion'),self.datos_registro(accion='perfil'))
        self.delegado.refresh_from_db()
        self.assertEqual(self.delegado.username,'delegado_prueba')

    def test_64_cambiar_clave(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse('configuracion'),dict(accion='clave',old_password='ClavePrueba123',new_password1='NuevaClave987!',new_password2='NuevaClave987!'))
        self.delegado.refresh_from_db()
        self.assertTrue(self.delegado.check_password('NuevaClave987!'))
        self.assertEqual(self.client.get(reverse('configuracion')).status_code,200)

    def test_65_eliminar_conserva_deporte(self):
        self.client.force_login(self.delegado)
        respuesta=self.client.post(reverse('configuracion'),dict(accion='eliminar',password='ClavePrueba123',confirmar='si'))
        self.assertRedirects(respuesta,reverse('inicio_publico'))
        self.assertFalse(User.objects.filter(pk=self.delegado.pk).exists())
        self.local.refresh_from_db()
        self.assertIsNone(self.local.usuario_delegado_id)
        self.assertTrue(Jugador.objects.filter(pk=self.jugador.pk).exists())
        self.assertTrue(Partido.objects.filter(pk=self.partido.pk).exists())

    def test_66_eliminar_clave_incorrecta(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse('configuracion'),dict(accion='eliminar',password='incorrecta',confirmar='si'))
        self.assertTrue(User.objects.filter(pk=self.delegado.pk).exists())

    def test_67_proteger_administrador(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('configuracion'),dict(accion='eliminar',password='ClavePrueba123',confirmar='si'))
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())


    def test_68_crear_equipo_con_identidad(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("crear_equipo"), {"nombre":"Nuevo FC", "color_camiseta":"#ff0000", "escudo":self.imagen_prueba()})
        equipo = Equipo.objects.get(nombre="Nuevo FC")
        self.assertEqual(equipo.color_camiseta, "#ff0000")
        self.assertEqual(equipo.usuario_delegado, self.delegado)
        self.assertTrue(EscudoEquipo.objects.filter(equipo=equipo).exists())

    def test_69_color_invalido(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("crear_equipo"), {"nombre":"Invalido FC", "color_camiseta":"red"})
        self.assertFalse(Equipo.objects.filter(nombre="Invalido FC").exists())

    def test_70_escudo_invalido_no_crea_equipo(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("crear_equipo"), {"nombre":"Invalido FC", "escudo":SimpleUploadedFile("fake.png", b"fake")})
        self.assertFalse(Equipo.objects.filter(nombre="Invalido FC").exists())

    def test_71_editar_conserva_escudo(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("editar_escudo", args=[self.local.pk]), {"escudo":self.imagen_prueba()})
        self.client.post(reverse("editar_equipo", args=[self.local.pk]), {"nombre":"Renombrado", "color_camiseta":"#123456"})
        self.local.refresh_from_db()
        self.assertEqual(self.local.color_camiseta, "#123456")
        self.assertEqual(self.local.nombre, "Renombrado")
        self.assertTrue(EscudoEquipo.objects.filter(equipo=self.local).exists())

    def test_72_editar_equipo_ajeno(self):
        self.client.force_login(self.otro_delegado)
        self.client.post(reverse("editar_equipo", args=[self.local.pk]), {"nombre":"Intruso", "color_camiseta":"#123456"})
        self.local.refresh_from_db()
        self.assertEqual(self.local.nombre, "Equipo local")
        self.assertEqual(self.local.color_camiseta, "")

    def test_73_admin_edita_identidad(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("editar_equipo", args=[self.local.pk]), {"nombre":"Equipo local", "color_camiseta":"#ffffff", "escudo":self.imagen_prueba()})
        self.local.refresh_from_db()
        self.assertEqual(self.local.color_camiseta, "#ffffff")
        self.assertEqual(self.local.usuario_delegado, self.delegado)
        self.assertTrue(EscudoEquipo.objects.filter(equipo=self.local).exists())

    def test_74_quitar_escudo(self):
        self.client.force_login(self.delegado)
        self.client.post(reverse("editar_escudo", args=[self.local.pk]), {"escudo":self.imagen_prueba()})
        self.client.post(reverse("editar_equipo", args=[self.local.pk]), {"nombre":"Equipo local", "quitar_escudo":"on"})
        self.assertFalse(EscudoEquipo.objects.filter(equipo=self.local).exists())


    def test_75_crear_jugador_rut(self):
        self.client.force_login(self.delegado)
        r = self.client.post(reverse("crear_jugador"), dict(nombre="Nuevo", apellido="Prueba", rut="12.345.678-5", id_equipo=self.local.pk))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Jugador.objects.filter(rut="12345678-5", id_equipo=self.local).exists())

    def test_76_rut_invalido(self):
        self.client.force_login(self.delegado)
        r = self.client.post(reverse("crear_jugador"), dict(nombre="Nuevo", apellido="Prueba", rut="12345678-0", id_equipo=self.local.pk))
        self.assertEqual(r.status_code, 200)
        self.assertIn("rut", r.context["form"].errors)

    def test_77_rut_duplicado(self):
        self.jugador.rut = "12345678-5"
        self.jugador.save()
        self.client.force_login(self.delegado)
        r = self.client.post(reverse("crear_jugador"), dict(nombre="Nuevo", apellido="Prueba", rut="12.345.678-5", id_equipo=self.local.pk))
        self.assertEqual(r.status_code, 200)
        self.assertIn("rut", r.context["form"].errors)

    def test_78_editar_jugador_existente(self):
        self.client.force_login(self.delegado)
        r = self.client.post(reverse("editar_jugador", args=[self.jugador.pk]), dict(nombre=self.jugador.nombre, apellido=self.jugador.apellido, rut="12345678-5", id_equipo=self.local.pk))
        self.assertEqual(r.status_code, 302)
        self.jugador.refresh_from_db()
        self.assertEqual(self.jugador.rut, "12345678-5")
        self.assertEqual(self.jugador.numero_camiseta, 10)

    def test_79_rut_privado(self):
        self.jugador.rut = "12345678-5"
        self.jugador.save()
        self.assertEqual(self.client.get(reverse("jugadores")).status_code, 302)
        self.assertNotContains(self.client.get(reverse("partidos_publicos")), "12345678-5")
        self.client.force_login(self.otro_delegado)
        self.assertNotContains(self.client.get(reverse("jugadores")), "12345678-5")
        self.assertEqual(self.client.get(reverse("editar_jugador", args=[self.jugador.pk])).status_code, 404)

    def test_80_rut_obligatorio(self):
        self.client.force_login(self.delegado)
        r = self.client.post(reverse("crear_jugador"), dict(nombre="Nuevo", apellido="Prueba", id_equipo=self.local.pk))
        self.assertEqual(r.status_code, 200)
        self.assertIn("rut", r.context["form"].errors)


    def test_81_clasificacion_inicio_delegado(self):
        self.client.force_login(self.delegado)
        self.assertContains(self.client.get(reverse("index")), 'id="ranking-copa"')

    def test_82_clasificacion_inicio_admin(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("indexadmin")), 'id="ranking-copa"')

    def test_83_copa_clasificacion_y_programacion(self):
        torneo = self.generar_copa("manual", [self.local, self.visitante])
        datos = self.client.get(reverse("rankings_publicos"), {"campeonato": torneo.pk}).json()
        self.assertEqual(datos["tipo"], "copa")
        self.assertEqual(datos["rondas"][0]["encuentros"][0]["local"], self.local.nombre)
        self.assertEqual(datos["rondas"][0]["encuentros"][0]["estado"], "Programado")
        respuesta = self.client.get(reverse("campeonatos"), {"programacion": torneo.pk})
        self.assertContains(respuesta, "Ver clasificación en Inicio")
        self.assertNotContains(respuesta, 'aria-label="Rondas de eliminación"')
        self.assertContains(respuesta, 'id="programacion"')

    def test_84_liga_clasificacion_actualizada(self):
        self.partido.estado = "finalizado"
        self.partido.resultado_local = 3
        self.partido.resultado_visitante = 1
        self.partido.save()
        datos = self.client.get(reverse("rankings_publicos"), {"campeonato": self.campeonato.pk}).json()
        self.assertEqual(datos["posiciones"][0]["equipo"], self.local.nombre)
        self.assertEqual(datos["posiciones"][0]["pts"], 3)
        self.assertEqual(datos["posiciones"][0]["dg"], 2)


    def test_85_reclamacion_crear(self):
        from .models import Reclamacion
        self.client.force_login(self.delegado)
        self.client.post(reverse("reclamaciones"), {"titulo":"Prueba", "descripcion":"Detalle"})
        self.assertTrue(Reclamacion.objects.filter(usuario=self.delegado, estado="pendiente").exists())

    def test_86_reclamacion_privacidad(self):
        from .models import Reclamacion, EvidenciaReclamacion
        r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Privado123", descripcion="Detalle")
        e = EvidenciaReclamacion.objects.create(reclamacion=r, nombre="prueba.pdf", contenido=b"%PDF-", tipo="application/pdf")
        self.client.force_login(self.otro_delegado)
        self.assertNotContains(self.client.get(reverse("reclamaciones")), "Privado123")
        self.assertEqual(self.client.get(reverse("descargar_evidencia", args=[e.pk])).status_code,404)
        self.client.force_login(self.delegado)
        self.assertEqual(self.client.get(reverse("descargar_evidencia", args=[e.pk])).status_code,200)

    def test_87_reclamacion_resolver(self):
        from .models import Reclamacion
        r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle")
        url = reverse("resolver_reclamacion", args=[r.pk])
        self.client.force_login(self.delegado)
        self.client.post(url, {"estado":"aceptada", "respuesta":"Motivo"})
        r.refresh_from_db()
        self.assertEqual(r.estado,"pendiente")
        self.client.force_login(self.admin)
        self.client.post(url, {"estado":"aceptada", "respuesta":""})
        r.refresh_from_db()
        self.assertEqual(r.estado,"pendiente")
        self.client.post(url, {"estado":"aceptada", "respuesta":"Motivo"})
        r.refresh_from_db()
        self.assertEqual(r.estado,"aceptada")
        self.client.post(url, {"estado":"rechazada", "respuesta":"Otro"})
        r.refresh_from_db()
        self.assertEqual(r.estado,"aceptada")

    def test_88_reclamacion_adjunto_invalido(self):
        from .models import Reclamacion
        self.client.force_login(self.delegado)
        self.client.post(reverse("reclamaciones"), {"titulo":"Prueba", "descripcion":"Detalle", "evidencias":SimpleUploadedFile("mal.exe", b"invalid")})
        self.assertFalse(Reclamacion.objects.exists())

    def test_89_reclamacion_adjunto_valido(self):
        from .models import EvidenciaReclamacion
        self.client.force_login(self.delegado)
        salida = BytesIO()
        Image.new("RGB", (10,10)).save(salida, format="PNG")
        self.client.post(reverse("reclamaciones"), {"titulo":"Prueba", "descripcion":"Detalle", "evidencias":SimpleUploadedFile("foto.png", salida.getvalue())})
        self.assertEqual(EvidenciaReclamacion.objects.count(),1)

    def test_90_reclamacion_anonimo(self):
        self.assertEqual(self.client.get(reverse("reclamaciones")).status_code,302)


    def test_91_eliminar_reclamacion_propia_y_evidencias(self):
        from .models import Reclamacion, EvidenciaReclamacion
        r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle")
        e = EvidenciaReclamacion.objects.create(reclamacion=r, nombre="prueba.pdf", contenido=b"%PDF-", tipo="application/pdf")
        self.client.force_login(self.delegado)
        url = reverse("eliminar_reclamacion", args=[r.pk])
        self.assertContains(self.client.get(reverse("reclamaciones")), url)
        self.assertRedirects(self.client.post(url), reverse("reclamaciones"))
        self.assertFalse(Reclamacion.objects.filter(pk=r.pk).exists())
        self.assertFalse(EvidenciaReclamacion.objects.filter(pk=e.pk).exists())
        self.assertTrue(HistorialActividad.objects.filter(usuario=self.delegado, modulo="Reclamaciones", accion="Eliminar", detalle__contains=f"#{r.pk}").exists())

    def test_92_eliminar_reclamacion_ajena_bloqueado(self):
        from .models import Reclamacion
        r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle")
        self.client.force_login(self.otro_delegado)
        self.assertEqual(self.client.post(reverse("eliminar_reclamacion", args=[r.pk])).status_code, 404)
        self.assertTrue(Reclamacion.objects.filter(pk=r.pk).exists())

    def test_93_delegado_no_elimina_resueltas(self):
        from .models import Reclamacion
        self.client.force_login(self.delegado)
        for estado in ("aceptada", "rechazada"):
            r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle", estado=estado)
            url = reverse("eliminar_reclamacion", args=[r.pk])
            self.assertNotContains(self.client.get(reverse("reclamaciones")), url)
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertTrue(Reclamacion.objects.filter(pk=r.pk).exists())

    def test_94_admin_elimina_cualquier_estado(self):
        from .models import Reclamacion
        self.client.force_login(self.admin)
        for estado in ("pendiente", "aceptada", "rechazada"):
            r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle", estado=estado)
            url = reverse("eliminar_reclamacion", args=[r.pk])
            self.assertContains(self.client.get(reverse("reclamaciones")), url)
            self.assertRedirects(self.client.post(url), reverse("reclamaciones"))
            self.assertFalse(Reclamacion.objects.filter(pk=r.pk).exists())

    def test_95_eliminar_reclamacion_requiere_login_post_y_csrf(self):
        from .models import Reclamacion
        from django.test import Client
        r = Reclamacion.objects.create(administrador_propietario=self.admin, usuario=self.delegado, titulo="Prueba", descripcion="Detalle")
        url = reverse("eliminar_reclamacion", args=[r.pk])
        self.assertEqual(self.client.post(url).status_code, 302)
        self.client.force_login(self.delegado)
        self.assertEqual(self.client.get(url).status_code, 405)
        cliente = Client(enforce_csrf_checks=True)
        cliente.force_login(self.delegado)
        self.assertEqual(cliente.post(url).status_code, 403)
        self.assertTrue(Reclamacion.objects.filter(pk=r.pk).exists())

    def test_96_modalidad_reglamento(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("crear_campeonato"), dict(nombre="Fútbol siete", tipo="liga", cantidad_equipos=4, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=90), estado="planificación", minutos_tiempo=25, minutos_alargue=5, modalidad=7, minimo_jugadores=5, diferencia_reglamentaria=3))
        torneo = Campeonato.objects.get(nombre="Fútbol siete")
        self.assertEqual((torneo.modalidad, torneo.minimo_jugadores), (7, 5))

    def test_97_minimo_invalido_futbol_once(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("crear_campeonato"), dict(nombre="Inválido", tipo="liga", cantidad_equipos=4, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=90), estado="planificación", minutos_tiempo=45, minutos_alargue=15, modalidad=11, minimo_jugadores=5, diferencia_reglamentaria=3))
        self.assertFalse(Campeonato.objects.filter(nombre="Inválido").exists())

    def test_98_campeonato_anterior_sin_reglamento(self):
        self.assertEqual(self.campeonato.modalidad, 0)
        self.assertEqual(self.campeonato.minimo_jugadores, 0)


    def preparar_alineacion(self):
        self.campeonato.modalidad = 5
        self.campeonato.minimo_jugadores = 3
        self.campeonato.save()
        datos = {}
        for equipo in (self.local, self.visitante):
            while equipo.jugador_set.count() < 4:
                Jugador.objects.create(nombre="Jugador", apellido="Alineación", id_equipo=equipo)
            ids = list(equipo.jugador_set.order_by("pk").values_list("pk", flat=True))
            datos[f"titulares_{equipo.pk}"] = ids[:3]
            datos[f"suplentes_{equipo.pk}"] = ids[3:]
        self.client.force_login(self.admin)
        return datos

    def test_99_inicio_sin_alineacion_bloqueado(self):
        self.preparar_alineacion()
        self.accion_partido("iniciar")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "programado")

    def test_100_alineacion_valida(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "en_juego")
        self.assertEqual(len(self.partido.alineacion[str(self.local.pk)]["activos"]), 3)

    def test_101_suplente_no_marca_y_sustitucion(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        sale = datos[f"titulares_{self.local.pk}"][0]
        entra = datos[f"suplentes_{self.local.pk}"][0]
        self.accion_partido("gol_local", id_jugador=entra, minuto=1)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 0)
        self.accion_partido("sustitucion", sale=sale, entra=entra)
        self.accion_partido("gol_local", id_jugador=entra, minuto=2)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.resultado_local, 1)
        self.assertNotIn(sale, self.partido.alineacion[str(self.local.pk)]["activos"])

    def test_102_limite_sustituciones_por_equipo(self):
        datos = self.preparar_alineacion()
        self.campeonato.limite_sustituciones = 1
        self.campeonato.save()
        self.accion_partido("iniciar", **datos)
        for equipo in (self.local, self.visitante):
            sale = datos[f"titulares_{equipo.pk}"][0]
            entra = datos[f"suplentes_{equipo.pk}"][0]
            self.accion_partido("sustitucion", sale=sale, entra=entra)
            self.accion_partido("sustitucion", sale=entra, entra=sale)
            self.partido.refresh_from_db()
            self.assertEqual(self.partido.alineacion[str(equipo.pk)]["cambios"], 1)
            self.assertIn(entra, self.partido.alineacion[str(equipo.pk)]["activos"])

    def test_103_cambios_ilimitados_con_reingreso(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        sale = datos[f"titulares_{self.local.pk}"][0]
        entra = datos[f"suplentes_{self.local.pk}"][0]
        for i in range(8):
            self.accion_partido("sustitucion", sale=sale, entra=entra)
            sale, entra = entra, sale
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.alineacion[str(self.local.pk)]["cambios"], 8)

    def test_104_sin_reingreso(self):
        datos = self.preparar_alineacion()
        self.campeonato.permitir_reingreso = False
        self.campeonato.save()
        self.accion_partido("iniciar", **datos)
        sale = datos[f"titulares_{self.local.pk}"][0]
        entra = datos[f"suplentes_{self.local.pk}"][0]
        self.accion_partido("sustitucion", sale=sale, entra=entra)
        self.accion_partido("sustitucion", sale=entra, entra=sale)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.alineacion[str(self.local.pk)]["cambios"], 1)

    def test_105_sin_sustituciones(self):
        datos = self.preparar_alineacion()
        self.campeonato.limite_sustituciones = 0
        self.campeonato.save()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("sustitucion", sale=datos[f"titulares_{self.local.pk}"][0], entra=datos[f"suplentes_{self.local.pk}"][0])
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.alineacion[str(self.local.pk)]["cambios"], 0)


    def test_106_derrota_por_roja(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=2)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "descanso")
        self.assertIsNone(self.partido.reloj_inicio)
        self.assertEqual((self.partido.resultado_local, self.partido.resultado_visitante), (0, 3))
        self.assertEqual(self.partido.derrota_reglamentaria["real_local"], 1)
        self.assertEqual(Estadistica.objects.get(id_partido=self.partido,id_jugador=self.jugador).goles, 1)
        self.accion_partido("iniciar_segundo_tiempo")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "descanso")
        self.partido.jugador_destacado = self.jugador
        self.partido.save(update_fields=["jugador_destacado"])
        self.accion_partido("partido_finalizado")
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "finalizado")

    def test_107_doble_amarilla_reglamentaria(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        for minuto in (1, 2):
            self.accion_partido("tarjeta_amarilla", id_jugador=self.jugador.pk, minuto=minuto)
        self.partido.refresh_from_db()
        self.assertTrue(self.partido.derrota_reglamentaria)

    def test_108_roja_suplente_no_reduce(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("tarjeta_roja", id_jugador=datos[f"suplentes_{self.local.pk}"][0], minuto=1)
        self.partido.refresh_from_db()
        self.assertFalse(self.partido.derrota_reglamentaria)
        self.assertEqual(len(self.partido.alineacion[str(self.local.pk)]["activos"]), 3)

    def test_109_conserva_ventaja_superior(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        for minuto in range(1, 5):
            self.accion_partido("gol_visitante", id_jugador=datos[f"titulares_{self.visitante.pk}"][0], minuto=minuto)
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=5)
        self.partido.refresh_from_db()
        self.assertEqual((self.partido.resultado_local, self.partido.resultado_visitante), (0, 4))
        self.assertTrue(self.partido.derrota_reglamentaria)


    def test_110_lesion_con_reemplazo(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        entra = datos[f"suplentes_{self.local.pk}"][0]
        self.accion_partido("lesion", sale=self.jugador.pk, entra=entra)
        self.partido.refresh_from_db()
        a = self.partido.alineacion[str(self.local.pk)]
        self.assertIn(entra, a["activos"])
        self.assertIn(self.jugador.pk, a["lesionados"])
        self.assertNotIn(self.jugador.pk, a["suplentes"])
        self.assertEqual(a["cambios"], 1)
        self.assertFalse(self.partido.derrota_reglamentaria)
        self.assertTrue(EventoPartido.objects.filter(partido=self.partido, tipo="lesion").exists())

    def test_111_lesion_sin_reemplazo(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("lesion", sale=self.jugador.pk)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.derrota_reglamentaria["causa"], "lesion")
        self.assertEqual((self.partido.resultado_local, self.partido.resultado_visitante), (0, 3))
        self.assertIsNone(self.partido.reloj_inicio)

    def test_112_lesion_reemplazo_no_permitido(self):
        datos = self.preparar_alineacion()
        self.campeonato.limite_sustituciones = 0
        self.campeonato.save()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("lesion", sale=self.jugador.pk, entra=datos[f"suplentes_{self.local.pk}"][0])
        self.partido.refresh_from_db()
        self.assertIn(self.jugador.pk, self.partido.alineacion[str(self.local.pk)]["activos"])
        self.assertFalse(EventoPartido.objects.filter(partido=self.partido, tipo="lesion").exists())


    def test_113_tabla_derrota_reglamentaria(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.accion_partido("tarjeta_roja", id_jugador=self.jugador.pk, minuto=2)
        self.partido.jugador_destacado = self.jugador
        self.partido.save(update_fields=["jugador_destacado"])
        self.accion_partido("partido_finalizado")
        r = self.client.get(reverse("rankings_publicos"), {"campeonato": self.campeonato.pk}).json()
        filas = {f["equipo"]: f for f in r["posiciones"]}
        self.assertEqual((filas[self.visitante.nombre]["pts"], filas[self.visitante.nombre]["dg"]), (3, 3))
        self.assertEqual((filas[self.local.nombre]["pts"], filas[self.local.nombre]["dg"]), (0, -3))
        self.assertEqual(r["goleadores"][0]["total"], 1)

    def test_114_copa_derrota_reglamentaria(self):
        datos = self.preparar_alineacion()
        self.campeonato.tipo = "copa"
        self.campeonato.save(update_fields=["tipo"])
        self.partido.ronda = "final"
        self.partido.save(update_fields=["ronda"])
        self.accion_partido("iniciar", **datos)
        self.accion_partido("lesion", sale=self.jugador.pk)
        self.partido.jugador_destacado = self.jugador
        self.partido.save(update_fields=["jugador_destacado"])
        self.accion_partido("partido_finalizado")
        self.partido.refresh_from_db()
        self.campeonato.refresh_from_db()
        self.assertEqual(self.partido.estado, "finalizado")
        self.assertEqual(self.partido.equipo_clasificado_id, self.visitante.pk)
        self.assertEqual(self.campeonato.campeon_id, self.visitante.pk)

    def test_115_acta_reglamentaria(self):
        from unittest.mock import patch
        from reportlab.platypus import SimpleDocTemplate
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.accion_partido("lesion", sale=self.jugador.pk)
        self.partido.jugador_destacado = self.jugador
        self.partido.save(update_fields=["jugador_destacado"])
        self.accion_partido("partido_finalizado")
        textos = []
        original = SimpleDocTemplate.build
        def capturar(doc, story, *args, **kwargs):
            textos.extend(x.getPlainText() for x in story if hasattr(x, "getPlainText"))
            return original(doc, story, *args, **kwargs)
        with patch.object(SimpleDocTemplate, "build", capturar):
            r = self.client.get(reverse("descargar_acta_partido", args=[self.partido.pk]))
            self.assertEqual(r.status_code, 200)
            self.assertTrue(b"".join(r.streaming_content).startswith(b"%PDF-"))
        self.assertIn("Marcador real: 1 - 0", textos)
        self.assertIn("Marcador oficial: 0 - 3", textos)
        self.assertTrue(any("Causa: Lesión" in x for x in textos))

    def test_116_alineacion_inicial_conservada(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("sustitucion", sale=self.jugador.pk, entra=datos[f"suplentes_{self.local.pk}"][0])
        self.partido.refresh_from_db()
        a = self.partido.alineacion[str(self.local.pk)]
        self.assertEqual(a["titulares_iniciales"], datos[f"titulares_{self.local.pk}"])
        self.assertEqual(a["suplentes_iniciales"], datos[f"suplentes_{self.local.pk}"])
        self.assertNotIn(self.jugador.pk, a["activos"])


    def test_117_publico_alineacion_y_cambios(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("sustitucion", sale=self.jugador.pk, entra=datos[f"suplentes_{self.local.pk}"][0])
        self.client.logout()
        p = self.client.get(reverse("partidos_publicos")).json()["partidos"][0]
        self.assertEqual(p["modalidad"], "Fútbol 5")
        a = p["alineaciones"][0]
        self.assertEqual(a["cambios"], 1)
        self.assertIn(str(self.jugador), a["titulares_iniciales"])
        self.assertNotIn(str(self.jugador), a["activos"])
        self.assertEqual(len(a["activos"]), 3)
        self.assertTrue(any(e["tipo"] == "Sustitución" for e in p["eventos_deportivos"]))
        self.assertEqual(p["goles"], [])

    def test_118_publico_derrota_reglamentaria(self):
        datos = self.preparar_alineacion()
        self.accion_partido("iniciar", **datos)
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.accion_partido("lesion", sale=self.jugador.pk)
        self.client.logout()
        p = self.client.get(reverse("partidos_publicos")).json()["partidos"][0]
        d = p["derrota_reglamentaria"]
        self.assertEqual((d["real_local"], d["real_visitante"]), (1, 0))
        self.assertEqual((p["resultado_local"], p["resultado_visitante"]), (0, 3))
        self.assertEqual(d["causa"], "lesion")
        self.assertIn(str(self.jugador), p["alineaciones"][0]["lesionados"])
        self.assertEqual(len(p["goles"]), 1)

    def test_119_publico_legacy_sin_datos_privados(self):
        self.jugador.rut = "12345678-5"
        self.jugador.save(update_fields=["rut"])
        self.iniciar()
        self.accion_partido("gol_local", id_jugador=self.jugador.pk, minuto=1)
        self.client.logout()
        r = self.client.get(reverse("partidos_publicos"))
        p = r.json()["partidos"][0]
        self.assertIsNone(p["modalidad"])
        self.assertEqual(p["alineaciones"], [])
        self.assertIsNone(p["derrota_reglamentaria"])
        self.assertNotContains(r, "12345678-5")
        self.assertEqual(self.client.post(reverse("partidos_publicos")).status_code, 405)

    def datos_copa_grupos(self, **cambios):
        return dict(nombre="Copa grupos prueba", tipo="grupos", cantidad_equipos=16,
                    equipos_por_grupo=4, clasificados_por_grupo=2,
                    fecha_inicio=date.today().isoformat(), fecha_termino=(date.today()+timedelta(days=90)).isoformat(),
                    estado="planificación", minutos_tiempo=25, minutos_alargue=10) | cambios

    def test_120_crear_copa_grupos(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("crear_campeonato"), self.datos_copa_grupos())
        c = Campeonato.objects.get(nombre="Copa grupos prueba")
        self.assertEqual((c.tipo, c.equipos_por_grupo, c.clasificados_por_grupo), ("grupos", 4, 2))

    def test_121_grupos_invalidos(self):
        self.client.force_login(self.admin)
        for cambios in (dict(cantidad_equipos=10), dict(cantidad_equipos=12), dict(clasificados_por_grupo=4)):
            self.client.post(reverse("crear_campeonato"), self.datos_copa_grupos(**cambios))
            self.assertFalse(Campeonato.objects.filter(nombre="Copa grupos prueba").exists())

    def test_122_editar_grupos(self):
        self.client.force_login(self.admin)
        c = Campeonato.objects.create(administrador_propietario=self.admin, nombre="Grupos", tipo="grupos", cantidad_equipos=16, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=90))
        self.client.post(reverse("editar_campeonato", args=[c.pk]), self.datos_copa_grupos(cantidad_equipos=8))
        c.refresh_from_db()
        self.assertEqual(c.cantidad_equipos, 8)

    def test_123_bloquear_conversion_con_partidos(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("editar_campeonato", args=[self.campeonato.pk]), self.datos_copa_grupos())
        self.campeonato.refresh_from_db()
        self.assertEqual(self.campeonato.tipo, "liga")

    def preparar_grupos(self):
        equipos = [Equipo.objects.create(administrador_propietario=self.admin, nombre=f"Grupo equipo {i}", delegado="Prueba") for i in range(8)]
        c = self.crear_torneo("grupos", equipos)
        self.client.force_login(self.admin)
        return c, equipos, reverse("sortear_grupos", args=[c.pk])

    def test_124_grupos_manual(self):
        c, equipos, url = self.preparar_grupos()
        self.client.post(url, {"modo":"manual", "equipo":[e.pk for e in equipos]})
        self.assertEqual(c.grupos.count(), 2)
        self.assertEqual(set(c.grupos.get(nombre="A").integrantes.values_list("equipo_id", flat=True)), {e.pk for e in equipos[:4]})
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exists())
        self.assertContains(self.client.get(reverse("campeonatos")), "Sorteo confirmado")

    def test_125_grupos_aleatorio(self):
        c, equipos, url = self.preparar_grupos()
        self.client.post(url, {"modo":"sorteo"})
        self.assertEqual(set(IntegranteGrupo.objects.filter(campeonato=c).values_list("equipo_id", flat=True)), {e.pk for e in equipos})
        self.assertEqual([g.integrantes.count() for g in c.grupos.all()], [4,4])

    def test_126_grupos_invalidos_duplicados(self):
        c, equipos, url = self.preparar_grupos()
        self.client.post(url, {"modo":"manual", "equipo":[equipos[0].pk]*8})
        self.assertFalse(c.grupos.exists())

    def test_127_grupos_sin_cupos(self):
        c, equipos, url = self.preparar_grupos()
        InscripcionEquipo.objects.filter(campeonato=c, equipo=equipos[0]).delete()
        self.client.post(url, {"modo":"sorteo"})
        self.assertFalse(c.grupos.exists())

    def test_128_grupos_permisos(self):
        c, equipos, url = self.preparar_grupos()
        self.client.force_login(self.delegado)
        self.client.post(url, {"modo":"sorteo"})
        self.assertFalse(c.grupos.exists())

    def test_129_grupos_no_repetir_sorteo(self):
        c, equipos, url = self.preparar_grupos()
        self.client.post(url, {"modo":"manual", "equipo":[e.pk for e in equipos]})
        self.client.post(url, {"modo":"manual", "equipo":[e.pk for e in reversed(equipos)]})
        self.assertEqual(c.grupos.count(), 2)
        self.assertEqual(set(c.grupos.get(nombre="A").integrantes.values_list("equipo_id", flat=True)), {e.pk for e in equipos[:4]})

    def fixture_grupos_prueba(self):
        c, equipos, url = self.preparar_grupos()
        self.client.post(url, {"modo":"manual", "equipo":[e.pk for e in equipos]})
        return c, reverse("generar_fixture_grupos", args=[c.pk])

    def test_130_fixture_grupos(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        c.refresh_from_db()
        self.assertTrue(c.fixture_generado)
        self.assertEqual(Partido.objects.filter(id_campeonato=c).count(), 12)
        for g in c.grupos.all():
            ids = set(g.integrantes.values_list("equipo_id", flat=True))
            pares = [frozenset((p.equipo_local_id,p.equipo_visitante_id)) for p in g.partidos.all()]
            self.assertEqual(len(set(pares)), 6)
            self.assertTrue(all(par <= ids for par in pares))
            for j in range(1,4):
                ps = list(g.partidos.filter(jornada=j))
                self.assertEqual(len(ps),2)
                self.assertEqual({e for p in ps for e in (p.equipo_local_id,p.equipo_visitante_id)},ids)

    def test_131_fixture_grupos_no_repetir(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(Partido.objects.filter(id_campeonato=c).count(),12)

    def test_132_fixture_grupos_sin_sorteo(self):
        c, _, _ = self.preparar_grupos()
        self.client.post(reverse("generar_fixture_grupos",args=[c.pk]))
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exists())

    def test_133_fixture_grupos_permisos(self):
        c, url = self.fixture_grupos_prueba()
        self.client.force_login(self.delegado)
        self.client.post(url)
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exists())

    def test_134_fixture_grupos_fechas(self):
        c, url = self.fixture_grupos_prueba()
        c.fecha_termino = c.fecha_inicio
        c.save(update_fields=["fecha_termino"])
        self.client.post(url)
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exists())

    def test_135_fixture_grupos_no_eliminar(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        partido = Partido.objects.filter(id_campeonato=c).first()
        self.client.post(reverse("eliminar_partido",args=[partido.pk]))
        self.assertTrue(Partido.objects.filter(pk=partido.pk).exists())

    def test_136_tabla_grupo_resultados_finalizados(self):
        from .views import _tabla_grupo
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        g = c.grupos.first()
        p = g.partidos.first()
        p.resultado_local = 3
        p.resultado_visitante = 0
        p.estado = "finalizado"
        p.save()
        filas = _tabla_grupo(g)['posiciones']
        self.assertEqual(filas[0]['equipo'].pk, p.equipo_local_id)
        self.assertEqual((filas[0]['pts'], filas[0]['dg'], filas[0]['pj']), (3,3,1))
        self.assertEqual(sum(f['pj'] for f in filas),2)
        self.assertFalse(_tabla_grupo(g)['completa'])

    def test_137_tabla_grupo_empate(self):
        from .views import _tabla_grupo
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        c.refresh_from_db()

        g = c.grupos.first()
        g.partidos.update(
            estado="finalizado",
            resultado_local=1,
            resultado_visitante=1
        )

        tabla = _tabla_grupo(g)

        self.assertTrue(tabla['completa'])
        self.assertTrue(all(
            f['pts'] == 3
            and f['empate_pendiente']
            and not f['clasificado']
            for f in tabla['posiciones']
        ))

    def test_138_tabla_grupos_api_publica(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        self.client.logout()
        datos = self.client.get(reverse("rankings_publicos"), {"campeonato":c.pk}).json()
        self.assertEqual(len(datos['grupos']),2)
        self.assertEqual(len(datos['grupos'][0]['posiciones']),4)
        self.assertEqual(datos['rondas'],[])

    def test_139_tabla_grupos_panel(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        self.assertContains(self.client.get(reverse("campeonatos")), "Tabla de posiciones")


    def preparar_eliminatorias_grupos(self):
        c, url = self.fixture_grupos_prueba()
        self.client.post(url)
        for g in c.grupos.all():
            for p in g.partidos.all():
                p.estado = "finalizado"
                p.resultado_local = 2 if p.equipo_local_id < p.equipo_visitante_id else 0
                p.resultado_visitante = 2 if p.equipo_visitante_id < p.equipo_local_id else 0
                p.save()
        return c, reverse("generar_eliminatorias_grupos", args=[c.pk])

    def test_140_eliminatorias_grupos(self):
        c, url = self.preparar_eliminatorias_grupos()
        self.client.post(url)
        self.client.post(url)
        ps = Partido.objects.filter(id_campeonato=c, ronda="semifinal")
        self.assertEqual(ps.count(), 2)
        self.assertEqual(len({e for p in ps for e in (p.equipo_local_id,p.equipo_visitante_id)}),4)
        for p in ps:
            self.assertNotEqual(IntegranteGrupo.objects.get(campeonato=c,equipo_id=p.equipo_local_id).grupo_id, IntegranteGrupo.objects.get(campeonato=c,equipo_id=p.equipo_visitante_id).grupo_id)

    def test_141_eliminatorias_incompletas(self):
        c, url = self.preparar_eliminatorias_grupos()
        p = Partido.objects.filter(id_campeonato=c).first()
        p.estado = "programado"
        p.save()
        self.client.post(url)
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exclude(ronda="grupos").exists())

    def test_142_eliminatorias_igualdad(self):
        c, url = self.preparar_eliminatorias_grupos()
        Partido.objects.filter(id_campeonato=c).update(resultado_local=0,resultado_visitante=0)
        self.client.post(url)
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exclude(ronda="grupos").exists())

    def test_143_eliminatorias_permiso(self):
        c, url = self.preparar_eliminatorias_grupos()
        self.client.force_login(self.delegado)
        self.client.post(url)
        self.assertFalse(Partido.objects.filter(id_campeonato=c).exclude(ronda="grupos").exists())

    def test_144_avance_eliminatorias_grupos(self):
        from .views import _avanzar_copa
        c, url = self.preparar_eliminatorias_grupos()
        self.client.post(url)
        for p in Partido.objects.filter(id_campeonato=c,ronda="semifinal"):
            p.estado = "finalizado"
            p.resultado_local = 2
            p.save()
            _avanzar_copa(p)
        self.assertEqual(Partido.objects.filter(id_campeonato=c,ronda="final").count(),1)
        self.assertEqual(Partido.objects.filter(id_campeonato=c,ronda="grupos").count(),12)


    def test_145_mundial_api_clasificados(self):
        c, url = self.preparar_eliminatorias_grupos()
        self.client.logout()
        d = self.client.get(reverse("rankings_publicos"), {"campeonato": c.pk}).json()
        self.assertEqual(d["clasificados_por_grupo"], 2)
        self.assertEqual(sum(f["clasificado"] for g in d["grupos"] for f in g["posiciones"]), 4)
        self.assertEqual(d["rondas"], [])

    def test_146_mundial_api_grupos_y_llaves(self):
        c, url = self.preparar_eliminatorias_grupos()
        self.client.post(url)
        self.client.logout()
        d = self.client.get(reverse("rankings_publicos"), {"campeonato": c.pk}).json()
        self.assertEqual(len(d["grupos"]), 2)
        self.assertEqual(len(d["rondas"]), 2)
        self.assertEqual(len(d["rondas"][0]["encuentros"]), 2)
        self.assertEqual(d["rondas"][1]["encuentros"][0]["local"], "Por definir")

    def test_147_mundial_visualizacion_inicio(self):
        self.client.logout()
        self.assertContains(self.client.get(reverse("inicio_publico")), "Fase de grupos")
        self.client.force_login(self.delegado)
        self.assertContains(self.client.get(reverse("index")), "Fase de grupos")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("indexadmin")), "Fase de grupos")


    def preparar_desempate(self):
        c, url = self.preparar_eliminatorias_grupos()
        Partido.objects.filter(id_campeonato=c).update(resultado_local=0, resultado_visitante=0)
        return c, url

    def test_148_desempate_persistente(self):
        from .views import _tabla_grupo
        c, url = self.preparar_desempate()
        g = c.grupos.first()
        ruta = reverse('resolver_desempate_grupo', args=[g.pk])
        self.client.post(ruta)
        g.refresh_from_db()
        guardado = g.desempates
        self.assertTrue(guardado)
        tabla = _tabla_grupo(g)
        self.assertEqual(sum(f['clasificado'] for f in tabla['posiciones']), 2)
        self.assertFalse(tabla['pendientes'])
        self.client.post(ruta)
        g.refresh_from_db()
        self.assertEqual(g.desempates, guardado)

    def test_149_desempate_permiso(self):
        c, url = self.preparar_desempate()
        g = c.grupos.first()
        self.client.force_login(self.delegado)
        self.client.post(reverse('resolver_desempate_grupo', args=[g.pk]))
        g.refresh_from_db()
        self.assertEqual(g.desempates, {})

    def test_150_desempate_incompleto(self):
        c, url = self.preparar_desempate()
        g = c.grupos.first()
        g.partidos.update(estado='programado')
        self.client.post(reverse('resolver_desempate_grupo', args=[g.pk]))
        g.refresh_from_db()
        self.assertEqual(g.desempates, {})

    def test_151_desempate_genera_eliminatorias(self):
        c, url = self.preparar_desempate()
        for g in c.grupos.all():
            self.client.post(reverse('resolver_desempate_grupo', args=[g.pk]))
        self.client.post(url)
        self.assertEqual(Partido.objects.filter(id_campeonato=c, ronda='semifinal').count(), 2)

    def test_152_desempate_cambio_resultado(self):
        from .views import _tabla_grupo
        c, url = self.preparar_desempate()
        g = c.grupos.first()
        self.client.post(reverse('resolver_desempate_grupo', args=[g.pk]))
        g.partidos.update(resultado_local=1, resultado_visitante=1)
        g.refresh_from_db()
        self.assertTrue(_tabla_grupo(g)['pendientes'])


class PruebasAislamientoCampeonatos(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="propietario_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="propietario_b", is_staff=True, is_superuser=True)
        cls.hans = User.objects.create_user(username="admin_asociado", is_staff=True)
        PerfilUsuario.objects.create(usuario=cls.hans, administrador_propietario=cls.a, rol="administrador")
        cls.delegado = User.objects.create_user(username="delegado_a")
        PerfilUsuario.objects.create(usuario=cls.delegado, administrador_propietario=cls.a)
        cls.equipo = Equipo.objects.create(nombre="Equipo A", delegado="Prueba", usuario_delegado=cls.delegado, administrador_propietario=cls.a)
        for nombre, propietario in (("a", cls.a), ("b", cls.b)):
            setattr(cls, "torneo_" + nombre, Campeonato.objects.create(nombre="Torneo " + nombre, tipo="liga", cantidad_equipos=2, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=30), administrador_propietario=propietario))
        cls.solicitud = SolicitudCampeonato.objects.create(campeonato=cls.torneo_a, equipo=cls.equipo, usuario=cls.delegado, estado="pendiente")

    def test_listado_aislado(self):
        self.client.force_login(self.b)
        respuesta = self.client.get(reverse("campeonatos"))
        self.assertEqual([c.pk for c in respuesta.context["campeonatos"]], [self.torneo_b.pk])

    def test_administrador_asociado_comparte_espacio(self):
        self.client.force_login(self.hans)
        respuesta = self.client.get(reverse("campeonatos"))
        self.assertEqual([c.pk for c in respuesta.context["campeonatos"]], [self.torneo_a.pk])

    def test_operaciones_ajenas_bloqueadas(self):
        self.client.force_login(self.b)
        for vista in ("editar_campeonato", "eliminar_campeonato", "generar_fixture_liga", "generar_llaves_copa", "sortear_grupos", "generar_fixture_grupos", "generar_eliminatorias_grupos"):
            with self.subTest(vista=vista):
                self.assertEqual(self.client.post(reverse(vista, args=[self.torneo_a.pk])).status_code, 404)
        self.assertTrue(Campeonato.objects.filter(pk=self.torneo_a.pk).exists())

    def test_solicitud_ajena_bloqueada(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.post(reverse("gestionar_solicitud", args=[self.solicitud.pk]), {"accion":"aprobar"}).status_code, 404)
        self.solicitud.refresh_from_db()
        self.assertEqual(self.solicitud.estado, "pendiente")

    def test_delegado_no_solicita_campeonato_ajeno(self):
        self.client.force_login(self.delegado)
        self.assertEqual(self.client.post(reverse("solicitar_campeonato", args=[self.torneo_b.pk]), {"equipo":self.equipo.pk}).status_code, 404)

    def test_creacion_por_administrador_asociado(self):
        self.client.force_login(self.hans)
        self.client.post(reverse("crear_campeonato"), dict(nombre="Nuevo torneo A", tipo="liga", cantidad_equipos=4, fecha_inicio=date.today().isoformat(), fecha_termino=(date.today()+timedelta(days=90)).isoformat(), estado="planificación", minutos_tiempo=25, minutos_alargue=10))
        self.assertEqual(Campeonato.objects.get(nombre="Nuevo torneo A").administrador_propietario_id, self.a.pk)


class PruebasAislamientoEquipos(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="dueno_equipo_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="dueno_equipo_b", is_staff=True, is_superuser=True)
        cls.hans = User.objects.create_user(username="asociado_equipo", is_staff=True)
        PerfilUsuario.objects.create(usuario=cls.hans, administrador_propietario=cls.a, rol="administrador")
        cls.delegado = User.objects.create_user(username="delegado_equipo")
        PerfilUsuario.objects.create(usuario=cls.delegado, administrador_propietario=cls.a)
        cls.libre = User.objects.create_user(username="sin_propietario")
        cls.equipo = Equipo.objects.create(nombre="Equipo privado A", delegado="Prueba", usuario_delegado=cls.delegado, administrador_propietario=cls.a)
        cls.jugador = Jugador.objects.create(nombre="Jugador privado", apellido="Prueba", id_equipo=cls.equipo)

    def test_listados_ajenos(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("equipos")).context["total_equipos"], 0)
        self.assertEqual(self.client.get(reverse("jugadores")).context["total_jugadores"], 0)

    def test_edicion_eliminacion_equipo_ajeno(self):
        self.client.force_login(self.b)
        for vista in ("editar_equipo", "eliminar_equipo", "editar_escudo"):
            self.assertEqual(self.client.post(reverse(vista, args=[self.equipo.pk]), {"nombre":"Intruso", "accion":"quitar"}).status_code, 404)
        self.assertTrue(Equipo.objects.filter(pk=self.equipo.pk, nombre="Equipo privado A").exists())

    def test_edicion_eliminacion_jugador_ajeno(self):
        self.client.force_login(self.b)
        for vista in ("editar_jugador", "eliminar_jugador"):
            self.assertEqual(self.client.post(reverse(vista, args=[self.jugador.pk])).status_code, 404)
        self.assertTrue(Jugador.objects.filter(pk=self.jugador.pk).exists())

    def test_crear_jugador_en_equipo_ajeno(self):
        self.client.force_login(self.b)
        r = self.client.post(reverse("crear_jugador"), dict(nombre="Intruso", apellido="Prueba", rut="12345678-5", id_equipo=self.equipo.pk))
        self.assertIn("id_equipo", r.context["form"].errors)
        self.assertFalse(Jugador.objects.filter(nombre="Intruso").exists())

    def test_asociado_comparte_equipos(self):
        self.client.force_login(self.hans)
        self.assertEqual(self.client.get(reverse("equipos")).context["total_equipos"], 1)
        self.assertEqual(self.client.get(reverse("jugadores")).context["total_jugadores"], 1)
        self.client.post(reverse("editar_equipo", args=[self.equipo.pk]), {"nombre":"Editado"})
        self.equipo.refresh_from_db()
        self.assertEqual(self.equipo.nombre, "Editado")

    def test_creacion_asigna_propietario(self):
        for usuario in (self.delegado, self.hans):
            self.client.force_login(usuario)
            nombre = "Nuevo " + usuario.username
            self.client.post(reverse("crear_equipo"), {"nombre":nombre})
            self.assertEqual(Equipo.objects.get(nombre=nombre).administrador_propietario_id, self.a.pk)

    def test_usuario_sin_propietario_no_crea_equipo(self):
        self.client.force_login(self.libre)
        self.assertEqual(self.client.post(reverse("crear_equipo"), {"nombre":"Sin propietario"}).status_code, 404)
        self.assertFalse(Equipo.objects.filter(nombre="Sin propietario").exists())


class PruebasAislamientoPartidos(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="partidos_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="partidos_b", is_staff=True, is_superuser=True)
        cls.hans = User.objects.create_user(username="partidos_asociado", is_staff=True)
        PerfilUsuario.objects.create(usuario=cls.hans, administrador_propietario=cls.a)
        torneo = Campeonato.objects.create(nombre="Privado A", tipo="liga", cantidad_equipos=2, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=30), administrador_propietario=cls.a)
        local, visita = [Equipo.objects.create(nombre=n, delegado="Prueba", administrador_propietario=cls.a) for n in ("Local A", "Visita A")]
        cls.partido = Partido.objects.create(id_campeonato=torneo, equipo_local=local, equipo_visitante=visita, fecha=date.today(), hora=time(15,0), ronda="liga")
        cls.jugador = Jugador.objects.create(nombre="Prueba", apellido="A", id_equipo=local)
        cls.estadistica = Estadistica.objects.create(id_partido=cls.partido, id_jugador=cls.jugador, goles=1, tarjetas_amarillas=1)

    def test_partidos_ajenos(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("partidos")).context["total_partidos"], 0)
        for vista in ("editar_partido", "eliminar_partido", "gestionar_evento_partido", "asignar_jugador_destacado", "configurar_partido"):
            self.assertEqual(self.client.post(reverse(vista,args=[self.partido.pk]), {"accion":"iniciar"}).status_code, 404)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, "programado")

    def test_estadisticas_ajenas(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("estadisticas")).context["total_registros"], 0)
        for vista in ("editar_estadistica", "eliminar_estadistica", "editar_sancion", "eliminar_sancion"):
            self.assertEqual(self.client.post(reverse(vista,args=[self.estadistica.pk])).status_code, 404)
        self.assertTrue(Estadistica.objects.filter(pk=self.estadistica.pk).exists())

    def test_sanciones_ajenas(self):
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("sanciones")).context["total_amarillas"], 0)
        self.assertEqual(self.client.post(reverse("registrar_sancion"), {"id_jugador":self.jugador.pk,"id_partido":self.partido.pk,"tarjetas_amarillas":2}).status_code, 404)

    def test_asociado_y_propietario(self):
        from .permisos import partidos_permitidos
        for usuario in (self.a, self.hans):
            self.assertTrue(partidos_permitidos(usuario).filter(pk=self.partido.pk).exists())
        self.assertFalse(partidos_permitidos(self.b).filter(pk=self.partido.pk).exists())

    def test_permiso_revocado(self):
        from .permisos import partidos_permitidos
        PerfilUsuario.objects.filter(usuario=self.hans).update(administrador_propietario=None)
        self.assertFalse(partidos_permitidos(self.hans).filter(pk=self.partido.pk).exists())


class PruebasAislamientoRecursos(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="recursos_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="recursos_b", is_staff=True, is_superuser=True)
        cls.hans = User.objects.create_user(username="recursos_asociado", is_staff=True)
        PerfilUsuario.objects.create(usuario=cls.hans, administrador_propietario=cls.a)
        cls.arbitro = Arbitro.objects.create(nombre="Arbitro A", apellido="Prueba", administrador_propietario=cls.a)
        cls.cancha = Cancha.objects.create(nombre="Cancha A", administrador_propietario=cls.a)
        cls.torneo = Campeonato.objects.create(nombre="Recursos B", tipo="liga", cantidad_equipos=2, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=30), administrador_propietario=cls.b)
        local, visita = [Equipo.objects.create(nombre=n, delegado="Prueba", administrador_propietario=cls.b) for n in ("Local B", "Visita B")]
        cls.partido = Partido.objects.create(id_campeonato=cls.torneo, equipo_local=local, equipo_visitante=visita, fecha=date.today(), hora=time(15,0), ronda="liga")

    def test_listados_separados(self):
        for usuario, total in ((self.a, 1), (self.hans, 1), (self.b, 0)):
            self.client.force_login(usuario)
            r = self.client.get(reverse("recursos_deportivos"))
            self.assertEqual(r.context["total_arbitros"], total)
            self.assertEqual(r.context["total_canchas"], total)

    def test_edicion_eliminacion_ajenas(self):
        self.client.force_login(self.b)
        for tipo, objeto in (("arbitro", self.arbitro), ("cancha", self.cancha)):
            for accion in ("editar", "eliminar"):
                r = self.client.post(reverse("recursos_deportivos"), {"accion": accion+"_"+tipo, "id_"+tipo: objeto.pk, "nombre": "Intruso"})
                self.assertEqual(r.status_code, 404)
            objeto.refresh_from_db()
            self.assertNotEqual(objeto.nombre, "Intruso")

    def test_creacion_asociado(self):
        self.client.force_login(self.hans)
        self.client.post(reverse("recursos_deportivos"), {"accion":"crear_arbitro", "nombre":"Nuevo arbitro", "apellido":"Prueba"})
        self.client.post(reverse("recursos_deportivos"), {"accion":"crear_cancha", "nombre":"Nueva cancha"})
        self.assertEqual(Arbitro.objects.get(nombre="Nuevo arbitro").administrador_propietario_id, self.a.pk)
        self.assertEqual(Cancha.objects.get(nombre="Nueva cancha").administrador_propietario_id, self.a.pk)

    def test_programacion_rechaza_recursos_ajenos(self):
        self.client.force_login(self.b)
        self.client.post(reverse("configurar_partido", args=[self.partido.pk]), {"fecha":date.today().isoformat(), "hora":"16:00", "arbitro":self.arbitro.pk, "cancha":self.cancha.pk})
        self.partido.refresh_from_db()
        self.assertIsNone(self.partido.arbitro_id)
        self.assertIsNone(self.partido.cancha_id)
        self.assertEqual(self.partido.hora, time(15,0))


class PruebasGestionUsuarios(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="gestion_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="gestion_b", is_staff=True, is_superuser=True)
        cls.libre = User.objects.create_user(username="gestion_libre")
        PerfilUsuario.objects.create(usuario=cls.libre)
        cls.ajeno = User.objects.create_user(username="gestion_ajeno")
        PerfilUsuario.objects.create(usuario=cls.ajeno, administrador_propietario=cls.b)
        Equipo.objects.create(nombre="Equipo privado B", delegado="Prueba", administrador_propietario=cls.b)

    def test_asociar_libre(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.post(reverse("asociar_delegado"), {"username":self.libre.username}).status_code, 302)
        self.assertEqual(PerfilUsuario.objects.get(usuario=self.libre).administrador_propietario_id, self.a.pk)

    def test_no_transferir_ajeno(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.post(reverse("asociar_delegado"), {"username":self.ajeno.username}).status_code, 404)
        self.assertEqual(PerfilUsuario.objects.get(usuario=self.ajeno).administrador_propietario_id, self.b.pk)

    def test_panel_aislado(self):
        self.client.force_login(self.a)
        r = self.client.get(reverse("admin_panel"))
        self.assertEqual(r.context["total_equipos"], 0)
        self.assertNotContains(r, self.ajeno.username)

    def test_delegado_no_asocia(self):
        self.client.force_login(self.libre)
        self.client.post(reverse("asociar_delegado"), {"username":self.ajeno.username})
        self.assertEqual(PerfilUsuario.objects.get(usuario=self.ajeno).administrador_propietario_id, self.b.pk)

    def test_no_asociar_propietario(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.post(reverse("asociar_delegado"), {"username":self.b.username}).status_code, 404)


class PruebasPermisosAdministrativos(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="permisos_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="permisos_b", is_staff=True, is_superuser=True)
        cls.hans = User.objects.create_user(username="permisos_hans")
        cls.otro = User.objects.create_user(username="permisos_otro")
        cls.ajeno = User.objects.create_user(username="permisos_ajeno")
        for cuenta, propietario in ((cls.hans, cls.a), (cls.otro, cls.a), (cls.ajeno, cls.b)):
            PerfilUsuario.objects.create(usuario=cuenta, administrador_propietario=propietario)

    def cambiar(self, actor, cuenta, accion):
        self.client.force_login(actor)
        return self.client.post(reverse("gestionar_permiso_administrador", args=[cuenta.pk]), {"accion": accion})

    def test_ascenso_propietario(self):
        self.assertEqual(self.cambiar(self.a, self.hans, "ascender").status_code, 302)
        self.hans.refresh_from_db()
        self.assertTrue(self.hans.is_staff)
        self.assertFalse(self.hans.is_superuser)
        self.assertEqual(self.hans.perfil.rol, "administrador")
        self.assertEqual(self.hans.perfil.administrador_propietario_id, self.a.pk)

    def test_asociado_asciende_y_revoca(self):
        self.cambiar(self.a, self.hans, "ascender")
        self.assertEqual(self.cambiar(self.hans, self.otro, "ascender").status_code, 302)
        self.assertEqual(self.cambiar(self.hans, self.otro, "revocar").status_code, 302)
        self.otro.refresh_from_db()
        self.assertFalse(self.otro.is_staff)
        self.assertEqual(self.otro.perfil.rol, "delegado")

    def test_no_revoca_ascendido_por_otro(self):
        self.cambiar(self.a, self.hans, "ascender")
        self.cambiar(self.a, self.otro, "ascender")
        self.assertEqual(self.cambiar(self.hans, self.otro, "revocar").status_code, 404)

    def test_propietario_revoca_cualquier_asociado(self):
        self.cambiar(self.a, self.hans, "ascender")
        self.cambiar(self.hans, self.otro, "ascender")
        self.assertEqual(self.cambiar(self.a, self.otro, "revocar").status_code, 302)

    def test_no_revocar_propietario(self):
        self.cambiar(self.a, self.hans, "ascender")
        self.assertEqual(self.cambiar(self.hans, self.a, "revocar").status_code, 404)

    def test_no_ascender_ajeno(self):
        self.assertEqual(self.cambiar(self.a, self.ajeno, "ascender").status_code, 404)

    def test_delegado_no_asciende(self):
        self.cambiar(self.hans, self.otro, "ascender")
        self.otro.refresh_from_db()
        self.assertFalse(self.otro.is_staff)

    def test_auditoria_ascenso(self):
        self.cambiar(self.a, self.hans, "ascender")
        self.assertTrue(HistorialActividad.objects.filter(administrador_propietario=self.a, usuario=self.a, accion="Ascender administrador", detalle=f"usuario_id={self.hans.pk}").exists())


class PruebasAuditoriaPropietario(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = User.objects.create_user(username="auditoria_a", is_staff=True, is_superuser=True)
        cls.b = User.objects.create_user(username="auditoria_b", is_staff=True, is_superuser=True)
        cls.asociado = User.objects.create_user(username="auditoria_asociado", is_staff=True)
        PerfilUsuario.objects.create(usuario=cls.asociado, administrador_propietario=cls.a, rol="administrador")
        cls.libre = User.objects.create_user(username="auditoria_libre")
        PerfilUsuario.objects.create(usuario=cls.libre)
        for propietario, modulo in ((cls.a, "Modulo A"), (cls.b, "Modulo B"), (None, "Sin propietario")):
            HistorialActividad.objects.create(administrador_propietario=propietario, usuario=propietario, nombre_usuario="prueba", rol="Administrador", modulo=modulo, accion=modulo, detalle=modulo)

    def test_historial_propietario(self):
        self.client.force_login(self.a)
        r = self.client.get(reverse("historial_actividad"))
        self.assertEqual([x.modulo for x in r.context["historial"]], ["Modulo A"])
        self.assertEqual(list(r.context["modulos_historial"]), ["Modulo A"])
        self.assertEqual(list(r.context["acciones_historial"]), ["Modulo A"])

    def test_historial_asociado(self):
        self.client.force_login(self.asociado)
        r = self.client.get(reverse("historial_actividad"))
        self.assertEqual([x.modulo for x in r.context["historial"]], ["Modulo A"])

    def test_busqueda_no_revela_ajenos(self):
        self.client.force_login(self.a)
        r = self.client.get(reverse("historial_actividad"), {"q": "Modulo B"})
        self.assertEqual(len(r.context["historial"]), 0)

    def test_asociacion_registra_actor_y_propietario(self):
        self.client.force_login(self.asociado)
        self.client.post(reverse("asociar_delegado"), {"username": self.libre.username})
        self.assertTrue(HistorialActividad.objects.filter(administrador_propietario=self.a, usuario=self.asociado, accion="Asociar delegado", detalle=f"usuario_id={self.libre.pk}", fecha__isnull=False).exists())

    def test_asociacion_repetida_no_duplica_historial(self):
        self.client.force_login(self.a)
        for _ in range(2):
            self.client.post(reverse("asociar_delegado"), {"username": self.libre.username})
        self.assertEqual(HistorialActividad.objects.filter(administrador_propietario=self.a, accion="Asociar delegado", detalle=f"usuario_id={self.libre.pk}").count(), 1)


class PruebasCierreDjangoAdmin(TestCase):
    def test_admin_global_no_disponible_para_propietario(self):
        usuario = User.objects.create_superuser(username="propietario_cierre", password="Prueba12345")
        self.client.force_login(usuario)
        self.assertEqual(self.client.get("/admin/").status_code, 404)
        self.assertEqual(self.client.get("/admin/auth/user/").status_code, 404)

    def test_admin_global_no_disponible_para_staff(self):
        usuario = User.objects.create_user(username="staff_cierre", password="Prueba12345", is_staff=True)
        self.client.force_login(usuario)
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    def test_admin_global_no_disponible_anonimo(self):
        self.assertEqual(self.client.get("/admin/").status_code, 404)


class PruebasSeguridadFinal(TestCase):
    @classmethod
    def setUpTestData(cls):
        from .models import Reclamacion, EvidenciaReclamacion
        cls.a = User.objects.create_superuser(username="seguridad_a", password="Prueba12345")
        cls.b = User.objects.create_superuser(username="seguridad_b", password="Prueba12345")
        cls.d = User.objects.create_user(username="seguridad_delegado")
        PerfilUsuario.objects.create(usuario=cls.d, administrador_propietario=cls.b)
        cls.c = Campeonato.objects.create(administrador_propietario=cls.b, nombre="Torneo ajeno", tipo="liga", cantidad_equipos=2, fecha_inicio=date.today(), fecha_termino=date.today()+timedelta(days=30))
        cls.r = Reclamacion.objects.create(administrador_propietario=cls.b, usuario=cls.d, titulo="Reclamo ajeno", descripcion="Detalle")
        cls.e = EvidenciaReclamacion.objects.create(reclamacion=cls.r, nombre="prueba.pdf", contenido=b"%PDF-", tipo="application/pdf")

    def test_inicio_aislado(self):
        self.client.force_login(self.a)
        r = self.client.get(reverse("indexadmin"))
        self.assertEqual(r.context["total_campeonatos"], 0)

    def test_ranking_privado_aislado(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(reverse("rankings_privados")).json()["campeonatos"], [])
        self.assertEqual(self.client.get(reverse("rankings_publicos"), {"campeonato": self.c.pk}).status_code, 200)

    def test_reclamo_ajeno(self):
        self.client.force_login(self.a)
        self.assertNotContains(self.client.get(reverse("reclamaciones")), "Reclamo ajeno")
        self.assertEqual(self.client.post(reverse("resolver_reclamacion", args=[self.r.pk]), {"estado":"aceptada", "respuesta":"Prueba"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("eliminar_reclamacion", args=[self.r.pk])).status_code, 404)

    def test_evidencia_ajena(self):
        self.client.force_login(self.a)
        self.assertEqual(self.client.get(reverse("descargar_evidencia", args=[self.e.pk])).status_code, 404)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(reverse("descargar_evidencia", args=[self.e.pk])).status_code, 200)

    def test_reclamo_nuevo_propietario(self):
        from .models import Reclamacion
        self.client.force_login(self.d)
        self.client.post(reverse("reclamaciones"), {"titulo":"Nuevo", "descripcion":"Detalle"})
        self.assertTrue(Reclamacion.objects.filter(titulo="Nuevo", administrador_propietario=self.b).exists())


class PruebasControlCuentas(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("owner15", password="Prueba15Segura")
        self.target = User.objects.create_user("target15", password="Prueba15Segura")
        self.perfil = PerfilUsuario.objects.create(usuario=self.target, administrador_propietario=self.owner)
        self.url = reverse("controlar_cuenta", args=[self.target.pk])
        self.client.force_login(self.owner)

    def suspender(self):
        return self.client.post(self.url, {"accion":"suspender", "motivo":"Prueba", "dias":"7"})

    def test_suspender_y_bloquear(self):
        self.assertEqual(self.suspender().status_code, 302)
        self.perfil.refresh_from_db()
        self.assertTrue(self.perfil.suspendido)
        self.client.force_login(self.target)
        self.assertEqual(self.client.get(reverse("index")).status_code, 403)

    def test_login_suspendido(self):
        self.suspender()
        self.client.logout()
        self.assertEqual(self.client.post(reverse("login"), {"username":"target15", "password":"Prueba15Segura"}).status_code, 403)

    def test_vencimiento(self):
        self.suspender()
        PerfilUsuario.objects.filter(pk=self.perfil.pk).update(suspendido_hasta=timezone.now()-timedelta(seconds=1))
        self.client.logout()
        self.assertEqual(self.client.post(reverse("login"), {"username":"target15", "password":"Prueba15Segura"}).status_code, 302)

    def test_levantar(self):
        self.suspender()
        self.client.post(self.url, {"accion":"levantar"})
        self.perfil.refresh_from_db()
        self.assertFalse(self.perfil.suspendido)

    def test_otro_propietario(self):
        otro = User.objects.create_superuser("otro15", password="Prueba15Segura")
        self.client.force_login(otro)
        self.assertEqual(self.suspender().status_code, 404)

    def test_asociado_no_puede_suspender(self):
        asociado = User.objects.create_user("asociado15", is_staff=True)
        PerfilUsuario.objects.create(usuario=asociado, administrador_propietario=self.owner, rol="administrador")
        self.client.force_login(asociado)
        self.assertEqual(self.suspender().status_code, 404)

    def test_eliminar_conserva_equipo(self):
        equipo = Equipo.objects.create(nombre="Equipo15", delegado="Target", usuario_delegado=self.target, administrador_propietario=self.owner)
        self.client.post(self.url, {"accion":"eliminar", "confirmar":"si", "password":"Prueba15Segura"})
        self.assertFalse(User.objects.filter(pk=self.target.pk).exists())
        equipo.refresh_from_db()
        self.assertIsNone(equipo.usuario_delegado_id)

    def test_eliminar_sin_confirmar(self):
        self.client.post(self.url, {"accion":"eliminar"})
        self.assertTrue(User.objects.filter(pk=self.target.pk).exists())
