from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Permission, User
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l

from .perms import MODULES


def _require_superuser(user):
    if not user.is_superuser:
        raise PermissionDenied(_("Only the administrator can manage users."))


class UserForm(forms.Form):
    username = forms.CharField(label=_l("Username"), max_length=150)
    first_name = forms.CharField(label=_l("First name"), max_length=150, required=False)
    last_name = forms.CharField(label=_l("Last name"), max_length=150, required=False)
    email = forms.EmailField(label="Email", required=False)
    password = forms.CharField(label=_l("New password"), required=False, widget=forms.PasswordInput(render_value=False),
                               help_text=_l("At least 10 characters. Leave empty to keep the current password."))
    is_active = forms.BooleanField(label=_l("Can sign in"), required=False, initial=True)
    is_superuser = forms.BooleanField(label=_l("Administrator: sees and manages everything, including users"), required=False)
    is_staff = forms.BooleanField(label=_l("Poruke administrator: settings, imports, all lists"), required=False)

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        if instance is None:
            self.fields["password"].help_text = _l("At least 10 characters.")

    def clean_username(self):
        name = self.cleaned_data["username"].strip()
        clash = User.objects.filter(username__iexact=name)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(_("That username is taken."))
        return name

    def clean_password(self):
        pw = self.cleaned_data.get("password") or ""
        if self.instance is None and not pw:
            raise forms.ValidationError(_("Set a password for the new user."))
        if pw and len(pw) < 10:
            raise forms.ValidationError(_("At least 10 characters."))
        return pw


def _groups(user=None):
    have = set(user.user_permissions.filter(content_type__app_label="pristup").values_list("codename", flat=True)) if user else set()
    return [{"key": key, "label": label, "items": [{"key": k, "label": lab, "on": k in have} for k, lab in items]}
            for key, label, items in MODULES]


@login_required
def user_list(request):
    _require_superuser(request.user)
    users = User.objects.order_by("-is_active", "username").prefetch_related("user_permissions")
    rows = []
    for u in users:
        have = {p.codename for p in u.user_permissions.all() if p.content_type.app_label == "pristup"}
        labels = []
        if u.is_superuser:
            labels.append(_("Administrator"))
        else:
            if u.is_staff:
                labels.append(_("Poruke administrator"))
            for _key, mlabel, items in MODULES:
                n = sum(1 for k, _x in items if k in have)
                if n:
                    labels.append(f"{mlabel} ({n}/{len(items)})")
        rows.append({"u": u, "labels": labels})
    return render(request, "pristup/users.html", {"rows": rows, "nav": "users"})


@login_required
def user_edit(request, pk=None):
    _require_superuser(request.user)
    u = get_object_or_404(User, pk=pk) if pk else None
    initial = {}
    if u:
        initial = {"username": u.username, "first_name": u.first_name, "last_name": u.last_name, "email": u.email,
                   "is_active": u.is_active, "is_superuser": u.is_superuser, "is_staff": u.is_staff}
    form = UserForm(request.POST or None, instance=u, initial=initial)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        if u is not None and u == request.user and not d["is_superuser"]:
            messages.error(request, _("You can't remove your own administrator rights."))
            return redirect("pristup_user_edit", pk=u.pk)
        was_admin = bool(u and u.is_superuser)
        u = u or User()
        for f in ("username", "first_name", "last_name", "email", "is_active", "is_superuser", "is_staff"):
            setattr(u, f, d[f])
        if d["password"]:
            u.set_password(d["password"])
        u.save()
        chosen = [k for k in request.POST.getlist("perm")]
        perms = Permission.objects.filter(content_type__app_label="pristup", codename__in=chosen)
        others = u.user_permissions.exclude(content_type__app_label="pristup")
        u.user_permissions.set(list(others) + list(perms))
        if d["is_superuser"] and not was_admin:
            _alert("admin_granted", _("“%(u)s” was made an administrator.") % {"u": u.username}, request)
        messages.success(request, _("Saved user %(name)s.") % {"name": u.username})
        return redirect("pristup_users")
    return render(request, "pristup/user_form.html", {"form": form, "u": u, "groups": _groups(u), "nav": "users",
                                                      "footprint": _footprint(u) if u else [],
                                                      "can_delete": _delete_block(request.user, u) is None if u else False,
                                                      "delete_block": _delete_block(request.user, u) if u else ""})


def _footprint(u):
    """What carries this user's name (it stays; only the name becomes empty if the user is deleted)."""
    from django.apps import apps

    out = []
    for label, model, field, text in (("donacije", "Donation", "created_by", _l("receipts entered")),
                                      ("poruke", "Message", "created_by", _l("messages sent")),
                                      ("kalendar", "Event", "created_by", _l("calendar events added")),
                                      ("donacije", "Activity", "user", _l("activity log entries"))):
        try:
            n = apps.get_model(label, model).objects.filter(**{field: u}).count()
        except LookupError:
            continue
        if n:
            out.append((n, text))
    return out


def _delete_block(me, u):
    """Why this user can't be deleted, or None."""
    if u == me:
        return _("You can't delete your own user.")
    if u.is_superuser and not User.objects.filter(is_superuser=True, is_active=True).exclude(pk=u.pk).exists():
        return _("This is the only administrator. Make someone else administrator first.")
    return None


@login_required
@require_POST
def user_delete(request, pk):
    """Administrators only. Receipts, messages and logs stay; the user's name on them becomes empty."""
    _require_superuser(request.user)
    u = get_object_or_404(User, pk=pk)
    why = _delete_block(request.user, u)
    if why:
        messages.error(request, why)
        return redirect("pristup_user_edit", pk=u.pk)
    if request.POST.get("confirm", "").strip() != u.username:
        messages.error(request, _("Type the username exactly to confirm deleting it."))
        return redirect("pristup_user_edit", pk=u.pk)
    name = u.username
    u.delete()
    _alert("user_deleted", _("User “%(u)s” was deleted.") % {"u": name}, request)
    messages.success(request, _("User %(name)s was deleted.") % {"name": name})
    return redirect("pristup_users")


def _alert(kind, text, request):
    try:
        from sigurnost.alerts import record
    except ImportError:
        return
    record(kind, text, request=request, text=True)


@login_required
def no_access(request):
    return render(request, "pristup/no_access.html", {"nav": ""})
