from django.contrib.auth import logout
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from .permisos import suspension_activa

@never_cache
def aviso_suspension(request, perfil):
    return render(request, "cuenta_suspendida.html", {"suspension": perfil}, status=403)

class SuspensionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        perfil = suspension_activa(request.user)
        if perfil:
            logout(request)
            return aviso_suspension(request, perfil)
        return self.get_response(request)
