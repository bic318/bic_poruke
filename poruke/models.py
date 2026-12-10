import secrets
from datetime import time
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .services.text import ascii_fold

DEFAULT_BLOCKED_DOMAINS = "\n".join(
    [
        "bit.ly", "tinyurl.com", "t.co", "ow.ly", "goo.gl", "rb.gy", "is.gd", "cutt.ly",
        "buff.ly", "shorturl.at", "tiny.cc", "rebrand.ly", "forms.gle", "youtu.be",
    ]
)


class AppSettings(models.Model):
    """Single row of settings editable by admins (Settings screen)."""

    footer = models.CharField(_("STOP line"), max_length=60, default="Reply STOP to opt out.", help_text=_("Added to the end of every text."))
    transliterate = models.BooleanField(
        _("Send without diacritics"), default=True,
        help_text=_("Send č ć š ž đ as c c s z dj so an SMS keeps 160 characters."),
    )
    quiet_start = models.TimeField(_("Send from"), default=time(8, 0), help_text=_("Start of sending hours (Central time)"))
    quiet_end = models.TimeField(_("Send until"), default=time(21, 0), help_text=_("End of sending hours (Central time)"))
    daily_limit = models.PositiveIntegerField(
        _("Daily limit"), default=2000, help_text=_("T-Mobile daily limit for the STLIC brand (SMS segments + MMS).")
    )
    mekteb_reserve = models.PositiveIntegerField(
        _("Reserve for Mekteb"), default=300,
        help_text=_("Kept free each day for Mekteb, which shares the same EIN and limit."),
    )
    sms_price = models.DecimalField(
        _("SMS price"), max_digits=6, decimal_places=4, default=Decimal("0.0125"),
        help_text=_("Per SMS segment, incl. carrier fee"),
    )
    mms_price = models.DecimalField(
        _("MMS price"), max_digits=6, decimal_places=4, default=Decimal("0.0310"),
        help_text=_("Per MMS, incl. carrier fee"),
    )
    default_list = models.ForeignKey(
        "ContactList", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        verbose_name=_("Default list"),
        help_text=_("Contacts that end up on no list are put on this list (e.g. STLIC)."),
    )
    blocked_link_domains = models.TextField(
        _("Blocked link domains"), default=DEFAULT_BLOCKED_DOMAINS,
        help_text=_("Short-link domains that block sending. One per line."),
    )

    class Meta:
        verbose_name = "settings"
        verbose_name_plural = "settings"

    def __str__(self):
        return "Settings"

    @classmethod
    def get(cls):
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def blocked_domains(self):
        return [d.strip().lower() for d in self.blocked_link_domains.splitlines() if d.strip()]


