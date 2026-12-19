"""
Donations, members and people.

Everything here lives in its own tables (app label "donacije"). The only link
to Poruke is Person.contact (the phone number's Poruke contact) and
AutoList.contact_list (a Poruke list kept up to date from donations).
See SEPARATION.md.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from poruke.services.text import ascii_fold

MONEY = {"max_digits": 12, "decimal_places": 2}


class DonSettings(models.Model):
    """One row: organization details, receipt wording, membership rates."""

    org_name = models.CharField(_("Organization name"), max_length=120, default="Bosnian Islamic Center")
    org_address1 = models.CharField(_("Street address"), max_length=120, default="")
    org_address2 = models.CharField(_("Address line 2"), max_length=120, blank=True)
    org_city = models.CharField(_("City"), max_length=60, default="St Louis")
    org_state = models.CharField(_("State"), max_length=20, default="MO")
    org_zip = models.CharField(_("ZIP"), max_length=12, default="")
    org_phone = models.CharField(_("Phone"), max_length=30, default="")
    org_phone2 = models.CharField(_("Second phone"), max_length=30, blank=True, default="")
    org_email = models.CharField("Email", max_length=120, default="admin@bicstl.com")
    org_website = models.CharField("Web", max_length=120, default="http://www.bicstl.com")
    ein = models.CharField(_("EIN (federal tax ID)"), max_length=20, default="")
    logo = models.TextField(blank=True, help_text="data: URL")
    seal = models.TextField(blank=True, help_text="data: URL")
    receipt_prefix = models.CharField(_("Receipt number prefix"), max_length=10, blank=True)
    methods = models.TextField(_("Payment methods"), default="Cash\nCheck\nOnline\nACH / Bank Transfer\nZelle\nVenmo\nPayPal\nCredit/Debit Card\nStock / Securities\nIn-Kind (non-cash)\nUnspecified",
                               help_text=_("One per line. A method containing “in-kind” or “non-cash” is a non-cash donation."))
    receipt_thanks = models.TextField(_("Thank-you / tax paragraph on receipts"), default=(
        "Hvala Vam na Vašoj donaciji! Vaša donacija se moze koristiti kao poreska olakšica koliko je to zakonski dopušteno. "
        "Porezni identifikacijski broj za {org_name} je {ein}. Molimo Vas da se savjetujete sa računovodjom da bi ste utvrdili "
        "koji iznos možete koristiti pri obračunu poreza.\n\nThank you very much for your donation! Your donation is tax deductible "
        "as allowed by the current tax laws. {org_name}’s Tax ID Number is {ein}. Please consult with your tax advisor to determine "
        "what amounts above are tax deductible."))
    no_goods = models.TextField(_("“No goods or services” statement on receipts"), default=(
        "Za ovu donaciju nisu pružena nikakva dobra ni usluge, osim nematerijalnih vjerskih koristi. / No goods or services were "
        "provided in exchange for this contribution other than intangible religious benefits."))
    tax_intro = models.TextField(_("Tax statement opening paragraph"), default=(
        "Hvala Vam na Vašim donacijama tokom {year}. godine. U nastavku je pregled svih donacija koje smo od Vas primili od 1. januara "
        "do 31. decembra {year}. godine, za Vašu poreznu evidenciju. Porezni identifikacijski broj za {org_name} je {ein}.\n\n"
        "Thank you for your generous support of {org_name} during {year}. Below is a summary of the contributions we received from you "
        "between January 1 and December 31, {year}, for your tax records. {org_name}’s Tax ID Number is {ein}."))
    tax_no_goods = models.TextField(_("Tax statement “no goods or services” statement"), default=(
        "Za ove donacije nisu pružena nikakva dobra ni usluge, osim nematerijalnih vjerskih koristi, osim ako je gore navedeno drugačije. / "
        "No goods or services were provided in exchange for these contributions other than intangible religious benefits, except as noted above."))
    tax_closing = models.TextField(_("Tax statement closing"), default=(
        "Neka Vas Allah dž.š. nagradi za Vašu dobrotu. / May Allah (SWT) reward you for your generosity. "
        "If you have any questions about this statement, please contact our office."))
    sms_receipt = models.CharField(_("Text-message receipt"), max_length=300, default=(
        "{org}: Hvala! Primili smo Vašu uplatu od {amount} (uplatnica #{number}). / Thank you! We received your donation of {amount}, receipt #{number}."),
        help_text=_("Placeholders: {org}, {amount}, {number}, {funds}"))
    rate_family = models.DecimalField(_("Membership: family"), default=Decimal("400"), **MONEY)
    rate_single = models.DecimalField(_("Membership: single"), default=Decimal("200"), **MONEY)
    rate_reduced = models.DecimalField(_("Membership: retirees and students"), default=Decimal("100"), **MONEY)
    death_notify_phone = models.CharField(_("Phone to text when a death is reported on the portal"), max_length=30, blank=True,
                                          help_text=_("Usually the imam. Leave empty to only show it in the review list."))
    portal_enabled = models.BooleanField(_("Donor portal is open"), default=True)

    class Meta:
        verbose_name = "donation settings"

    def __str__(self):
        return "Donation settings"

    @classmethod
    def get(cls):
        obj, _c = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def method_list(self):
        return [m.strip() for m in self.methods.splitlines() if m.strip()]

    def rate_for(self, category):
        return {"family": self.rate_family, "single": self.rate_single, "reduced": self.rate_reduced}.get(category)


class ReceiptCounter(models.Model):
    next_number = models.PositiveIntegerField(default=1001)


class Signer(models.Model):
    name = models.CharField(_("Name"), max_length=120)
    title = models.CharField(_("Title"), max_length=120, blank=True)
    signature = models.TextField(blank=True, help_text="data: URL")
    is_active = models.BooleanField(_("Active"), default=True)
    is_default = models.BooleanField(_("Default"), default=False)

    class Meta:
        ordering = ["-is_default", "name"]

    def __str__(self):
        return self.name + (f" – {self.title}" if self.title else "")

    @classmethod
    def default(cls):
        return cls.objects.filter(is_active=True, is_default=True).first() or cls.objects.filter(is_active=True).first()


class Fund(models.Model):
    name = models.CharField(_("Fund name"), max_length=120)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children",
                               verbose_name=_("Belongs to"))
    deductible = models.BooleanField(_("Tax-deductible"), default=True)
    restricted = models.BooleanField(_("Restricted"), default=False)
    is_membership = models.BooleanField(_("Membership fund"), default=False)
    is_active = models.BooleanField(_("Active"), default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    @property
    def path(self):
        return f"{self.parent.name} › {self.name}" if self.parent_id else self.name

    @property
    def top(self):
        return self.parent if self.parent_id else self

    @classmethod
    def tree(cls, include_inactive=False):
        qs = cls.objects.all() if include_inactive else cls.objects.filter(is_active=True)
        funds = list(qs.select_related("parent"))
        tops = [f for f in funds if not f.parent_id]
        out = []
        for t in tops:
            out.append(t)
            out.extend(sorted((f for f in funds if f.parent_id == t.pk), key=lambda f: (f.sort_order, f.name)))
        return out


class Category(models.Model):
    """Editable lists on Settings → People: occupation categories and education levels."""

    class Kind(models.TextChoices):
        OCCUPATION = "occupation", _("Occupation category")
        EDUCATION = "education", _("Education level")

    kind = models.CharField(max_length=20, choices=Kind.choices)
    name = models.CharField(_("Name"), max_length=120)
    is_active = models.BooleanField(_("Active"), default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["kind", "sort_order", "name"]

    def __str__(self):
        return self.name


class Household(models.Model):
    class Kind(models.TextChoices):
        TWO_PARENT = "two_parent", _("Two-parent family")
        SINGLE_PARENT = "single_parent", _("Single parent")
        COUPLE = "couple", _("Couple, no children at home")
        SINGLE = "single", _("Single adult")
        MULTIGEN = "multigen", _("Multigenerational")
        SENIOR = "senior", _("Senior living alone")
        UNKNOWN = "", _("Not set")

    class Category(models.TextChoices):
        FAMILY = "family", _("Family")
        SINGLE = "single", _("Single")
        REDUCED = "reduced", _("Retiree or student")
        NONE = "", _("Not set")

    class Delivery(models.TextChoices):
        EMAIL = "email", _("Email")
        MAIL = "mail", _("Print / mail")
        HAND = "hand", _("Hand deliver")
        NONE = "none", _("No receipt")

    name = models.CharField(_("Name on receipts"), max_length=160)
    address1 = models.CharField(_("Address"), max_length=160, blank=True)
    address2 = models.CharField(_("Address line 2"), max_length=160, blank=True)
    city = models.CharField(_("City"), max_length=80, blank=True)
    state = models.CharField(_("State"), max_length=20, blank=True)
    zip = models.CharField(_("ZIP"), max_length=12, blank=True)
    kind = models.CharField(_("Household type"), max_length=20, choices=Kind.choices, blank=True, default="")
    membership_category = models.CharField(_("Membership category"), max_length=10, choices=Category.choices, blank=True, default="")
    delivery = models.CharField(_("Receipt delivery"), max_length=10, choices=Delivery.choices, default=Delivery.EMAIL)
    external_id = models.CharField(_("QuickBooks name / old ID"), max_length=160, blank=True, db_index=True)
    member_no = models.CharField(_("Member no."), max_length=40, blank=True, db_index=True,
                                 help_text=_("Number from the membership application (pristupnica)."))
    notes = models.TextField(_("Notes"), blank=True)
    is_active = models.BooleanField(_("Active"), default=True)
    closed_reason = models.CharField(max_length=120, blank=True)
    # read-only: nobody can change the household, its people or its members until an administrator unlocks it
    locked = models.BooleanField(_("Read-only"), default=False)
    locked_reason = models.CharField(_("Why it is read-only"), max_length=200, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="merged",
                                    verbose_name=_("Merged into"))
    name_key = models.CharField(max_length=160, blank=True, db_index=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name_key"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.name_key = ascii_fold(self.sort_name).lower()
        super().save(*args, **kwargs)

    @property
    def code(self):
        return f"H-{self.pk:04d}" if self.pk else "H-new"

    @property
    def read_only(self):
        return self.locked

    @property
    def sort_name(self):
        parts = self.name.replace(" i ", " ").replace(" and ", " ").split()
        return (parts[-1] + " " + " ".join(parts[:-1])) if len(parts) > 1 else self.name

    @property
    def address_lines(self):
        lines = [self.address1, self.address2]
        csz = ", ".join(x for x in [self.city, " ".join(x for x in [self.state, self.zip] if x)] if x)
        lines.append(csz)
        return [x for x in lines if x]

    def current_members(self):
        return (self.members.filter(end_date__isnull=True).select_related("person")
                .order_by("role_order", "person__birth_date", "person__first_name"))

    def people(self):
        return [m.person for m in self.current_members()]

    def adults(self):
        return [p for p in self.people() if not p.is_deceased and (p.age is None or p.age >= 18)]

    def addressees(self):
        """Who letters are addressed to: the head and spouse, else the adults in household order."""
        couple = [m.person for m in self.current_members() if m.role in ("head", "spouse") and not m.person.is_deceased]
        return couple or self.adults()

    def emails(self):
        out = []
        for p in self.people():
            if p.is_deceased:
                continue
            for e in (p.email, p.email2):
                if e and e.lower() not in [x.lower() for x in out]:
                    out.append(e)
        return out

    def suggested_category(self):
        if self.kind in (self.Kind.SINGLE, self.Kind.SENIOR):
            adults = self.adults()
            if adults and all(p.employment in (Person.Employment.RETIRED, Person.Employment.STUDENT) for p in adults):
                return self.Category.REDUCED
            return self.Category.SINGLE
        return self.Category.FAMILY if self.kind else ""


class Person(models.Model):
    class Gender(models.TextChoices):
        MALE = "m", _("Male")
        FEMALE = "f", _("Female")
        UNSET = "", _("Not set")

    class Employment(models.TextChoices):
        FULL_TIME = "full_time", _("Employed full-time")
        PART_TIME = "part_time", _("Employed part-time")
        SELF = "self", _("Self-employed / business owner")
        STUDENT = "student", _("Student")
        HOMEMAKER = "homemaker", _("Homemaker")
        LOOKING = "looking", _("Looking for work")
        RETIRED = "retired", _("Retired")
        UNABLE = "unable", _("Unable to work")
        UNSET = "", _("Not recorded")

    first_name = models.CharField(_("First name"), max_length=80, blank=True)
    last_name = models.CharField(_("Last name"), max_length=80, blank=True)
    previous_name = models.CharField(_("Maiden or previous last name"), max_length=80, blank=True)
    birth_date = models.DateField(_("Date of birth"), null=True, blank=True)
    gender = models.CharField(_("Gender"), max_length=1, choices=Gender.choices, blank=True, default="")
    phone = models.CharField(_("Phone"), max_length=20, blank=True, db_index=True)
    phone2 = models.CharField(_("Second phone"), max_length=20, blank=True, db_index=True)
    email = models.EmailField("Email", blank=True)
    email2 = models.EmailField(_("Second email"), blank=True)
    contact = models.ForeignKey("poruke.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="people",
                                verbose_name=_("Poruke contact"))
    is_deceased = models.BooleanField(_("Deceased"), default=False)
    death_date = models.DateField(_("Date of death"), null=True, blank=True)
    locked = models.BooleanField(_("Read-only"), default=False)      # set when a death is recorded; an administrator can unlock
    moved_away = models.BooleanField(_("Moved away"), default=False)
    employment = models.CharField(_("Employment status"), max_length=12, choices=Employment.choices, blank=True, default="")
    occupation_category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                            limit_choices_to={"kind": "occupation"}, verbose_name=_("Occupation category"))
    occupation = models.CharField(_("Occupation"), max_length=120, blank=True)
    education_level = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                        limit_choices_to={"kind": "education"}, verbose_name=_("Education level"))
    education_detail = models.CharField(_("School / program"), max_length=160, blank=True)
    can_help = models.CharField(_("Can help the džemat with"), max_length=200, blank=True)
    notes = models.TextField(_("Notes"), blank=True)
    portal_last_login = models.DateTimeField(null=True, blank=True)
    name_key = models.CharField(max_length=170, blank=True, db_index=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name_key"]

    def __str__(self):
        return self.display_name

    def save(self, *args, **kwargs):
        self.name_key = ascii_fold(f"{self.last_name} {self.first_name}").lower().strip()
        super().save(*args, **kwargs)

    @property
    def code(self):
        return f"P-{self.pk:04d}" if self.pk else "P-new"

    @property
    def read_only(self):
        """Locked itself (e.g. deceased), or living in a read-only household."""
        if self.locked:
            return True
        return self.pk is not None and self.memberships.filter(end_date__isnull=True, household__locked=True).exists()

    @property
    def display_name(self):
        return f"{self.first_name} {self.last_name}".strip() or self.phone_display or "?"

    @property
    def phone_display(self):
        from poruke.services.phones import display

        return display(self.phone)

    @property
    def phone2_display(self):
        from poruke.services.phones import display

        return display(self.phone2)

    @property
    def age(self):
        if not self.birth_date:
            return None
        end = self.death_date if self.is_deceased and self.death_date else timezone.localdate()
        b = self.birth_date
        return end.year - b.year - ((end.month, end.day) < (b.month, b.day))

    def membership(self):
        """Current household membership (or None)."""
        return self.memberships.filter(end_date__isnull=True).select_related("household").first()

    @property
    def household(self):
        m = self.membership()
        return m.household if m else None

    def parents(self):
        return [r.from_person for r in self.rel_in.filter(kind=Relationship.Kind.PARENT).select_related("from_person")]

    def children(self):
        return [r.to_person for r in self.rel_out.filter(kind=Relationship.Kind.PARENT).select_related("to_person")
                .order_by("to_person__birth_date")]

    def spouse_links(self, current_only=True):
        qs = Relationship.objects.filter(kind=Relationship.Kind.SPOUSE).filter(
            models.Q(from_person=self) | models.Q(to_person=self))
        if current_only:
            qs = qs.filter(end_date__isnull=True)
        return qs.select_related("from_person", "to_person")

    def spouse(self):
        link = self.spouse_links().first()
        if not link:
            return None
        return link.to_person if link.from_person_id == self.pk else link.from_person

    def siblings(self):
        parent_ids = [p.pk for p in self.parents()]
        if not parent_ids:
            return []
        ids = (Relationship.objects.filter(kind=Relationship.Kind.PARENT, from_person_id__in=parent_ids)
               .exclude(to_person=self).values_list("to_person_id", flat=True))
        return list(Person.objects.filter(pk__in=set(ids)).order_by("birth_date"))

    def phones(self):
        return [p for p in (self.phone, self.phone2) if p]


class HouseholdMember(models.Model):
    class Role(models.TextChoices):
        GRANDPARENT = "grandparent", _("Grandparent")
        HEAD = "head", _("Head")
        SPOUSE = "spouse", _("Spouse")
        CHILD = "child", _("Child")
        PARENT = "parent", _("Parent")
        RELATIVE = "relative", _("Relative")
        OTHER = "other", _("Other")

    # listed top to bottom in a household: grandparents above the head and spouse
    ROLE_ORDER = {"grandparent": 0, "head": 1, "spouse": 2, "parent": 3, "child": 4, "relative": 5, "other": 6}

    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="members")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="memberships")
    role = models.CharField(_("Role"), max_length=12, choices=Role.choices, default=Role.OTHER)
    role_order = models.PositiveSmallIntegerField(default=6, editable=False)
    # for a parent or grandparent living with the family: whose parent they are
    parent_of = models.CharField(_("Parent of"), max_length=6, blank=True, default="",
                                 choices=[("head", _("the head")), ("spouse", _("the spouse"))])
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["end_date", "role_order"]

    def save(self, *args, **kwargs):
        self.role_order = self.ROLE_ORDER.get(self.role, 6)
        super().save(*args, **kwargs)


class Relationship(models.Model):
    """spouse: either direction. parent: from_person is a parent of to_person."""

    class Kind(models.TextChoices):
        SPOUSE = "spouse", _("Spouse")
        PARENT = "parent", _("Parent of")
        GUARDIAN = "guardian", _("Guardian of")

    from_person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="rel_out")
    to_person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="rel_in")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=160, blank=True)

    class Meta:
        unique_together = [("from_person", "to_person", "kind", "start_date")]


class LifeEvent(models.Model):
    class Kind(models.TextChoices):
        BIRTH = "birth", _("Birth")
        MARRIAGE = "marriage", _("Marriage (nikah)")
        COLLEGE = "college", _("College")
        GRADUATION = "graduation", _("Graduation")
        NEW_JOB = "new_job", _("New job")
        RETIREMENT = "retirement", _("Retirement")
        MOVES_OUT = "moves_out", _("Moves out")
        DIVORCE = "divorce", _("Divorce")
        DEATH = "death", _("Death (dženaza)")
        MOVED_AWAY = "moved_away", _("Moved away")
        MILESTONE = "milestone", _("Milestone")

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    date = models.DateField(_("Date"))
    title = models.CharField(max_length=200, blank=True)
    data = models.JSONField(default=dict, blank=True)
    related = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    source = models.CharField(_("Source"), max_length=160, blank=True)
    note = models.TextField(_("Notes (private)"), blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return self.label

    @property
    def label(self):
        """'Graduation — Nursing · SLU' in the reader's language (title holds only the details)."""
        return f"{self.get_kind_display()} — {self.title}" if self.title else str(self.get_kind_display())


