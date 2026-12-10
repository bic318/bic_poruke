from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, IntegerField, Prefetch, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..forms import ContactForm
from ..models import AuditLog, Contact, ContactList, Inbound, Membership, Recipient
from ..permissions import can_manage_list, can_send, is_admin, require_admin, require_sender
from ..services.defaults import default_list, ensure_default_list
from ..services.phones import digits_only
from ..services.text import ascii_fold

PAGE_SIZE = 100


# Status filter: several can be ticked at once (shown OR-ed together)
STATUS_FILTERS = {
    "active": Q(status=Contact.Status.ACTIVE) & ~Q(opt_in_source=""),
    "no_consent": Q(status=Contact.Status.ACTIVE, opt_in_source=""),
    "opted_out": Q(status=Contact.Status.OPTED_OUT),
    "invalid": Q(status=Contact.Status.INVALID),
}


def _search(qs, q):
    q = (q or "").strip()
    if not q:
        return qs
    digits = digits_only(q)
    looks_like_phone = len(digits) >= 3 and len(digits) >= len(q.replace(" ", "").replace("(", "").replace(")", "")
                                                              .replace("-", "").replace("+", "").replace(".", ""))
    if looks_like_phone:
        return qs.filter(phone__contains=digits)
    # Name: every word must match the first or last name, with or without č ć š ž đ (e.g. "emir begic", "Dženana")
    for word in q.split():
        folded = ascii_fold(word).lower()
        qs = qs.filter(Q(first_name__icontains=word) | Q(last_name__icontains=word)
                       | Q(last_name_key__contains=folded) | Q(first_name__icontains=folded))
    return qs


@login_required
def contact_list(request):
    q = request.GET.get("q", "")
    sort = request.GET.get("sort", "last")
    direction = request.GET.get("dir", "asc")
    statuses = [s for s in request.GET.getlist("status") if s in STATUS_FILTERS]
    list_ids = request.GET.getlist("list")
    selected_id = request.GET.get("c")
    all_lists = list(ContactList.objects.order_by("-is_active", "name"))
    chosen_lists = {str(lst.pk) for lst in all_lists} & set(list_ids)
    no_list = "none" in list_ids

    qs = Contact.objects.prefetch_related(Prefetch("memberships", queryset=Membership.objects.select_related("contact_list")))
    counts = {
        "all": Contact.objects.count(),
        "active": Contact.objects.filter(STATUS_FILTERS["active"]).count(),
        "no_consent": Contact.objects.filter(STATUS_FILTERS["no_consent"]).count(),
        "opted_out": Contact.objects.filter(status=Contact.Status.OPTED_OUT).count(),
        "invalid": Contact.objects.filter(status=Contact.Status.INVALID).count(),
    }
    if statuses:
        cond = Q()
        for s in statuses:
            cond |= STATUS_FILTERS[s]
        qs = qs.filter(cond)
    if chosen_lists or no_list:
        cond = Q(memberships__contact_list_id__in=chosen_lists) if chosen_lists else Q()
        if no_list:
            cond |= Q(memberships__isnull=True)
        qs = qs.filter(cond).distinct()
    qs = _search(qs, q)
    desc = direction == "desc"
    if sort == "phone":
        qs = qs.order_by("-phone" if desc else "phone")
    else:
        qs = qs.annotate(no_name=Case(When(last_name_key="", then=Value(1)), default=Value(0),
                                      output_field=IntegerField()))
        order = ["no_name", "-last_name_key", "-first_name"] if desc else ["no_name", "last_name_key", "first_name"]
        qs = qs.order_by(*order, "phone")
    page = Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))

    base = {"q": q, "status": statuses, "list": sorted(chosen_lists) + (["none"] if no_list else [])}

    def sort_url(key):
        new_dir = "desc" if (sort == key and not desc) else "asc"
        return "?" + urlencode({**base, "sort": key, "dir": new_dir}, doseq=True)

    def keep(**extra):
        return "?" + urlencode({**base, "sort": sort, "dir": direction, **extra}, doseq=True)

    selected = None
    if selected_id:
        selected = _detail(request, get_object_or_404(Contact, pk=selected_id))

    ctx = {
        "page": page, "q": q, "sort": sort, "desc": desc, "statuses": statuses, "counts": counts,
        "all_lists": all_lists, "chosen_lists": chosen_lists, "no_list": no_list,
        "chosen_names": [lst.name for lst in all_lists if str(lst.pk) in chosen_lists],
        "filtered": bool(q or statuses or chosen_lists or no_list),
        "sort_last_url": sort_url("last"), "sort_phone_url": sort_url("phone"),
        "clear_url": "?" + urlencode({"sort": sort, "dir": direction}),
        "row_url": keep(page=page.number) + "&c=",
        "sel": selected, "selected_id": int(selected_id) if selected_id and selected_id.isdigit() else None,
        "is_admin": is_admin(request.user), "can_send": can_send(request.user), "nav": "contacts",
    }
    return render(request, "poruke/contacts.html", ctx)


