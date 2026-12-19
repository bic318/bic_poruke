"""Community calendar: events with details and the people assigned to them."""
from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class Event(models.Model):
    class Kind(models.TextChoices):
        COMMUNITY = "community", _("Community")
        RELIGIOUS = "religious", _("Religious")
        MEKTEB = "mekteb", _("Mekteb / school")
        YOUTH = "youth", _("Youth")
        MEETING = "meeting", _("Meeting")
        FUNERAL = "funeral", _("Funeral (dženaza)")
        FUNDRAISER = "fundraiser", _("Fundraiser")
        WEDDING = "wedding", _("Wedding (vjenčanje)")
        AKIKA = "akika", _("Akika (aqiqah)")
        DOVA = "dova", _("Dova (prayer gathering)")
        OTHER = "other", _("Other")

    COLORS = {"community": "#00763A", "religious": "#7A5C1E", "mekteb": "#2F6FB0", "youth": "#C0602A",
              "meeting": "#5B5F97", "funeral": "#4A4A4A", "fundraiser": "#B0346A",
              "wedding": "#C9407A", "akika": "#2E9C9A", "dova": "#3E7D4F", "other": "#7C8A84"}

    title = models.CharField(_("Event name"), max_length=160)
    kind = models.CharField(_("Type"), max_length=12, choices=Kind.choices, default=Kind.COMMUNITY)
    date = models.DateField(_("Date"), db_index=True)
    start_time = models.TimeField(_("Starts"), null=True, blank=True)
    end_date = models.DateField(_("Last day"), null=True, blank=True, help_text=_("Only for events that last several days."))
    end_time = models.TimeField(_("Ends"), null=True, blank=True)
    location = models.CharField(_("Place"), max_length=160, blank=True)
    details = models.TextField(_("Details"), blank=True)
    is_cancelled = models.BooleanField(_("Cancelled"), default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "start_time", "title"]

    def __str__(self):
        return f"{self.date:%m/%d/%Y} {self.title}"

    @property
    def color(self):
        return self.COLORS.get(self.kind, "#7C8A84")

    @property
    def last_day(self):
        return self.end_date if self.end_date and self.end_date > self.date else self.date


class Assignment(models.Model):
    """A person on an event: who leads it, who helps, who takes part, with their task.
    Either someone from the household records (person) or just a typed name (and phone) for anyone else;
    nobody needs a login."""

    class Role(models.TextChoices):
        LEAD = "lead", _("In charge")
        HELPER = "helper", _("Helps")
        GUEST = "guest", _("Takes part")

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="assignments")
    person = models.ForeignKey("donacije.Person", null=True, blank=True, on_delete=models.CASCADE, related_name="event_assignments")
    name = models.CharField(_("Name"), max_length=120, blank=True)
    phone = models.CharField(_("Phone"), max_length=30, blank=True)
    role = models.CharField(_("Role"), max_length=8, choices=Role.choices, default=Role.HELPER)
    task = models.CharField(_("Task"), max_length=160, blank=True)

    class Meta:
        ordering = ["id"]

    @property
    def display_name(self):
        return self.person.display_name if self.person_id else self.name
