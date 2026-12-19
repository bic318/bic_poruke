import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..forms import ContactListForm
from ..models import AppSettings, AuditLog, Contact, ContactList, Membership, Message
from ..permissions import can_manage_list, is_admin, require_admin
from ..services.defaults import default_list, ensure_default_list
from ..services.phones import try_normalize


def lists_home(request):
    if not request.user.is_authenticated:
        from django.contrib.auth.views import LoginView

        return LoginView.as_view()(request)  # the home page doubles as the sign-in page
    s = AppSettings.get()
    lists = ContactList.objects.annotate(
        active=Count("memberships", filter=Q(memberships__contact__status=Contact.Status.ACTIVE)),
        opted_out=Count("memberships", filter=Q(memberships__contact__status=Contact.Status.OPTED_OUT)),
        total=Count("memberships"),
    ).order_by("-is_active", "name")
    from ..hooks import visible_lists

    lists = visible_lists(request.user, lists)
    last_msgs = {}
    for msg in Message.objects.filter(kind=Message.Kind.BROADCAST).exclude(status=Message.Status.DRAFT).prefetch_related("include_lists")[:200]:
        for lst in msg.include_lists.all():
            last_msgs.setdefault(lst.pk, msg)
    for lst in lists:
        lst.last_message = last_msgs.get(lst.pk)
    ctx = {
        "lists": lists,
        "n_active": Contact.objects.filter(status=Contact.Status.ACTIVE).exclude(opt_in_source="").count(),
        "n_opted_out": Contact.objects.filter(status=Contact.Status.OPTED_OUT).count(),
        "settings": s,
        "is_admin": is_admin(request.user),
        "nav": "lists",
    }
    return render(request, "poruke/lists.html", ctx)


@login_required
def list_edit(request, pk=None):
    require_admin(request.user)
    lst = get_object_or_404(ContactList, pk=pk) if pk else None
    form = ContactListForm(request.POST or None, instance=lst)
    if request.method == "POST" and form.is_valid():
        lst = form.save()
        AuditLog.log(request.user, "list_edit" if pk else "list_new", lst.name)
        messages.success(request, _("Saved “%(name)s”.") % {"name": lst.name})
        return redirect("list_detail", pk=lst.pk)
    return render(request, "poruke/list_form.html", {"form": form, "lst": lst, "nav": "lists"})


@login_required
def list_delete(request, pk):
    """Delete a list. Its people stay in Contacts; anyone left on no list goes to the default list."""
    require_admin(request.user)
    lst = get_object_or_404(ContactList, pk=pk)
    default = default_list()
    if default and default.pk == lst.pk:
        messages.error(request, _("“%(name)s” is the default list, so it can't be deleted. Choose another default list in Settings first.") % {"name": lst.name})
        return redirect("list_edit", pk=lst.pk)
    member_ids = list(Membership.objects.filter(contact_list=lst).values_list("contact_id", flat=True))
    only_here = (Contact.objects.filter(pk__in=member_ids).annotate(n=Count("memberships")).filter(n=1).count())
    if request.method == "POST":
        name = lst.name
        with transaction.atomic():
            for m in Message.objects.filter(Q(include_lists=lst) | Q(exclude_lists=lst)).distinct():
                gone = dict(m.deleted_lists or {})
                side = "in" if m.include_lists.filter(pk=lst.pk).exists() else "out"
                gone[side] = gone.get(side, []) + [name]
                Message.objects.filter(pk=m.pk).update(deleted_lists=gone)
            lst.delete()
            moved = ensure_default_list(member_ids)
        AuditLog.log(request.user, "list_delete", f"{name} ({len(member_ids)} members, {moved} moved to default)")
        text = _("Deleted the list “%(name)s”. Its %(n)s people are still in Contacts.") % {"name": name, "n": len(member_ids)}
        if moved:
            text += " " + _("%(n)s of them were on no other list and were put on %(default)s.") % {"n": moved, "default": default.name}
        messages.success(request, text)
        return redirect("lists")
    ctx = {"lst": lst, "n_members": len(member_ids), "only_here": only_here, "default": default,
           "n_messages": Message.objects.filter(Q(include_lists=lst) | Q(exclude_lists=lst)).distinct().count(),
           "nav": "lists"}
    return render(request, "poruke/list_delete.html", ctx)


@login_required
def list_detail(request, pk):
    from ..hooks import visible_lists

    lst = get_object_or_404(visible_lists(request.user, ContactList.objects.all()), pk=pk)
    q = request.GET.get("q", "").strip()
    members = Membership.objects.filter(contact_list=lst).select_related("contact").order_by(
        "contact__last_name_key", "contact__first_name"
    )
    if q:
        from ..services.phones import digits_only
        from ..services.text import ascii_fold

        d = digits_only(q)
        members = members.filter(contact__phone__contains=d) if len(d) >= 3 else members.filter(
            contact__last_name_key__contains=ascii_fold(q).lower()
        )
    ctx = {"lst": lst, "members": members[:500], "q": q, "count": members.count(),
           "can_manage": can_manage_list(request.user, lst), "is_admin": is_admin(request.user), "nav": "lists"}
    return render(request, "poruke/list_detail.html", ctx)


@login_required
@require_POST
def list_add_member(request, pk):
    lst = get_object_or_404(ContactList, pk=pk)
    if not can_manage_list(request.user, lst):
        messages.error(request, _("You can't change this list."))
        return redirect("list_detail", pk=pk)
    phone, why = try_normalize(request.POST.get("phone"))
    if not phone:
        messages.error(request, _("Phone number: %(why)s.") % {"why": why})
        return redirect("list_detail", pk=pk)
    contact = Contact.objects.filter(phone=phone).first()
    if contact is None:
        messages.info(request, _("That number isn't a contact yet. Add them first, with how they agreed to get texts."))
        return redirect(f"/contacts/new/?phone={phone}&list={lst.pk}")
    Membership.objects.get_or_create(contact=contact, contact_list=lst, defaults={
        "source": Membership.Source.ADMIN, "source_detail": _("Added by %(user)s") % {"user": request.user.get_username()}})
    AuditLog.log(request.user, "member_add", f"{contact.phone} -> {lst.name}")
    messages.success(request, _("Added %(name)s to %(list)s.") % {"name": contact.display_name, "list": lst.name})
    return redirect("list_detail", pk=pk)


@login_required
def list_export(request, pk):
    require_admin(request.user)
    lst = get_object_or_404(ContactList, pk=pk)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{lst.name}.csv"'
    w = csv.writer(resp)
    w.writerow(["phone", "first_name", "last_name", "email", "status", "opt_in_source", "joined", "lists"])
    for m in Membership.objects.filter(contact_list=lst).select_related("contact"):
        c = m.contact
        w.writerow([c.phone, c.first_name, c.last_name, c.email, c.status, c.opt_in_source,
                    m.joined_at.date().isoformat(), lst.name])
    AuditLog.log(request.user, "export", lst.name)
    return resp