def _detail(request, c):
    joined = {m.contact_list_id: m for m in c.memberships.all()}
    default = default_list()
    lists = []
    for lst in ContactList.objects.filter(is_active=True):
        m = joined.get(lst.pk)
        if m and c.status == Contact.Status.ACTIVE and c.opt_in_source:
            state, label = "on", _("Receiving")
        elif m and c.status == Contact.Status.OPTED_OUT:
            state, label = "paused", _("Paused · opted out")
        elif m and c.status == Contact.Status.INVALID:
            state, label = "paused", _("Paused · bad number")
        elif m:
            state, label = "paused", _("Paused · no consent")
        else:
            state, label = "off", _("Not on list")
        locked = bool(m) and lst == default and len(joined) == 1
        lists.append({"list": lst, "m": m, "state": state, "label": label, "locked": locked,
                      "is_default": lst == default, "can_manage": can_manage_list(request.user, lst)})
    recent = c.received.select_related("message").order_by("-created_at")[:8]
    return {"c": c, "lists": lists, "recent": recent,
            "inbound_count": Inbound.objects.filter(phone=c.phone).count()}


@login_required
def contact_edit(request, pk=None):
    c = get_object_or_404(Contact, pk=pk) if pk else None
    if c is None:
        require_sender(request.user)
    else:
        require_admin(request.user)
    old_phone = c.phone if c else None
    initial = {"phone": request.GET.get("phone", "")} if c is None else None
    form = ContactForm(request.POST or None, instance=c, initial=initial)
    if request.method == "POST" and form.is_valid():
        contact = form.save(commit=False)
        if old_phone and contact.phone != old_phone and contact.status == Contact.Status.INVALID:
            contact.status = Contact.Status.ACTIVE
            contact.failure_count = 0
            contact.status_note = _("Number corrected")
        contact.save()
        list_id = request.GET.get("list")
        if c is None and list_id:
            lst = ContactList.objects.filter(pk=list_id).first()
            if lst and can_manage_list(request.user, lst):
                Membership.objects.get_or_create(contact=contact, contact_list=lst, defaults={
                    "source": Membership.Source.ADMIN, "source_detail": _("Added by %(user)s") % {"user": request.user.get_username()}})
        ensure_default_list([contact])
        AuditLog.log(request.user, "contact_edit" if c else "contact_new", contact.phone)
        messages.success(request, _("Contact saved."))
        return redirect(f"/contacts/?c={contact.pk}&q={contact.last_name or contact.phone[-4:]}")
    return render(request, "poruke/contact_form.html", {"form": form, "c": c, "nav": "contacts"})


@login_required
@require_POST
def contact_membership(request, pk, list_pk):
    c = get_object_or_404(Contact, pk=pk)
    lst = get_object_or_404(ContactList, pk=list_pk)
    back = request.POST.get("next") or f"/contacts/?c={c.pk}"
    if not can_manage_list(request.user, lst):
        messages.error(request, _("You can't change this list."))
        return redirect(back)
    if request.POST.get("action") == "add":
        Membership.objects.get_or_create(contact=c, contact_list=lst, defaults={
            "source": Membership.Source.ADMIN, "source_detail": _("Added by %(user)s") % {"user": request.user.get_username()}})
        AuditLog.log(request.user, "member_add", f"{c.phone} -> {lst.name}")
    else:
        only_default = (lst == default_list() and not c.memberships.exclude(contact_list=lst).exists())
        if only_default:
            messages.info(request, _("%(name)s stays on %(list)s: everyone must be on at least one list, and %(list)s is the default list.")
                          % {"name": c.display_name, "list": lst.name})
            return redirect(back)
        Membership.objects.filter(contact=c, contact_list=lst).delete()
        AuditLog.log(request.user, "member_remove", f"{c.phone} -x {lst.name}")
        if ensure_default_list([c]):
            messages.info(request, _("%(name)s is on no other list, so they were put on %(list)s.")
                          % {"name": c.display_name, "list": default_list().name})
    return redirect(back)


@login_required
@require_POST
def contact_opt_out(request, pk):
    require_admin(request.user)
    c = get_object_or_404(Contact, pk=pk)
    c.opt_out(_("Marked opted out by %(user)s") % {"user": request.user.get_username()})
    AuditLog.log(request.user, "opt_out", c.phone)
    messages.success(request, _("%(name)s won't get any more texts. Only they can opt back in by texting START.") % {"name": c.display_name})
    return redirect(f"/contacts/?c={c.pk}")


@login_required
def contact_delete(request, pk):
    """Delete a contact completely: memberships, replies and their rows in sent messages."""
    require_admin(request.user)
    c = get_object_or_404(Contact, pk=pk)
    replies = Inbound.objects.filter(phone=c.phone)
    received = Recipient.objects.filter(contact=c) | Recipient.objects.filter(phone=c.phone)
    if request.method == "POST":
        name, last4 = c.display_name, c.phone[-4:]
        with transaction.atomic():
            received.delete()
            replies.delete()
            c.delete()  # memberships go with it
        AuditLog.log(request.user, "contact_delete", f"…{last4}")
        messages.success(request, _("%(name)s was deleted completely.") % {"name": name})
        return redirect("contacts")
    ctx = {"c": c, "n_lists": c.memberships.count(), "n_received": received.count(), "n_replies": replies.count(),
           "nav": "contacts"}
    return render(request, "poruke/contact_delete.html", ctx)
