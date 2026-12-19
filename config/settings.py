"""
BIC Poruke – community messaging.

All secrets and deployment-specific values come from environment variables.
Locally they are read from a `.env` file (see `.env.example`).
"""
import os
import sys
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = env_bool("DEBUG", False)
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"

PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
CSRF_TRUSTED_ORIGINS = [f"https://{h}" for h in ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1")]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "poruke",
    # Add-ons (see SEPARATION.md): users & access, and donations / people / donor portal
    "pristup",
    "donacije",
    "kalendar",     # community calendar: events and the people assigned to them
    "sigurnost",    # security: nightly backups to Google Drive, sign-in lockout, two-step sign-in, alerts
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "poruke.middleware.DefaultLanguageMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "sigurnost.middleware.TwoFactorMiddleware",
    "pristup.middleware.ModuleAccessMiddleware",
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
                "poruke.context_processors.app",
                "pristup.context_processors.access",
                "donacije.context_processors.badges",
                "sigurnost.context_processors.warnings",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

# Bosnian first (like BIC Mekteb); everyone can switch to English.
LANGUAGE_CODE = "bs"
LANGUAGES = [("bs", "Bosanski"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
TIME_ZONE = "America/Chicago"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not (DEBUG or TESTING)
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
# Username/password check that refuses while a username is locked after wrong passwords (sigurnost)
AUTHENTICATION_BACKENDS = ["sigurnost.backends.LockoutBackend"]
# Two-step sign-in (6-digit code from a phone app) for administrators. Off for now; set
# SIGURNOST_REQUIRE_2FA=1 on Render to turn it on (README → Security and backups).
SIGURNOST_REQUIRE_2FA = env_bool("SIGURNOST_REQUIRE_2FA", False)
LOGIN_REDIRECT_URL = "lists"
LOGOUT_REDIRECT_URL = "login"

DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024

if not DEBUG and not TESTING:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", True)
    SECURE_REDIRECT_EXEMPT = [r"^healthz$"]

# --- SMS / Twilio --------------------------------------------------------------
# "console" simulates sending (nothing leaves the app); "twilio" sends for real.
SMS_BACKEND = os.environ.get("SMS_BACKEND", "console").strip().lower()
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_MESSAGING_SERVICE_SID = os.environ.get("TWILIO_MESSAGING_SERVICE_SID", "")
# Skip the Twilio signature check (only for local testing with tools like ngrok).
TWILIO_SKIP_SIGNATURE = env_bool("TWILIO_SKIP_SIGNATURE", False)

ORG_NAME = os.environ.get("ORG_NAME", "BIC")
ORG_FULL_NAME = os.environ.get("ORG_FULL_NAME", "Bosnian Islamic Center")
ORG_CONTACT_EMAIL = os.environ.get("ORG_CONTACT_EMAIL", "admin@bicstl.com")
ORG_CONTACT_PHONE = os.environ.get("ORG_CONTACT_PHONE", "")
APP_NAME = os.environ.get("APP_NAME", "BIC Portal")

# --- Email (tax statements as PDF) -----------------------------------------------
# Any SMTP account works: Google Workspace (smtp.gmail.com, port 587, an app password),
# Microsoft 365 (smtp.office365.com), or a sending service such as SendGrid, Postmark or Resend.
# Without EMAIL_HOST nothing is sent; the Email button then opens the email program instead.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "").strip()
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "").strip()
if "gmail" in EMAIL_HOST or "google" in EMAIL_HOST:
    EMAIL_HOST_PASSWORD = EMAIL_HOST_PASSWORD.replace(" ", "")      # Google shows app passwords as "abcd efgh ijkl mnop"
EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", EMAIL_PORT == 465)
EMAIL_USE_TLS = False if EMAIL_USE_SSL else env_bool("EMAIL_USE_TLS", True)
EMAIL_TIMEOUT = 30
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "") or EMAIL_HOST_USER or "webmaster@localhost"
EMAIL_READY = bool(EMAIL_HOST)
# The name the site gives the mail server when it connects (EHLO). Some servers (Gmail) hang up on
# odd machine names, so use the site's own name.
EMAIL_LOCAL_HOSTNAME = os.environ.get("EMAIL_LOCAL_HOSTNAME", "") or (
    PUBLIC_BASE_URL.split("//")[-1].split("/")[0].split(":")[0]) or "localhost"
# "Email all" tax statements: how many a minute (Google Workspace allows about 2,000 a day).
EMAIL_RATE_PER_MINUTE = float(os.environ.get("EMAIL_RATE_PER_MINUTE", "30"))
if not EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Messages per second the sender may hand to Twilio.
SEND_RATE_PER_SECOND = float(os.environ.get("SEND_RATE_PER_SECOND", "3"))
# 1 = send big messages during the request instead of in a background thread (tests use this)
SEND_INLINE = TESTING or os.environ.get("SEND_INLINE", "0") == "1"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}