class Contact(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", _("Can receive")
        OPTED_OUT = "opted_out", _("Opted out")
        INVALID = "invalid", _("Invalid number")

    class Language(models.TextChoices):
        BS = "bs", _("Bosnian")
        EN = "en", _("English")
        UNSET = "", _("Not set")

    phone = models.CharField(_("Phone"), max_length=20, unique=True)
    first_name = models.CharField(_("First name"), max_length=80, blank=True)
    last_name = models.CharField(_("Last name"), max_length=80, blank=True)
    email = models.EmailField("Email", blank=True)
    language = models.CharField(_("Language"), max_length=2, choices=Language.choices, blank=True, default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    opt_in_source = models.CharField(_("Opt-in source"), max_length=120, blank=True)
    opted_in_at = models.DateTimeField(null=True, blank=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)
    status_note = models.CharField(max_length=200, blank=True)
    failure_count = models.PositiveSmallIntegerField(default=0)
    notes = models.TextField(_("Notes"), blank=True)
    last_name_key = models.CharField(max_length=80, blank=True, db_index=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["last_name_key", "first_name"]

    def __str__(self):
        return self.display_name

    def save(self, *args, **kwargs):
        self.last_name_key = ascii_fold(self.last_name).lower()
        super().save(*args, **kwargs)

    @property
    def has_name(self):
        return bool(self.first_name or self.last_name)

    @property
    def display_name(self):
        name = f"{self.first_name} {self.last_name}".strip()
        return name or self.phone_display

    @property
    def sort_name(self):
        if self.last_name and self.first_name:
            return f"{self.last_name}, {self.first_name}"
        return self.last_name or self.first_name or self.phone_display

    @property
    def initials(self):
        if self.has_name:
            return ((self.first_name[:1] or "") + (self.last_name[:1] or "")).upper()
        return "#"

    @property
    def phone_display(self):
        from .services.phones import display

        return display(self.phone)

    @property
    def can_receive(self):
        return self.status == self.Status.ACTIVE and bool(self.opt_in_source)

    def opt_out(self, note=""):
        self.status = self.Status.OPTED_OUT
        self.opted_out_at = timezone.now()
        self.status_note = note[:200]
        self.save(update_fields=["status", "opted_out_at", "status_note", "last_name_key", "updated_at"])

    def opt_in(self, source, note=""):
        self.status = self.Status.ACTIVE
        self.opted_out_at = None
        self.failure_count = 0
        if source:
            self.opt_in_source = source[:120]
            self.opted_in_at = timezone.now()
        self.status_note = note[:200]
        self.save()


class ContactList(models.Model):
    name = models.CharField(_("Name"), max_length=80, unique=True)
    description = models.CharField(_("Description"), max_length=200, blank=True)
    keyword = models.CharField(
        _("Join keyword"), max_length=20, blank=True, null=True, unique=True,
        help_text=_("People can text this word to join, e.g. VOLONTER. Leave empty for admin-only lists."),
    )
    public_join = models.BooleanField(_("Show on the public sign-up page"), default=False)
    welcome_text = models.CharField(
        _("Welcome text"), max_length=300, blank=True,
        help_text=_("Sent when someone joins by keyword or the sign-up page. The STOP line is added."),
    )
    urgent = models.BooleanField(_("Urgent: messages may go out during quiet hours"), default=False)
    is_active = models.BooleanField(_("Active"), default=True)
    managers = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="managed_lists",
                                      verbose_name=_("List managers"),
                                      help_text=_("Users who may send to this list. Admins can always send."))
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.keyword = (self.keyword or "").strip().upper() or None
        super().save(*args, **kwargs)


class Membership(models.Model):
    class Source(models.TextChoices):
        IMPORT = "import", _("Import")
        KEYWORD = "keyword", _("Keyword")
        WEB = "web", _("Web form")
        ADMIN = "admin", _("Admin")

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="memberships")
    contact_list = models.ForeignKey(ContactList, on_delete=models.CASCADE, related_name="memberships")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.ADMIN)
    source_detail = models.CharField(max_length=120, blank=True)
    joined_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("contact", "contact_list")]
        ordering = ["contact_list__name"]

    def __str__(self):
        return f"{self.contact} in {self.contact_list}"


def _token():
    return secrets.token_urlsafe(18)


class MediaFile(models.Model):
    """A picture for an MMS. Stored in Postgres because Render's disk is wiped on deploy."""

    token = models.CharField(max_length=40, unique=True, default=_token)
    content_type = models.CharField(max_length=40)
    data = models.BinaryField()
    size = models.PositiveIntegerField(default=0)
    width = models.PositiveIntegerField(default=0)
    height = models.PositiveIntegerField(default=0)
    original_name = models.CharField(max_length=200, blank=True)
    original_size = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    EXT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif"}

    def __str__(self):
        return self.original_name or self.token

    @property
    def ext(self):
        return self.EXT.get(self.content_type, "bin")

    @property
    def path(self):
        return f"/m/{self.token}.{self.ext}"

    @property
    def public_url(self):
        return settings.PUBLIC_BASE_URL + self.path


