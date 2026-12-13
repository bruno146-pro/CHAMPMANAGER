import os

os.environ.setdefault(
    "DJANGO_SECRET_KEY",
    "clave-exclusiva-para-pruebas-locales"
)

from .settings import *

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher"
]

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}

ALLOWED_HOSTS = ["testserver", "localhost"]