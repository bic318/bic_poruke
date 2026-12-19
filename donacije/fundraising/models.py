"""Fundraising campaign (public page /fundraising). Only settings, the starting-amount history and
donor display wishes live here: the donations themselves are always read from donacije."""
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class FundraisingCampaign(models.Model):
    """One row (pk=1): the campaign shown on /fundraising."""

    CURRENCIES = [("USD", "USD ($)"), ("EUR", "EUR (€)"), ("BAM", "BAM (KM)")]
    ALERT_KINDS = ["p25", "p50", "p75", "reached", "exceeded", "ending"]

    enabled = models.BooleanField(_("Public page on"), default=False)
    name = models.CharField(_("Campaign name"), max_length=160, default="Nova faza izgradnje džamije")
    description = models.TextField(_("Campaign description"), blank=True)
    headline = models.CharField(_("Main headline"), max_length=160, default="Zajedno gradimo našu budućnost")
    subtitle = models.CharField(_("Subtitle"), max_length=200, blank=True, default="Pratite napredak naše donatorske akcije.")
    start_date = models.DateField(_("Start date"), null=True, blank=True)
    end_date = models.DateField(_("End date"), null=True, blank=True)
    goal = models.DecimalField(_("Fundraising goal"), max_digits=12, decimal_places=2, default=Decimal("0"),
                               validators=[MinValueValidator(Decimal("0"))])
    funds = models.ManyToManyField("donacije.Fund", blank=True, related_name="+", verbose_name=_("Funds counted"))

    # the amount collected before the campaign; every change is kept in FundraisingStart
    start_amount = models.DecimalField(_("Starting amount"), max_digits=12, decimal_places=2, default=Decimal("0"))
    start_amount_date = models.DateField(_("Date of the starting balance"), null=True, blank=True)
    start_amount_note = models.CharField(_("Description"), max_length=200, blank=True)

    # what the public page shows
    show_top = models.BooleanField(_("Show top donors"), default=True)
    show_latest = models.BooleanField(_("Show latest donations"), default=True)
    show_ranks = models.BooleanField(_("Show donor ranking numbers"), default=True)
    show_amounts = models.BooleanField(_("Show donation amounts"), default=True)
    show_dates = models.BooleanField(_("Show campaign dates"), default=True)
    show_goal = models.BooleanField(_("Show the goal and progress bar"), default=True)
    anonymous_name = models.CharField(_("Name shown for anonymous donors"), max_length=60, default="Anonimni donator")
    top_count = models.PositiveSmallIntegerField(_("Number of top donors"), default=20,
                                                 validators=[MinValueValidator(1), MaxValueValidator(100)])
    latest_count = models.PositiveSmallIntegerField(_("Number of latest donations"), default=20,
                                                    validators=[MinValueValidator(1), MaxValueValidator(100)])
    currency = models.CharField(_("Currency"), max_length=3, choices=CURRENCIES, default="USD")

    # texts to the security alert phones
    alert_p25 = models.BooleanField(_("25% of the goal"), default=True)
    alert_p50 = models.BooleanField(_("50% of the goal"), default=True)
    alert_p75 = models.BooleanField(_("75% of the goal"), default=True)
    alert_reached = models.BooleanField(_("Goal reached"), default=True)
    alert_exceeded = models.BooleanField(_("Goal exceeded"), default=False)
    alert_ending = models.BooleanField(_("End date is near"), default=True)
    alert_ending_days = models.PositiveSmallIntegerField(_("Days before the end date"), default=7,
                                                         validators=[MinValueValidator(1), MaxValueValidator(90)])
    alerts_sent = models.JSONField(default=dict, blank=True, editable=False)    # {"p25": "<goal>|<end>", ...}

    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        app_label = "donacije"
        verbose_name = _("Fundraising campaign")

    def __str__(self):
        return self.name

    @classmethod
    def get(cls):
        obj, _c = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def ended(self):
        return bool(self.end_date and timezone.localdate() > self.end_date)

    @property
    def not_started(self):
        return bool(self.start_date and timezone.localdate() < self.start_date)

    def days_left(self, today=None):
        if not self.end_date:
            return None
        return (self.end_date - (today or timezone.localdate())).days


class FundraisingStart(models.Model):
    """History of the starting amount: who changed it, when, from what to what, and why."""

    campaign = models.ForeignKey(FundraisingCampaign, on_delete=models.CASCADE, related_name="adjustments")
    old_amount = models.DecimalField(max_digits=12, decimal_places=2)
    new_amount = models.DecimalField(_("Starting amount"), max_digits=12, decimal_places=2)
    balance_date = models.DateField(_("Date of the starting balance"), null=True, blank=True)
    note = models.CharField(_("Description"), max_length=200, blank=True)
    reason = models.CharField(_("Reason for the change"), max_length=300)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = "donacije"
        ordering = ["-at"]

    @property
    def change(self):
        return self.new_amount - self.old_amount


class FundraisingDonor(models.Model):
    """How one household wants to appear on the public page. Without a row: by its household name."""

    household = models.OneToOneField("donacije.Household", on_delete=models.CASCADE, related_name="fundraising_pref")
    hide_name = models.BooleanField(_("Show as anonymous"), default=False)
    hide_amount = models.BooleanField(_("Hide amounts"), default=False)
    public_name = models.CharField(_("Public name"), max_length=80, blank=True,
                                   help_text=_("Leave empty to use the household name."))
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        app_label = "donacije"

    @property
    def is_default(self):
        return not (self.hide_name or self.hide_amount or self.public_name.strip())
