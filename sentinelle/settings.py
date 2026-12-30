"""Réglages Django de Sentinelle, configurés par l'environnement ou .env."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def env(nom: str, defaut: str = "") -> str:
    """Lit une valeur d'environnement ou de .env, sinon utilise la valeur par défaut."""
    return os.environ.get(nom, defaut).strip()


def env_bool(nom: str, defaut: bool = False) -> bool:
    return env(nom, "1" if defaut else "0").lower() in ("1", "true", "oui", "yes", "on")


def env_liste(nom: str, defaut: str) -> list[str]:
    return [x.strip() for x in env(nom, defaut).split(",") if x.strip()]


def _cle_secrete() -> str:
    """Lit DJANGO_SECRET_KEY ou en génère et conserve une si elle manque."""
    cle = env("DJANGO_SECRET_KEY")
    if cle:
        return cle
    fichier = BASE_DIR / ".cle_secrete"
    try:
        return fichier.read_text(encoding="utf-8").strip()
    except OSError:
        cle = secrets.token_urlsafe(50)
        try:
            fichier.write_text(cle, encoding="utf-8")
        except OSError:
            pass
        return cle


SECRET_KEY = _cle_secrete()
DEBUG = env_bool("DJANGO_DEBUG")
ALLOWED_HOSTS = env_liste("SENTINELLE_HOTES", "*")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    "appel",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "appel.intergiciels.EntetesSecurite",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "sentinelle.urls"
WSGI_APPLICATION = "sentinelle.wsgi.application"
ASGI_APPLICATION = "sentinelle.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --------------------------------------------------------------------------
# Base de données : SQLite par défaut (fichier SENTINELLE_BD, hors du dépôt git).
# Pour PostgreSQL plus tard (SaaS), remplacez simplement ce bloc.
# --------------------------------------------------------------------------
CHEMIN_BD = Path(env("SENTINELLE_BD", "sentinelle.db"))
if not CHEMIN_BD.is_absolute():
    CHEMIN_BD = BASE_DIR / CHEMIN_BD
try:
    CHEMIN_BD.parent.mkdir(parents=True, exist_ok=True)  # si un autre dossier est choisi
except OSError:
    pass
DATABASE_URL = env("DATABASE_URL")
if DATABASE_URL:
    import dj_database_url

    DATABASES = {
        "default": dj_database_url.parse(DATABASE_URL, conn_max_age=600),
    }
    # Altare supplies PGSSLMODE=require when its managed PostgreSQL is attached.
    if env("PGSSLMODE"):
        DATABASES["default"].setdefault("OPTIONS", {})["sslmode"] = env("PGSSLMODE")
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(CHEMIN_BD),
            "OPTIONS": {"timeout": 20},
        }
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "appel.Compte"
AUTHENTICATION_BACKENDS = ["appel.backends.ComptesPlateforme"]
# L'identifiant n'est unique que par établissement (contraintes du modèle Compte) : voulu.
SILENCED_SYSTEM_CHECKS = ["auth.W004"]
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.ScryptPasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

LANGUAGE_CODE = "fr"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "static"

# Les vocaux sont stockés séparément de la base, sur le volume persistant.
MEDIA_ROOT = Path(env("SENTINELLE_AUDIO_ROOT", str(CHEMIN_BD.parent / "vocaux")))
MEDIA_URL = "/media/"
DATA_UPLOAD_MAX_MEMORY_SIZE = None

# --------------------------------------------------------------------------
# API (Django REST Framework)
# --------------------------------------------------------------------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["appel.api.authentification.JetonSoignant"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "EXCEPTION_HANDLER": "appel.api.erreurs.gestionnaire",
    "UNAUTHENTICATED_USER": None,
}

# CORS : adresse(s) du frontend (ex. https://sentinelle.vercel.app), « * » = toutes.
_origines = env_liste("SENTINELLE_ORIGINES", "*")
CORS_ALLOW_ALL_ORIGINS = "*" in _origines
CORS_ALLOWED_ORIGINS = [o for o in _origines if o != "*"]
CORS_ALLOW_HEADERS = ["authorization", "content-type", "x-sejour"]
CORS_PREFLIGHT_MAX_AGE = 600

# Origines HTTPS autorisÃ©es Ã  soumettre des formulaires Django (admin inclus).
# Ã€ dÃ©clarer sÃ©parÃ©ment de CORS, surtout derriÃ¨re un proxy TLS.
CSRF_TRUSTED_ORIGINS = env_liste("SENTINELLE_CSRF_ORIGINES", "")

# Derrière un proxy (PythonAnywhere, Caddy) : la vraie adresse du visiteur est
# dans X-Real-IP / X-Forwarded-For (sert aux limites anti-abus).
SENTINELLE_IP_PROXY = env_bool("SENTINELLE_IP_PROXY", True)
if SENTINELLE_IP_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# En ligne (HTTPS) : SENTINELLE_HTTPS=1 → cookies sécurisés et HSTS.
# La redirection http → https est faite par l'hébergeur (« Force HTTPS » sur PythonAnywhere,
# Caddy sur le VPS). Laisser à 0 pour tester sur le réseau local en http.
if env_bool("SENTINELLE_HTTPS"):
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30

# --------------------------------------------------------------------------
# Sentinelle
# --------------------------------------------------------------------------
SENTINELLE_SESSION_JOURS = int(env("SENTINELLE_SESSION_JOURS", "0"))  # 0 = jusqu'à la déconnexion
SENTINELLE_VERSION_MOBILE = env("SENTINELLE_VERSION_MOBILE", "1.0.1")
SENTINELLE_APK_URL = env(
    "SENTINELLE_APK_URL",
    "https://github.com/chadrackmbupiokajess/Application/releases/download/Jessna_App/jstl.apk",
)
SENTINELLE_SEJOUR_JOURS = int(env("SENTINELLE_SEJOUR_JOURS", "30"))
SENTINELLE_LITS = int(env("SENTINELLE_LITS", "5"))
SENTINELLE_PRESENCE_S = int(env("SENTINELLE_PRESENCE_S", "30"))

SENTINELLE_VAPID_PUBLIC_KEY = env("SENTINELLE_VAPID_PUBLIC_KEY")
SENTINELLE_VAPID_PRIVATE_KEY = env("SENTINELLE_VAPID_PRIVATE_KEY")
SENTINELLE_VAPID_SUBJECT = env("SENTINELLE_VAPID_SUBJECT")
SENTINELLE_PUSH_ARRIERE_PLAN = env_bool("SENTINELLE_PUSH_ARRIERE_PLAN")
SENTINELLE_FCM_CREDENTIALS = env("SENTINELLE_FCM_CREDENTIALS")
SENTINELLE_FCM_CREDENTIALS_JSON = env("SENTINELLE_FCM_CREDENTIALS_JSON")

# WebSockets (Django Channels) : uniquement sur un serveur ASGI (VPS), pas sur PythonAnywhere.
SENTINELLE_WEBSOCKET = env_bool("SENTINELLE_WEBSOCKET")
_redis = env("SENTINELLE_REDIS_URL")
CHANNEL_LAYERS = {
    "default": (
        {"BACKEND": "channels_redis.core.RedisChannelLayer", "CONFIG": {"hosts": [_redis]}}
        if _redis
        else {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    )
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"sentinelle": {"handlers": ["console"], "level": "INFO"}},
}
