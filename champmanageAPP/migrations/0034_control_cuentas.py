from django.db import migrations, models
from django.conf import settings
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("champmanageAPP", "0033_asignar_propietarios"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name="perfilusuario", name="suspendido_hasta", field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name="perfilusuario", name="motivo_suspension", field=models.CharField(max_length=500, blank=True, default="")),
        migrations.AlterField(model_name="solicitudcampeonato", name="usuario", field=models.ForeignKey(to=settings.AUTH_USER_MODEL, on_delete=django.db.models.deletion.SET_NULL, null=True, blank=True, related_name="solicitudes_campeonato")),
    ]
