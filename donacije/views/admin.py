"""Donation settings (organization, signers, funds, receipts, automatic lists) and imports."""
import base64

from django import forms
from django.contrib import messages
from django.db.models import Count, ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l
from django.views.decorators.http import require_POST

from ..models import Activity, AutoList, Donation, DonSettings, Fund, ImportBatch, ReceiptCounter, Signer
from ..services import autolists, core, imports
from .common import need

MAX_IMAGE = 600 * 1024


def _image_data_url(f):
    if not f:
        return None
    if f.size > MAX_IMAGE:
        raise forms.ValidationError(_("The picture is too large (max 600 KB)."))
    ctype = getattr(f, "content_type", "") or "image/png"
    if ctype not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
        raise forms.ValidationError(_("Use a PNG or JPG picture."))
    return f"data:{ctype};base64," + base64.b64encode(f.read()).decode()


class OrgForm(forms.ModelForm):
    logo_file = forms.FileField(label=_l("Logo"), required=False)
    seal_file = forms.FileField(label=_l("Seal / stamp"), required=False)

    class Meta:
        model = DonSettings
        fields = ["org_name", "org_address1", "org_address2", "org_city", "org_state", "org_zip", "org_phone", "org_phone2",
                  "org_email", "org_website", "ein"]


class ReceiptForm(forms.ModelForm):
    next_number = forms.IntegerField(label=_l("Next receipt number"), min_value=1)

    class Meta:
        model = DonSettings
        fields = ["receipt_prefix", "methods", "receipt_thanks", "no_goods", "tax_intro", "tax_no_goods", "tax_closing",
                  "sms_receipt", "rate_family", "rate_single", "rate_reduced", "death_notify_phone", "portal_enabled"]
        widgets = {k: forms.Textarea(attrs={"rows": 5}) for k in ["receipt_thanks", "tax_intro", "tax_closing"]} | {
            k: forms.Textarea(attrs={"rows": 3}) for k in ["no_goods", "tax_no_goods", "methods"]}

    def clean_next_number(self):
        n = self.cleaned_data["next_number"]
        from ..models import Donation
        from ..services import core

        if Donation.objects.filter(series="", number=n).exists() or n in core.deleted_numbers():
            raise forms.ValidationError(_("Receipt #%(n)s is already used. Numbers are never reused.") % {"n": n})
        return n


class SignerForm(forms.ModelForm):
    signature_file = forms.FileField(label=_l("Signature picture (PNG with a clear background works best)"), required=False)

    class Meta:
        model = Signer
        fields = ["name", "title", "is_active", "is_default"]


