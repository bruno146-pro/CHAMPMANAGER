
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.db import database_sync_to_async

from .models import Partido


class PartidoConsumer(AsyncJsonWebsocketConsumer):

    async def connect(self):
        self.partido_id = self.scope["url_route"]["kwargs"]["partido_id"]
        self.grupo = f"partido_{self.partido_id}"

        usuario = self.scope["user"]

        print("\n========== DIAGNOSTICO WEBSOCKET ==========")
        print("Partido ID:", self.partido_id)
        print("Usuario:", usuario)
        print("Autenticado:", usuario.is_authenticated)
        print("Es administrador:", usuario.is_staff)

        if not usuario.is_authenticated:
            print("RECHAZADO: usuario no autenticado")
            await self.close(code=4401)
            return

        partido = await self.verificar_acceso(usuario)

        print("Partido encontrado:", partido["existe"])
        print("Delegado local:", partido["delegado_local"])
        print("Delegado visitante:", partido["delegado_visitante"])
        print("Tiene permiso:", partido["permiso"])

        if not partido["permiso"]:
            print("RECHAZADO: usuario sin permisos")
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(
            self.grupo,
            self.channel_name
        )

        await self.accept()

        print("CONECTADO CORRECTAMENTE")
        print("Grupo:", self.grupo)
        print("===========================================\n")

        await self.send_json({
            "tipo": "conexion",
            "mensaje": "Conectado a las notificaciones del partido."
        })

    async def disconnect(self, close_code):
        if hasattr(self, "grupo"):
            await self.channel_layer.group_discard(
                self.grupo,
                self.channel_name
            )

            print(
                f"WEBSOCKET DESCONECTADO | "
                f"Partido: {self.partido_id} | "
                f"Código: {close_code}"
            )

    @database_sync_to_async
    def verificar_acceso(self, usuario):

        partido = Partido.objects.filter(
            pk=self.partido_id
        ).select_related(
            "equipo_local__usuario_delegado",
            "equipo_visitante__usuario_delegado"
        ).first()

        if not partido:
            return {
                "existe": False,
                "delegado_local": None,
                "delegado_visitante": None,
                "permiso": False,
            }

        delegado_local = partido.equipo_local.usuario_delegado
        delegado_visitante = partido.equipo_visitante.usuario_delegado

        permiso = (
            usuario.is_staff
            or partido.equipo_local.usuario_delegado_id == usuario.id
            or partido.equipo_visitante.usuario_delegado_id == usuario.id
        )

        return {
            "existe": True,
            "delegado_local": (
                delegado_local.username if delegado_local else None
            ),
            "delegado_visitante": (
                delegado_visitante.username if delegado_visitante else None
            ),
            "permiso": permiso,
        }

    async def partido_actualizado(self, event):
        print("\n========== EVENTO RECIBIDO POR CONSUMER ==========")
        print("Partido:", self.partido_id)
        print("Datos recibidos:", event.get("data"))
        print("===============================================\n")

        await self.send_json(event["data"])
