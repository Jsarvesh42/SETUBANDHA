import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from django.contrib.messages import constants as message_constants

BASE_DIR = Path(__file__).resolve().parent.parent
_IS_TESTING = "test" in sys.argv
IS_TESTING = _IS_TESTING


def _load_dotenv(path):
    """Load simple KEY=VALUE pairs from .env without overriding existing environment variables."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY",
    "dev-insecure-setubandha-iks-change-me-in-production",
)

DEBUG = os.environ.get("DJANGO_DEBUG", "True").lower() in ("1", "true", "yes")

ALLOWED_HOSTS = [
    h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()
]
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
if RENDER_EXTERNAL_HOSTNAME and RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)

SITE_URL = os.environ.get(
    "SITE_URL",
    f"https://{RENDER_EXTERNAL_HOSTNAME}" if RENDER_EXTERNAL_HOSTNAME else "http://127.0.0.1:8000",
).rstrip("/")

_raw_csrf_origins = [
    o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]
_auto_csrf_origins = []
for _host in ALLOWED_HOSTS:
    if _host in ("*", ""):
        continue
    _clean_host = _host.lstrip(".")
    for _scheme in ("http", "https"):
        _auto_csrf_origins.append(f"{_scheme}://{_clean_host}")
        if DEBUG or _clean_host in ("localhost", "127.0.0.1"):
            _auto_csrf_origins.append(f"{_scheme}://{_clean_host}:8000")

CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(_raw_csrf_origins + _auto_csrf_origins))

# Support reverse proxies (Nginx, Caddy, Docker, Render, Railway, Cloudflare, etc.)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_COOKIE_AGE", "1800"))  # 30-min inactivity auto-logout
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_FAILURE_VIEW = "accounts.views.csrf_failure_view"

MESSAGE_TAGS = {
    message_constants.DEBUG: "secondary",
    message_constants.INFO: "info",
    message_constants.SUCCESS: "success",
    message_constants.WARNING: "warning",
    message_constants.ERROR: "danger",
}

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "reviews",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "accounts.middleware.RoleLinkGuardMiddleware",
    "accounts.middleware.ForcePasswordSetupMiddleware",
    "accounts.middleware.NoStoreHTMLMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context_processors.admin_invite_links",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

def _parse_database_url(raw_url):
    """Parse a Postgres DATABASE_URL (e.g. NeonDB / Render) into a Django DATABASES config dict."""
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in ("postgres", "postgresql", "postgresql+psycopg"):
        raise ValueError(f"Unsupported DATABASE_URL scheme: {parsed.scheme!r}")

    options = {}
    for key, values in parse_qs(parsed.query, keep_blank_values=False).items():
        if values:
            options[key] = values[-1]

    host = parsed.hostname or ""
    if "sslmode" not in options and host not in ("", "localhost", "127.0.0.1", "db"):
        options["sslmode"] = "require"

    cfg = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": host,
        "PORT": str(parsed.port or 5432),
        "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "600")),
        "CONN_HEALTH_CHECKS": True,
    }
    if options:
        cfg["OPTIONS"] = options
    return cfg


_database_url = os.environ.get("DATABASE_URL", "").strip()
if _database_url and not _IS_TESTING:
    DATABASES = {"default": _parse_database_url(_database_url)}
elif os.environ.get("POSTGRES_DB") and not _IS_TESTING:
    _pg_options = {}
    if os.environ.get("POSTGRES_SSLMODE"):
        _pg_options["sslmode"] = os.environ["POSTGRES_SSLMODE"].strip()
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.environ.get("POSTGRES_USER", "setubandha"),
            "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "setubandha"),
            "HOST": os.environ.get("POSTGRES_HOST", "db"),
            "PORT": os.environ.get("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": int(os.environ.get("DB_CONN_MAX_AGE", "600")),
            "CONN_HEALTH_CHECKS": True,
            **({"OPTIONS": _pg_options} if _pg_options else {}),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "accounts.backends.EnrollmentOrEmailBackend",
    "django.contrib.auth.backends.ModelBackend",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = (
    Path(os.environ["DJANGO_MEDIA_ROOT"])
    if os.environ.get("DJANGO_MEDIA_ROOT", "").strip()
    else (BASE_DIR / "media")
)

# S3-compatible persistent media storage (Neon Object Storage, Cloudflare R2, AWS S3)
_s3_endpoint = (
    os.environ.get("AWS_S3_ENDPOINT_URL", "").strip()
    or os.environ.get("AWS_ENDPOINT_URL_S3", "").strip()
    or None
)
_s3_region = (
    os.environ.get("AWS_S3_REGION_NAME", "").strip()
    or os.environ.get("AWS_REGION", "").strip()
    or "auto"
)
_s3_bucket = os.environ.get("AWS_STORAGE_BUCKET_NAME", "").strip() or (
    "setubandha-media" if _s3_endpoint and os.environ.get("AWS_ACCESS_KEY_ID") else ""
)
_staticfiles_backend = (
    "django.contrib.staticfiles.storage.StaticFilesStorage"
    if DEBUG
    else "whitenoise.storage.CompressedStaticFilesStorage"
)

if _s3_bucket and not _IS_TESTING:
    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {
                "bucket_name": _s3_bucket,
                "access_key": os.environ.get("AWS_ACCESS_KEY_ID", "").strip(),
                "secret_key": os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip(),
                "endpoint_url": _s3_endpoint,
                "region_name": _s3_region,
                "signature_version": os.environ.get("AWS_S3_SIGNATURE_VERSION", "s3v4").strip(),
                "addressing_style": os.environ.get("AWS_S3_ADDRESSING_STYLE", "path").strip(),
                "default_acl": None,
                "file_overwrite": False,
                "querystring_auth": True,
            },
        },
        "staticfiles": {
            "BACKEND": _staticfiles_backend,
        },
    }
elif not DEBUG:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": _staticfiles_backend,
        },
    }

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "reviews:dashboard"

X_FRAME_OPTIONS = "SAMEORIGIN"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Secret invite token for Faculty / Reviewer self-registration URL
TEACHER_INVITE_TOKEN = os.environ.get("TEACHER_INVITE_TOKEN", "").strip()
# Secret invite token for Teaching Assistant (TA) self-registration URL
TA_INVITE_TOKEN = os.environ.get("TA_INVITE_TOKEN", "").strip()

# Email Configuration:
# 1. Brevo Transactional API over HTTPS (recommended for Render Free tier — 300 emails/day free)
# 2. HTTPS Webhook (Google Apps Script — also reused for Google Drive archiving)
# 3. SMTP (Gmail / custom SMTP for local dev or paid hosts)
# 4. Console output locally if none is configured
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Setubandha Journal <noreply@sanskrit.ac.in>")
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "20"))
EMAIL_SEND_UPLOAD_CONFIRMATIONS = os.environ.get("EMAIL_SEND_UPLOAD_CONFIRMATIONS", "False").lower() in ("1", "true", "yes")
EMAIL_SEND_COMMENT_UPDATE_EMAILS = os.environ.get("EMAIL_SEND_COMMENT_UPDATE_EMAILS", "False").lower() in ("1", "true", "yes")
BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
BREVO_API_URL = os.environ.get("BREVO_API_URL", "https://api.brevo.com/v3/smtp/email").strip()
BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
EMAIL_WEBHOOK_URL = os.environ.get("EMAIL_WEBHOOK_URL", "").strip()
EMAIL_WEBHOOK_SECRET = os.environ.get("EMAIL_WEBHOOK_SECRET", "").strip()
# Google Drive Archive Webhook (reuses the same Google Apps Script URL/Secret by default)
DRIVE_WEBHOOK_URL = os.environ.get("DRIVE_WEBHOOK_URL", "").strip() or EMAIL_WEBHOOK_URL
DRIVE_WEBHOOK_SECRET = os.environ.get("DRIVE_WEBHOOK_SECRET", "").strip() or EMAIL_WEBHOOK_SECRET
DRIVE_ARCHIVE_ROOT_FOLDER = os.environ.get("DRIVE_ARCHIVE_ROOT_FOLDER", "Setubandha Approved Papers").strip()
EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()

if BREVO_API_KEY and not _IS_TESTING:
    EMAIL_BACKEND = "accounts.email_backends.BrevoEmailBackend"
elif EMAIL_WEBHOOK_URL and not _IS_TESTING:
    EMAIL_BACKEND = "accounts.email_backends.WebhookEmailBackend"
elif EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True").lower() in ("1", "true", "yes")
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
