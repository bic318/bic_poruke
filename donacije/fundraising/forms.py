from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from ..models import Fund

from .models import FundraisingCampaign


class FundChoice(forms.ModelMultipleChoiceField):
    def label_from_instance(self, f):
        return f.path + ("" if f.is_active else f" ({_('inactive')})")


class CampaignForm(forms.ModelForm):
    funds = FundChoice(queryset=Fund.objects.none(), required=False, widget=forms.CheckboxSelectMultiple,
                       label=_("Funds counted toward the campaign"))

    class Meta:
        model = FundraisingCampaign
        fields = ["enabled", "name", "description", "headline", "subtitle", "start_date", "end_date", "goal", "funds",
                  "show_top", "show_latest", "show_ranks", "show_amounts", "show_dates", "show_goal", "anonymous_name",
                  "top_count", "latest_count", "currency",
                  "alert_p25", "alert_p50", "alert_p75", "alert_reached", "alert_exceeded", "alert_ending", "alert_ending_days"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "goal": forms.NumberInput(attrs={"min": "0", "step": "0.01", "inputmode": "decimal"}),
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["funds"].queryset = Fund.objects.filter(pk__in=[f.pk for f in Fund.tree(include_inactive=True)])
        self.fund_tree = Fund.tree(include_inactive=True)      # parents first, each followed by its sub-funds
        for f in ("name", "headline"):
            self.fields[f].required = True

    def _bound(self, names):
        return [self[n] for n in names]

    @property
    def main_fields(self):
        return self._bound(["name", "headline", "subtitle", "start_date", "end_date", "goal"])

    @property
    def display_flags(self):
        return self._bound(["show_top", "show_latest", "show_ranks", "show_amounts", "show_dates", "show_goal"])

    @property
    def display_fields(self):
        return self._bound(["anonymous_name", "top_count", "latest_count", "currency"])

    @property
    def alert_flags(self):
        return self._bound(["alert_p25", "alert_p50", "alert_p75", "alert_reached", "alert_exceeded", "alert_ending"])

    def clean(self):
        d = super().clean()
        s, e = d.get("start_date"), d.get("end_date")
        if s and e and e < s:
            self.add_error("end_date", _("The end date is before the start date."))
        if d.get("enabled"):
            if not d.get("funds"):
                self.add_error("funds", _("Choose at least one fund before turning the page on."))
            if not d.get("goal") or d["goal"] <= 0:
                self.add_error("goal", _("Enter the goal before turning the page on."))
        return d


class StartAmountForm(forms.Form):
    new_amount = forms.DecimalField(label=_("Starting amount"), max_digits=12, decimal_places=2, min_value=Decimal("0"),
                                    widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}))
    balance_date = forms.DateField(label=_("Date of the starting balance"), required=False,
                                   widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    note = forms.CharField(label=_("Description"), max_length=200, required=False)
    reason = forms.CharField(label=_("Reason for the change"), max_length=300,
                             help_text=_("Kept in the history with your name and the time."))
