from django.apps import AppConfig


class PristupConfig(AppConfig):
    """Users and access: which module (and which part of it) each user may open."""

    name = "pristup"
    verbose_name = "Pristup / Access"
    default_auto_field = "django.db.models.BigAutoField"