class Template(models.Model):
    name = models.CharField(max_length=80)
    body = models.TextField()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Message(models.Model):
    class Kind(models.TextChoices):
        BROADCAST = "broadcast", _("To lists")
        REPLY = "reply", _("Reply")
        AUTO = "auto", _("Automatic")
        TEST = "test", _("Test")

    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        SCHEDULED = "scheduled", _("Scheduled")
        QUEUED = "queued", _("Sending")
        SENT = "sent", _("Sent")
        CANCELLED = "cancelled", _("Cancelled")

    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.BROADCAST)
    body = models.TextField(help_text="As written, without the STOP line")
    include_lists = models.ManyToManyField(ContactList, blank=True, related_name="messages_in")
    # Set when the message goes to one person instead of lists
    to_contact = models.ForeignKey("Contact", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="direct_messages", verbose_name=_("To one person"))
    exclude_lists = models.ManyToManyField(ContactList, blank=True, related_name="messages_ex")
    # Names of lists that were deleted later, so the message still shows who it went to: {"in": [...], "out": [...]}
    deleted_lists = models.JSONField(default=dict, blank=True, editable=False)
    picture_count = models.PositiveSmallIntegerField(default=0, editable=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    urgent = models.BooleanField(default=False, help_text="Ignore quiet hours")
    scheduled_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    queued_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    # Whoever is sending this message right now holds a short lease, so two senders never work on it at once
    lease_owner = models.CharField(max_length=40, blank=True, editable=False)
    lease_until = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    @property
    def title(self):
        first = self.body.strip().splitlines()[0] if self.body.strip() else "—"
        return first if len(first) <= 60 else first[:57] + "…"

    @property
    def is_mms(self):
        return self.picture_count > 0

    def pictures(self):
        """The message's pictures in order (uses prefetched picture_links when available)."""
        return [link.media for link in sorted(self.picture_links.all(), key=lambda link: (link.position, link.id))]

    def set_pictures(self, media_files):
        media_files = list(media_files)[:MAX_PICTURES]
        self.picture_links.all().delete()
        MessagePicture.objects.bulk_create(
            [MessagePicture(message=self, media=m, position=i) for i, m in enumerate(media_files)]
        )
        self.picture_count = len(media_files)
        self.save(update_fields=["picture_count"])

    def audience_label(self):
        if self.to_contact_id:
            c = self.to_contact
            return f"{c.display_name} · {c.phone_display}" if c.has_name else c.phone_display
        gone = self.deleted_lists or {}
        marker = " (" + str(_("deleted")) + ")"
        inc = ", ".join([lst.name for lst in self.include_lists.all()] + [n + marker for n in gone.get("in", [])])
        exc = ", ".join([lst.name for lst in self.exclude_lists.all()] + [n + marker for n in gone.get("out", [])])
        return inc + (f" − {exc}" if exc else "")


MAX_PICTURES = 5


class MessagePicture(models.Model):
    """A picture attached to a message (up to MAX_PICTURES, sent together as one MMS)."""

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="picture_links")
    media = models.ForeignKey(MediaFile, on_delete=models.CASCADE, related_name="+")
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return f"{self.message_id} #{self.position}"


class Recipient(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", _("Waiting")
        SENDING = "sending", _("Being sent")
        SENT = "sent", _("Sent")
        DELIVERED = "delivered", _("Delivered")
        UNDELIVERED = "undelivered", _("Undelivered")
        FAILED = "failed", _("Failed")
        CANCELLED = "cancelled", _("Cancelled")
        UNKNOWN = "unknown", _("Unknown if sent")

    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="recipients")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="received")
    phone = models.CharField(max_length=20, db_index=True)
    body = models.TextField(help_text="Exactly what was sent, with the STOP line")
    segments = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED, db_index=True)
    twilio_sid = models.CharField(max_length=40, blank=True, null=True, unique=True)
    error_code = models.CharField(max_length=10, blank=True)
    error_message = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)
    claimed_at = models.DateTimeField(null=True, blank=True, help_text="When a sender took this text to send it")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.phone} · {self.status}"

    @property
    def units(self):
        """How many units count against the daily limit (MMS = 1)."""
        return 1 if self.message.is_mms else self.segments


class Inbound(models.Model):
    phone = models.CharField(max_length=20, db_index=True)
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="inbound")
    body = models.TextField(blank=True)
    media_urls = models.JSONField(default=list, blank=True)
    twilio_sid = models.CharField(max_length=40, blank=True, null=True, unique=True)
    opt_out_type = models.CharField(max_length=10, blank=True)
    keyword_list = models.ForeignKey(ContactList, null=True, blank=True, on_delete=models.SET_NULL)
    system_note = models.CharField(max_length=200, blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    read_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    # The list or one-person message this text answers (the latest one sent to this number before it arrived)
    in_reply_to = models.ForeignKey("Message", null=True, blank=True, on_delete=models.SET_NULL, related_name="replies_in")
    # STOP/START/HELP, keywords and reactions (👍 to "…") never need an answer; staff can mark any other text too
    no_reply_needed = models.BooleanField(default=False)
    no_reply_at = models.DateTimeField(null=True, blank=True)
    no_reply_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.phone}: {self.body[:40]}"


class ImportJob(models.Model):
    class Status(models.TextChoices):
        UPLOADED = "uploaded", _("Uploaded")
        DONE = "done", _("Imported")

    file_name = models.CharField(max_length=200)
    data = models.BinaryField()
    headers = models.JSONField(default=list)
    mapping = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.UPLOADED)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.file_name


class AuditLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action}"

    @classmethod
    def log(cls, user, action, detail=""):
        cls.objects.create(user=user if getattr(user, "is_authenticated", False) else None, action=action, detail=detail[:300])
