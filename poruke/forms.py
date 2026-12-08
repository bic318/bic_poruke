from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import AppSettings, Contact, ContactList
from .services.phones import PhoneError, normalize

RESERVED_KEYWORDS = {"STOP", "START", "HELP", "INFO", "YES", "UNSTOP", "END", "QUIT", "CANCEL", "UNSUBSCRIBE",
                     "STOPALL", "OPTOUT", "REVOKE"}


class ContactForm(forms.ModelForm):
    phone = forms.CharField(label=_("Phone"), max_length=30, help_text=_("US number, e.g. (314) 555-0142"))

    class Meta:
        model = Contact
        fields = ["first_name", "last_name", "phone", "email", "language", "opt_in_source", "notes"]
        help_texts = {"opt_in_source": _("How they agreed to get texts, e.g. \"Paper form 11/22/2026\" or \"Told Amir in person\".")}
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["phone"] = self.instance.phone_display
        else:
            self.fields["opt_in_source"].required = True

    def clean_phone(self):
        try:
            phone = normalize(self.cleaned_data["phone"])
        except PhoneError as exc:
            raise forms.ValidationError(str(exc))
        clash = Contact.objects.filter(phone=phone).exclude(pk=self.instance.pk).first()
        if clash:
            raise forms.ValidationError(_("This number already belongs to %(name)s.") % {"name": clash.display_name})
        return phone

    def save(self, commit=True):
        c = super().save(commit=False)
        if c.opt_in_source and not c.opted_in_at:
            c.opted_in_at = timezone.now()
        if commit:
            c.save()
        return c


class ContactListForm(forms.ModelForm):
    class Meta:
        model = ContactList
        fields = ["name", "description", "keyword", "welcome_text", "public_join", "urgent", "is_active", "managers"]
        widgets = {"managers": forms.CheckboxSelectMultiple, "welcome_text": forms.Textarea(attrs={"rows": 2})}

    def clean_keyword(self):
        kw = (self.cleaned_data.get("keyword") or "").strip().upper()
        if not kw:
            return None
        if not kw.isalnum():
            raise forms.ValidationError(_("One word, letters and numbers only."))
        if kw in RESERVED_KEYWORDS:
            raise forms.ValidationError(_("That word is reserved for opting in or out."))
        return kw


class ListChoiceField(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, obj):
        return obj.name


class MultipleFileInput(forms.FileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Several files from one <input type=file multiple>; cleans to a list."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"accept": "image/jpeg,image/png,image/gif"}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        one = super().clean
        if isinstance(data, (list, tuple)):
            return [one(d, initial) for d in data if d]
        return [one(data, initial)] if data else []


class ComposeForm(forms.Form):
    audience = forms.ChoiceField(choices=[("lists", _("Lists")), ("one", _("One person"))], initial="lists",
                                 required=False, widget=forms.RadioSelect, label=_("Send to"))
    include_lists = ListChoiceField(queryset=ContactList.objects.none(), required=False, label=_("Send to"))
    to_contact = forms.ModelChoiceField(queryset=Contact.objects.none(), required=False, widget=forms.HiddenInput,
                                        label=_("Person"))
    exclude_lists = ListChoiceField(queryset=ContactList.objects.none(), required=False, label=_("Leave out"))
    body = forms.CharField(widget=forms.Textarea(attrs={"rows": 6, "id": "msg"}), label=_("Message"))
    pictures = MultipleFileField(required=False, label=_("Pictures"))
    urgent = forms.BooleanField(required=False)
    when = forms.ChoiceField(choices=[("now", _("Send now")), ("later", _("Schedule"))], initial="now",
                             widget=forms.RadioSelect)
    send_at = forms.DateTimeField(required=False, widget=forms.DateTimeInput(attrs={"type": "datetime-local"},
                                                                            format="%Y-%m-%dT%H:%M"),
                                  input_formats=["%Y-%m-%dT%H:%M"])

    def __init__(self, *args, lists=None, contacts=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["include_lists"].queryset = lists
        self.fields["to_contact"].queryset = contacts if contacts is not None else Contact.objects.none()
        self.fields["exclude_lists"].queryset = ContactList.objects.filter(is_active=True)

    def clean(self):
        data = super().clean()
        if data.get("when") == "later":
            when = data.get("send_at")
            if not when:
                self.add_error("send_at", _("Pick a date and time."))
            elif when <= timezone.now():
                self.add_error("send_at", _("Pick a time in the future."))
        data["audience"] = data.get("audience") or "lists"
        if data["audience"] == "one":
            if not data.get("to_contact"):
                self.add_error(None, _("Pick the person from the list (type a name or number)."))
            return data
        if not data.get("include_lists"):
            self.add_error("include_lists", _("Pick at least one list."))
        inc = set(data.get("include_lists") or [])
        exc = set(data.get("exclude_lists") or [])
        if inc & exc:
            self.add_error("exclude_lists", _("A list can't be both included and left out."))
        return data


class SettingsForm(forms.ModelForm):
    class Meta:
        model = AppSettings
        fields = ["footer", "default_list", "transliterate", "quiet_start", "quiet_end", "daily_limit",
                  "mekteb_reserve", "sms_price", "mms_price", "blocked_link_domains"]
        widgets = {
            "quiet_start": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "quiet_end": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "blocked_link_domains": forms.Textarea(attrs={"rows": 8}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["default_list"].queryset = ContactList.objects.filter(is_active=True)

    def clean_footer(self):
        footer = self.cleaned_data["footer"]
        if "STOP" not in footer.upper():
            raise forms.ValidationError(_("The line must tell people they can reply STOP."))
        return footer


class ImportUploadForm(forms.Form):
    file = forms.FileField(label=_("File"), help_text=_("CSV or Excel (.xlsx), e.g. the Textedly export."))


class JoinForm(forms.Form):
    first_name = forms.CharField(label=_("First name"), max_length=80)
    last_name = forms.CharField(label=_("Last name"), max_length=80)
    phone = forms.CharField(label=_("Mobile number"), max_length=30)
    lists = ListChoiceField(queryset=ContactList.objects.none(), label=_("What would you like to get?"))
    consent = forms.BooleanField(
        label=_("I agree to receive text messages from STLIC at this number. Message frequency varies. "
                "Msg & data rates may apply. Reply STOP to opt out, HELP for help."),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lists"].queryset = ContactList.objects.filter(is_active=True, public_join=True)

    def clean_phone(self):
        try:
            return normalize(self.cleaned_data["phone"])
        except PhoneError as exc:
            raise forms.ValidationError(str(exc))