class FundForm(forms.ModelForm):
    class Meta:
        model = Fund
        fields = ["name", "parent", "deductible", "restricted", "is_membership", "is_active", "sort_order"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        qs = Fund.objects.filter(parent__isnull=True)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        self.fields["parent"].queryset = qs
        self.fields["parent"].required = False
        self.fields["sort_order"].required = False


TABS = [("org", _l("Organization")), ("signers", _l("Signers")), ("funds", _l("Funds")), ("receipts", _l("Receipts and rates")),
        ("lists", _l("Automatic lists")), ("import", _l("Import")),
        ("fundraising", _l("Fundraising"))]


@need("don_admin")
def settings_view(request, tab="org"):
    if tab == "import":
        return redirect("don_import")
    if tab == "fundraising":
        return redirect("fundraising_settings")
    s = DonSettings.get()
    ctx = {"nav": "don_settings", "tab": tab, "tabs": TABS, "s": s}
    if tab == "org":
        form = OrgForm(request.POST or None, request.FILES or None, instance=s)
        if request.method == "POST" and form.is_valid():
            try:
                for fld in ("logo", "seal"):
                    url = _image_data_url(request.FILES.get(f"{fld}_file"))
                    if url:
                        setattr(s, fld, url)
                    if request.POST.get(f"{fld}_clear"):
                        setattr(s, fld, "")
            except forms.ValidationError as e:
                form.add_error(None, e)
            else:
                form.save()
                s.save()
                messages.success(request, _("Saved."))
                return redirect("don_settings_tab", tab="org")
        ctx["form"] = form
    elif tab == "receipts":
        counter, _c = ReceiptCounter.objects.get_or_create(pk=1)
        form = ReceiptForm(request.POST or None, instance=s, initial={"next_number": core.peek_next_number()})
        if request.method == "POST" and form.is_valid():
            form.save()
            if form.cleaned_data["next_number"] != counter.next_number:
                counter.next_number = form.cleaned_data["next_number"]
                counter.save()
                Activity.log(request.user, "receipt_counter", "", str(counter.next_number))
            messages.success(request, _("Saved."))
            return redirect("don_settings_tab", tab="receipts")
        ctx["form"] = form
    elif tab == "signers":
        ctx["signers"] = Signer.objects.all()
    elif tab == "funds":
        used = dict(Fund.objects.annotate(n=Count("lines")).values_list("pk", "n"))
        ctx["funds"] = [(f, used.get(f.pk, 0)) for f in Fund.tree(include_inactive=True)]
    elif tab == "lists":
        ctx["lists"] = AutoList.objects.select_related("contact_list", "fund")
        ctx["rules"] = AutoList.Rule.choices
        ctx["funds"] = Fund.tree()
    return render(request, "donacije/settings.html", ctx)


@need("don_admin")
def signer_edit(request, pk=None):
    obj = get_object_or_404(Signer, pk=pk) if pk else Signer()
    form = SignerForm(request.POST or None, request.FILES or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        try:
            url = _image_data_url(request.FILES.get("signature_file"))
        except forms.ValidationError as e:
            form.add_error("signature_file", e)
        else:
            obj = form.save(commit=False)
            if url:
                from ..services.images import transparent_signature

                obj.signature = transparent_signature(url)
            if request.POST.get("signature_clear"):
                obj.signature = ""
            obj.save()
            if obj.is_default:
                Signer.objects.exclude(pk=obj.pk).update(is_default=False)
            messages.success(request, _("Saved."))
            return redirect("don_settings_tab", tab="signers")
    return render(request, "donacije/signer_form.html", {"nav": "don_settings", "form": form, "obj": obj})


@need("don_admin")
def fund_edit(request, pk=None):
    obj = get_object_or_404(Fund, pk=pk) if pk else Fund(parent_id=request.GET.get("parent") or None)
    form = FundForm(request.POST or None, instance=obj)
    if request.method == "POST":
        if request.POST.get("delete") and obj.pk:
            try:
                obj.delete()
                messages.success(request, _("Fund deleted."))
            except ProtectedError:
                messages.error(request, _("This fund has donations or sub-funds, so it can't be deleted. Turn off “Active” instead."))
            return redirect("don_settings_tab", tab="funds")
        if form.is_valid():
            f = form.save(commit=False)
            f.sort_order = f.sort_order or 0
            if f.parent_id and Fund.objects.filter(parent=f).exists() and f.pk:
                form.add_error("parent", _("A fund that has sub-funds can't become a sub-fund."))
            else:
                f.save()
                messages.success(request, _("Saved."))
                return redirect("don_settings_tab", tab="funds")
    return render(request, "donacije/fund_form.html", {"nav": "don_settings", "form": form, "obj": obj})


@need("don_admin")
@require_POST
def autolist_action(request):
    act = request.POST.get("action")
    if act == "defaults":
        autolists.ensure_defaults()
        messages.success(request, _("The standard lists are ready in Poruke."))
    elif act == "create":
        rule = request.POST.get("rule")
        if rule in dict(AutoList.Rule.choices):
            fund = Fund.objects.filter(pk=request.POST.get("fund") or 0).first()
            if rule == AutoList.Rule.FUND_DONORS and not fund:
                messages.error(request, _("Choose the fund."))
            else:
                al = autolists.create(rule, fund=fund, year_offset=int(request.POST.get("year_offset") or 0))
                messages.success(request, _("Created list “%(n)s” with %(c)s phones.") % {"n": al.contact_list.name, "c": al.people_count})
    elif act == "sync":
        autolists.sync_all()
        messages.success(request, _("Lists updated."))
    elif act == "delete":
        al = get_object_or_404(AutoList, pk=request.POST.get("pk"))
        name = al.contact_list.name
        al.contact_list.delete()
        messages.success(request, _("Deleted list “%(n)s”. Sent messages stay in history.") % {"n": name})
    return redirect("don_settings_tab", tab="lists")


# ---------- imports ----------

@need("don_admin")
def import_upload(request):
    if request.method == "POST":
        f = request.FILES.get("file")
        kind = request.POST.get("kind", "donations")
        if not f:
            messages.error(request, _("Choose a file."))
        elif f.size > 40 * 1024 * 1024:
            messages.error(request, _("The file is too large (max 40 MB)."))
        else:
            b = ImportBatch.objects.create(kind=kind if kind in ("donations", "people") else "donations", file_name=f.name[:200],
                                           data=f.read(), created_by=request.user)
            try:
                imports.prepare(b)
            except Exception as e:  # noqa: BLE001 - show the reason to the user
                b.delete()
                messages.error(request, _("Couldn't read the file: %(e)s") % {"e": e})
                return redirect("don_import")
            return redirect("don_import_map", pk=b.pk)
    from django.db.models import Count

    recent = ImportBatch.objects.defer("data").annotate(on_site=Count("donations"))[:15]
    return render(request, "donacije/import_upload.html", {"nav": "don_settings", "tab": "import", "tabs": TABS, "recent": recent})


@need("don_admin")
def import_map(request, pk):
    b = get_object_or_404(ImportBatch, pk=pk)
    if b.done:
        return render(request, "donacije/import_done.html", {"nav": "don_settings", "b": b})
    if b.kind == "qb_customers":
        return _customers_map(request, b)
    if b.kind == "mekteb":
        return _mekteb_map(request, b)
    fields = imports.PEOPLE_FIELDS if b.kind == "people" else imports.DON_FIELDS
    if request.method == "POST" and request.POST.get("go") == "continue" and b.kind != "people":
        return _commit_part(request, b)
    if request.method == "POST":
        if b.kind != "qb_sales":
            mapping = {}
            for key, _label in fields:
                v = request.POST.get(f"map_{key}", "")
                if v != "":
                    mapping[key] = int(v)
            b.mapping = mapping
        opts = dict(b.options or {})
        opts["numbers"] = request.POST.get("numbers", opts.get("numbers", _default_numbers(b)))
        opts["default_method"] = request.POST.get("default_method", "Unspecified")
        b.options = opts
        b.save()
        if request.POST.get("go") == "commit":
            try:
                if b.kind == "people":
                    made, upd = imports.commit_people(b, request.user)
                    messages.success(request, _("Imported: %(a)s new households, %(b)s updated.") % {"a": made, "b": upd})
                else:
                    return _commit_part(request, b)
            except Exception as e:  # noqa: BLE001
                messages.error(request, _("Nothing was imported: %(e)s") % {"e": e})
                return redirect("don_import_map", pk=b.pk)
            return redirect("don_import_map", pk=b.pk)
        return redirect("don_import_map", pk=b.pk)
    preview = None
    missing = []
    if b.kind == "people":
        if "name" not in (b.mapping or {}) and not ({"first_name", "last_name"} & set(b.mapping or {})):
            missing.append(_("Name"))
        if not missing:
            plan = imports.plan_people(b)
            preview = {"create": plan["create"][:10], "n_create": len(plan["create"]), "n_update": len(plan["update"]),
                       "errors": plan["errors"][:40], "n_errors": len(plan["errors"])}
    else:
        if b.kind != "qb_sales":
            for k in ("date", "amount"):
                if k not in (b.mapping or {}):
                    missing.append(dict(fields)[k])
        if not missing:
            preview = imports.summary(imports.plan_donations(b))
    sample = []
    if b.kind != "qb_sales":
        rows = imports.read_rows(b.data, b.file_name)
        hi = (b.options or {}).get("header_row", 0)
        sample = rows[hi + 1:hi + 6]
    return render(request, "donacije/import_map.html", {
        "nav": "don_settings", "b": b, "fields": fields, "preview": preview, "missing": missing, "sample": sample,
        "methods": DonSettings.get().method_list, "numbers": (b.options or {}).get("numbers", _default_numbers(b)),
        "default_method": (b.options or {}).get("default_method", "Unspecified"),
    })


IMPORT_PART = 4000   # receipts saved per request, so no request runs long


def _default_numbers(b):
    return "keep" if b.kind == "qb_sales" or "receipt" in (b.mapping or {}) else "new"


def _commit_part(request, b):
    try:
        n, remaining = imports.commit_donations(b, request.user, limit=IMPORT_PART)
    except Exception as e:  # noqa: BLE001
        messages.error(request, _("Import stopped: %(e)s. Receipts saved so far stay; press Import again to continue.") % {"e": e})
        return redirect("don_import_map", pk=b.pk)
    b.refresh_from_db()
    if remaining:
        done = (b.options or {}).get("imported", 0)
        return render(request, "donacije/import_progress.html", {"nav": "don_settings", "b": b, "done": done, "remaining": remaining,
                                                                 "pct": int(done * 100 / (done + remaining))})
    messages.success(request, _("Imported %(n)s receipts.") % {"n": (b.options or {}).get("imported", n)})
    return redirect("don_import_map", pk=b.pk)


def _customers_map(request, b):
    from collections import Counter

    from ..services import qb_customers as qbc

    if request.method == "POST":
        b.options = dict(b.options or {}, inactive=bool(request.POST.get("inactive")))
        b.save()
        if request.POST.get("go") == "commit":
            try:
                made, upd = imports.commit_customers(b, request.user)
                messages.success(request, _("Imported: %(a)s new households, %(b)s updated.") % {"a": made, "b": upd})
            except Exception as e:  # noqa: BLE001
                messages.error(request, _("Nothing was imported: %(e)s") % {"e": e})
        return redirect("don_import_map", pk=b.pk)
    recs, issues = imports.customer_plan(b)
    counts = Counter(i[1] for i in issues)
    return render(request, "donacije/import_customers.html", {
        "nav": "don_settings", "b": b, "st": qbc.stats(recs), "counts": sorted(counts.items(), key=lambda kv: -kv[1]),
        "sample": recs[:25], "issues": [i for i in issues if not i[1].startswith(("Nema kontakta", "Isti telefon"))][:60],
        "inactive": (b.options or {}).get("inactive", True), "clean": (b.options or {}).get("format") == "clean",
    })


def _mekteb_map(request, b):
    from ..services import mekteb

    rows = imports.read_rows(b.data, b.file_name)
    if request.method == "POST" and request.POST.get("go") == "commit":
        try:
            done = mekteb.apply(rows, request.POST.getlist("c"), request.user)
        except Exception as e:  # noqa: BLE001
            messages.error(request, _("Nothing was imported: %(e)s") % {"e": e})
            return redirect("don_import_map", pk=b.pk)
        b.done = True
        b.result = {"created": done.get("new", 0), "updated": sum(v for k, v in done.items() if k != "new"), **done}
        b.save(update_fields=["done", "result"])
        messages.success(request, _("Done: %(k)s children added, %(p)s parents added, %(c)s contact details and %(a)s addresses updated, %(n)s new households.")
                         % {"k": done.get("add_child", 0), "p": done.get("add_parent", 0),
                            "c": done.get("phone", 0) + done.get("email", 0) + done.get("dob", 0), "a": done.get("address", 0),
                            "n": done.get("new", 0)})
        return redirect("don_import_map", pk=b.pk)
    fams = mekteb.plan(rows)
    show = request.GET.get("show", "")
    return render(request, "donacije/import_mekteb.html", {
        "nav": "don_settings", "b": b, "st": mekteb.summary(fams), "show": show,
        "matched": [f for f in fams if f["h"] and f["changes"]],
        "nothing": sum(1 for f in fams if f["h"] and not f["changes"]),
        "unmatched": [f for f in fams if not f["h"]],
    })


@need("don_admin")
def import_undo(request, pk):
    """Undo an import: delete every receipt it created (e.g. an import made with a wrong setting or an old version)."""
    b = get_object_or_404(ImportBatch.objects.defer("data"), pk=pk)
    info = imports.batch_on_site(b)
    if request.method == "POST" and request.POST.get("sure") == "1" and info["n"]:
        n = imports.undo_batch(b, request.user)
        try:
            from sigurnost.alerts import record

            record("import_undone", _("Import undone: %(n)s receipts from “%(f)s” deleted. The file is kept and can be imported again.")
                   % {"n": n, "f": b.file_name}, request=request, text=True)
        except ImportError:
            pass
        messages.success(request, _("Deleted %(n)s receipts from the import “%(f)s”. To bring the receipts back correctly, import the file again.")
                         % {"n": n, "f": b.file_name})
        return redirect("don_import")
    sample = (Donation.objects.filter(import_batch=b).select_related("household").prefetch_related("lines__fund")
              .order_by("date", "series", "number")[:15])
    return render(request, "donacije/import_undo.html", {"nav": "don_settings", "b": b, "info": info, "sample": sample})


@need("don_admin")
def import_review_xlsx(request, pk):
    from django.http import HttpResponse

    from ..services import qb_customers as qbc

    b = get_object_or_404(ImportBatch, pk=pk, kind="qb_customers")
    recs, issues = imports.customer_plan(b)
    resp = HttpResponse(qbc.to_xlsx(recs, issues), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="Donatori-za-uvoz.xlsx"'
    return resp
