from django.apps import AppConfig


class DonacijeConfig(AppConfig):
    """Donations, members, people and the donor portal (built on top of Poruke)."""

    name = "donacije"
    verbose_name = "Donacije / Donations"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from poruke import hooks

        from .fundraising import jobs as fundraising_jobs
        from .services import autolists, mailer

        hooks.list_filters.append(autolists.visible_lists)
        hooks.background_jobs.append(mailer.process_batches)
        hooks.background_jobs.append(fundraising_jobs.check_alerts)      # fundraising text alerts
