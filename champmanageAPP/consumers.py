from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.db import database_sync_to_async
from django.contrib.auth import get_user_model
from .permisos import partidos_permitidos


class PartidoConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.partido_id = self.scope["url_route"]["kwargs"]["partido_id"]
        self.grupo = f"partido_{self.partido_id}"
        usuario = self.scope["user"]
        if not usuario.is_authenticated:
            await self.close(code=4401)
            return
        if not await self.verificar_acceso(usuario):
            await self.close(code=4403)
            return
        await self.channel_layer.group_add(self.grupo, self.channel_name)
        await self.accept()
        await self.send_json({"tipo": "conexion", "mensaje": "Conectado a las notificaciones del partido."})

    async def disconnect(self, close_code):
        if hasattr(self, "grupo"):
            await self.channel_layer.group_discard(self.grupo, self.channel_name)

    @database_sync_to_async
    def verificar_acceso(self, usuario):
        actual = get_user_model().objects.filter(pk=usuario.pk, is_active=True).first()
        return bool(actual and partidos_permitidos(actual).filter(pk=self.partido_id).exists())

    async def partido_actualizado(self, event):
        if not await self.verificar_acceso(self.scope["user"]):
            await self.channel_layer.group_discard(self.grupo, self.channel_name)
            await self.close(code=4403)
            return
        await self.send_json(event["data"])