class Donation(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", _("Active")
        VOID = "void", _("Void")

    series = models.CharField(_("Receipt series"), max_length=10, blank=True, default="",
                              help_text=_("Prefix of old receipt numbers, e.g. “A-” for QuickBooks invoices before 2017. Empty for new receipts."))
    number = models.PositiveIntegerField(_("Receipt number"))
    date = models.DateField(_("Date"), db_index=True)
    household = models.ForeignKey(Household, null=True, blank=True, on_delete=models.PROTECT, related_name="donations")
    person = models.ForeignKey(Person, null=True, blank=True, on_delete=models.SET_NULL, related_name="donations",
                               verbose_name=_("Given by"))
    donor_name = models.CharField(_("Name on receipt (anonymous)"), max_length=160, blank=True)
    method = models.CharField(_("Payment method"), max_length=60, default="Cash")
    check_no = models.CharField(_("Check #"), max_length=30, blank=True)
    reference = models.CharField(_("Reference / transaction ID"), max_length=120, blank=True)
    memo = models.CharField(_("Memo"), max_length=300, blank=True)
    signer = models.ForeignKey(Signer, null=True, blank=True, on_delete=models.SET_NULL, verbose_name=_("Signed by"))
    goods_value = models.DecimalField(_("Value of goods/services given"), default=Decimal("0"), **MONEY)
    goods_desc = models.CharField(_("Description of goods/services"), max_length=200, blank=True)
    noncash_desc = models.CharField(_("Description of non-cash donation"), max_length=200, blank=True)
    total = models.DecimalField(default=Decimal("0"), **MONEY)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    void_reason = models.CharField(max_length=200, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    source = models.CharField(max_length=20, default="manual")
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="donations")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-number"]
        constraints = [models.UniqueConstraint(fields=["series", "number"], name="donacije_receipt_unique")]
        indexes = [models.Index(fields=["number"])]

    def __str__(self):
        return f"#{self.receipt_no}"

    @property
    def key(self):
        """Receipt number as used in links: '19460' or 'A-1234'."""
        return f"{self.series}{self.number}"

    @property
    def receipt_no(self):
        return self.key if self.series else f"{DonSettings.get().receipt_prefix}{self.number}"

    @staticmethod
    def split_key(key):
        """'A-1234' -> ('A-', 1234); '19460' -> ('', 19460). None if it isn't a receipt number."""
        import re

        m = re.match(r"^\s*#?\s*([A-Za-z]{1,4}-?)?\s*0*(\d{1,9})\s*$", str(key or ""))
        if not m:
            return None
        return (m.group(1) or "").upper(), int(m.group(2))

    @property
    def is_void(self):
        return self.status == self.Status.VOID

    @property
    def is_in_kind(self):
        m = (self.method or "").lower()
        return "in-kind" in m or "in kind" in m or "non-cash" in m or "nenovčan" in m

    @property
    def is_check(self):
        m = (self.method or "").lower()
        return "check" in m or "cheque" in m or "ček" in m

    @property
    def name(self):
        if self.household_id:
            return self.household.name
        return self.donor_name or str(_("Anonymous"))

    def deductible_amount(self):
        if self.is_in_kind:
            return Decimal("0")
        s = sum((ln.amount for ln in self.lines.all() if ln.fund.deductible), Decimal("0"))
        return max(Decimal("0"), s - (self.goods_value or 0))


class DonationLine(models.Model):
    donation = models.ForeignKey(Donation, on_delete=models.CASCADE, related_name="lines")
    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="lines")
    amount = models.DecimalField(**MONEY)
    note = models.CharField(_("Notes"), max_length=200, blank=True)
    membership_year = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class DailyCount(models.Model):
    date = models.DateField(unique=True)
    cash = models.DecimalField(null=True, blank=True, **MONEY)
    checks = models.DecimalField(null=True, blank=True, **MONEY)
    counted_by = models.CharField(max_length=80, blank=True)
    verified_by = models.CharField(max_length=80, blank=True)
    slip = models.CharField(max_length=40, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class DepositCount(models.Model):
    """Cash and checks counted for a period (Reports → By payment method), kept for later reference."""
    start = models.DateField()
    end = models.DateField()
    cash_system = models.DecimalField(**MONEY)          # what the receipts show
    checks_system = models.DecimalField(**MONEY)
    cash_n = models.PositiveIntegerField(default=0)
    checks_n = models.PositiveIntegerField(default=0)
    cash = models.DecimalField(null=True, blank=True, **MONEY)      # what was counted
    checks = models.DecimalField(null=True, blank=True, **MONEY)
    counted_by = models.CharField(max_length=80, blank=True)
    verified_by = models.CharField(max_length=80, blank=True)
    slip = models.CharField(max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    @property
    def cash_diff(self):
        return None if self.cash is None else self.cash - self.cash_system

    @property
    def checks_diff(self):
        return None if self.checks is None else self.checks - self.checks_system


class StatementSent(models.Model):
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="statements_sent")
    year = models.PositiveSmallIntegerField()
    how = models.CharField(max_length=10)
    at = models.DateTimeField(default=timezone.now)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-at"]


class StatementBatch(models.Model):
    """'Email all': tax statements emailed in the background (by the sender loop, see services/mailer.py)."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("Waiting")
        SENDING = "sending", _("Sending")
        DONE = "done", _("Done")
        STOPPED = "stopped", _("Stopped")

    year = models.PositiveSmallIntegerField()
    signer = models.ForeignKey(Signer, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=300, blank=True)      # why it stopped, e.g. the email login was refused

    class Meta:
        ordering = ["-created_at"]

    def counts(self):
        c = dict(self.emails.values_list("status").annotate(n=models.Count("id")))
        total = sum(c.values())
        done = c.get("sent", 0) + c.get("failed", 0) + c.get("skipped", 0)
        return {"total": total, "sent": c.get("sent", 0), "failed": c.get("failed", 0), "skipped": c.get("skipped", 0),
                "left": total - done, "pct": int(done * 100 / total) if total else 100}

    @property
    def running(self):
        return self.status in (self.Status.QUEUED, self.Status.SENDING)


class StatementEmail(models.Model):
    batch = models.ForeignKey(StatementBatch, on_delete=models.CASCADE, related_name="emails")
    household = models.ForeignKey(Household, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=10, default="queued")      # queued / sending / sent / failed / skipped
    to = models.CharField(max_length=300, blank=True)
    error = models.CharField(max_length=300, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]


class AutoList(models.Model):
    """A Poruke list whose members come from donations or people data."""

    class Rule(models.TextChoices):
        MEMBERS_PAID = "members_paid", _("Members who paid this year")
        MEMBERS_NOT_RENEWED = "not_renewed", _("Members last year who haven't paid this year")
        NEW_MEMBERS = "new_members", _("New members this year (didn't pay last year)")
        DONORS = "donors", _("Gave anything this year")
        FUND_DONORS = "fund_donors", _("Gave to one fund this year")
        SINGLE_PARENTS = "single_parents", _("Single-parent families")
        STUDENTS = "students", _("College students")
        SENIORS = "seniors", _("Retired")

    contact_list = models.OneToOneField("poruke.ContactList", on_delete=models.CASCADE, related_name="autolist")
    rule = models.CharField(max_length=20, choices=Rule.choices)
    fund = models.ForeignKey(Fund, null=True, blank=True, on_delete=models.CASCADE)
    year_offset = models.SmallIntegerField(default=0, help_text="0 = this year, -1 = last year")
    private = models.BooleanField(default=False, help_text="Only users who may see family details see this list")
    last_synced = models.DateTimeField(null=True, blank=True)
    households = models.PositiveIntegerField(default=0)
    people_count = models.PositiveIntegerField(default=0)

    def __str__(self):
        return self.contact_list.name


class PortalCode(models.Model):
    phone = models.CharField(max_length=20, db_index=True)
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used = models.BooleanField(default=False)


class PortalRequest(models.Model):
    class Kind(models.TextChoices):
        EVENT = "event", _("Family news")
        ADDRESS = "address", _("New address")
        DETAILS = "details", _("Contact details")
        DONATION = "donation", _("Question about a donation")

    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting for review")
        APPROVED = "approved", _("Approved")
        DECLINED = "declined", _("Declined")

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="portal_requests")
    household = models.ForeignKey(Household, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    data = models.JSONField(default=dict)
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    urgent = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-urgent", "-created_at"]


class ImportBatch(models.Model):
    class Kind(models.TextChoices):
        QB_SALES = "qb_sales", _("QuickBooks Sales by Item Detail")
        DONATIONS = "donations", _("Donations (Excel)")
        PEOPLE = "people", _("People / households (Excel)")
        QB_CUSTOMERS = "qb_customers", _("QuickBooks Customer Contact List")
        MEKTEB = "mekteb", _("BIC Mekteb students and parents")

    kind = models.CharField(max_length=12, choices=Kind.choices)
    file_name = models.CharField(max_length=200)
    data = models.BinaryField()
    headers = models.JSONField(default=list)
    mapping = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    done = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class DeletedDonation(models.Model):
    """Trash: a deleted receipt with its lines, restorable for 30 days (then only the activity log keeps it)."""

    KEEP_DAYS = 30

    series = models.CharField(max_length=10, blank=True, default="")
    number = models.PositiveIntegerField()
    label = models.CharField(max_length=300, blank=True)          # date · name · total · funds, for the list
    reason = models.CharField(max_length=300, blank=True)
    snapshot = models.TextField()                                 # the receipt and its lines, as Django JSON
    deleted_at = models.DateTimeField(default=timezone.now, db_index=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    restored_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-deleted_at"]

    @property
    def key(self):
        return f"{self.series}{self.number}"

    @property
    def until(self):
        return self.deleted_at + timezone.timedelta(days=self.KEEP_DAYS)

    @property
    def can_restore(self):
        return self.restored_at is None and timezone.now() < self.until


class Activity(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=60)
    ref = models.CharField(max_length=60, blank=True)
    detail = models.CharField(max_length=400, blank=True)
    at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-at"]

    @classmethod
    def log(cls, user, action, ref="", detail=""):
        cls.objects.create(user=user if getattr(user, "is_authenticated", False) else None,
                           action=action, ref=str(ref)[:60], detail=str(detail)[:400])


# fundraising page (/fundraising): settings, starting-amount history, donor display wishes
from .fundraising.models import FundraisingCampaign, FundraisingDonor, FundraisingStart  # noqa: E402,F401
