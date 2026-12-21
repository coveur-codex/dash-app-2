import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.environ.get("DASH_SECRET_KEY", "")
DEBUG = os.environ.get("DASH_DEBUG") == "1"
ALLOWED_HOSTS = os.environ.get("DASH_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
CSRF_TRUSTED_ORIGINS = list(filter(None, os.environ.get("DASH_CSRF_ORIGINS", "").split(",")))
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.environ.get("DASH_HTTPS") == "1"
if SESSION_COOKIE_SECURE:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "procrastinate.contrib.django",
    "library",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "dash2.urls"
WSGI_APPLICATION = "dash2.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql",
    "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
    "PORT": os.environ.get("DB_PORT", "5432"),
    "NAME": os.environ.get("DB_NAME", "dash2"),
    "USER": os.environ.get("DB_USER", "dash2_app"),
    "PASSWORD": os.environ.get("DB_PASSWORD", ""),
    "OPTIONS": {"connect_timeout": 5, "sslmode": os.environ.get("DB_SSLMODE", "prefer")},
}}
PROCRASTINATE_IMPORT_PATHS = ["library.tasks"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "de"
TIME_ZONE = "Europe/Berlin"
USE_TZ = True
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/anmelden/"
LOGIN_URL = "/anmelden/"
STATIC_URL = "/static/"
STATIC_ROOT = Path(os.environ.get("STATIC_ROOT", BASE_DIR / "staticfiles"))
VIDEOS_ROOT = Path(os.environ.get("VIDEOS_ROOT", BASE_DIR / ".media"))
PREVIEWS_ROOT = Path(os.environ.get("PREVIEWS_ROOT", BASE_DIR / ".previews"))
OMNI_STAGE_ROOT = os.environ.get("OMNI_STAGE_ROOT")
SECURE_CONTENT_TYPE_NOSNIFF = True
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{validator}"}
    for validator in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]

UPLOADS_ROOT = Path(os.environ["UPLOADS_ROOT"]) if os.environ.get("UPLOADS_ROOT") else None
UPLOAD_SUBDIR = os.environ.get("UPLOAD_SUBDIR", "_uploads")
