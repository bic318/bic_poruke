from django.apps import AppConfig


class SigurnostConfig(AppConfig):
    """Security and backups: nightly encrypted backups to Google Drive, sign-in lockout,
    two-step sign-in for administrators, and text alerts for risky actions."""

    name = "sigurnost"
    verbose_name = "Sigurnost / Security"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from poruke import hooks

        from . import backup, signals

        assert signals  # imported for its receivers: failed and successful sign-ins

        hooks.background_jobs.append(backup.background_job)
