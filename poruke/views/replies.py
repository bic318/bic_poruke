from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..models import AppSettings, Contact, Inbound, Message, Recipient
from ..permissions import can_send, require_sender
from ..services import links, sender
from ..services.phones import display


def _threads():
    rows = (Inbound.objects.values("phone")
            .annotate(last=Max("received_at"), unread=Count("id", filter=Q(read_at__isnull=True)))
            .order_by("-last")[:200])
    phones = [r["phone"] for r in rows]
    contacts = {c.phone: c for c in Contact.objects.filter(phone__in=phones)}
    last_body = {}
    for ib in Inbound.objects.filter(phone__in=phones).order_by("phone", "-received_at"):
        last_body.setdefault(ib.phone, ib)
    out = []
    for r in rows:
        c = contacts.get(r["phone"])
        ib = last_body.get(r["phone"])
        out.append({
            "phone": r["phone"], "slug": r["phone"].lstrip("+"), "contact": c,
            "name": c.display_name if c and c.has_name else display(r["phone"]),
            "initials": c.initials if c and c.has_name else "#",
            "last": r["last"], "unread": r["unread"],
            "preview": (ib.system_note or ib.body) if ib else "",
        })
    return out


@login_required
def replies(request):
    threads = _threads()
    if threads:
        return redirect("conversation", phone=threads[0]["slug"])
    return render(request, "poruke/replies.html", {"threads": [], "nav": "replies"})


@login_required
def conversation(request, phone):
    phone = "+" + phone.lstrip("+")
    contact = Contact.objects.filter(phone=phone).prefetch_related("memberships__contact_list").first()
    Inbound.objects.filter(phone=phone, read_at__isnull=True).update(read_at=timezone.now(), read_by=request.user)
    items = []
    for ib in Inbound.objects.filter(phone=phone).order_by("-received_at")[:100]:
        items.append({"t": ib.received_at, "dir": "in", "body": ib.body, "media": ib.media_urls, "note": ib.system_note})
    for r in Recipient.objects.filter(phone=phone).select_related("message").prefetch_related("message__picture_links__media").order_by("-created_at")[:100]:
        items.append({"t": r.sent_at or r.created_at, "dir": "out", "body": r.body, "status": r.get_status_display(),
                      "media": [{"url": m.path} for m in r.message.pictures()],
                      "kind": r.message.get_kind_display(), "msg_id": r.message_id})
    items.sort(key=lambda x: x["t"])
    ctx = {
        "threads": _threads(), "phone": phone, "slug": phone.lstrip("+"), "phone_display": display(phone),
        "contact": contact, "items": items[-150:], "can_reply": can_send(request.user),
        "blocked": contact is not None and contact.status == Contact.Status.OPTED_OUT,
        "footer": AppSettings.get().footer, "nav": "replies",
    }
    return render(request, "poruke/replies.html", ctx)


@login_required
@require_POST
def reply(request, phone):
    require_sender(request.user)
    phone = "+" + phone.lstrip("+")
    body = (request.POST.get("body") or "").strip()
    contact = Contact.objects.filter(phone=phone).first()
    s = AppSettings.get()
    if not body:
        messages.error(request, _("Write a reply first."))
    elif contact and contact.status == Contact.Status.OPTED_OUT:
        messages.error(request, _("This person opted out. They must text START before you can reply."))
    elif links.blocked_hosts(body, s.blocked_domains):
        host = links.blocked_hosts(body, s.blocked_domains)[0]
        messages.error(request, _("%(host)s is a short link. Carriers block these.") % {"host": host} + " " + links.fix_hint(host))
    else:
        rec = sender.send_single(phone, body, contact=contact, kind=Message.Kind.REPLY, user=request.user)
        if rec.status == "failed":
            messages.error(request, _("Twilio couldn't send it (%(code)s): %(msg)s") % {"code": rec.error_code, "msg": rec.error_message})
    return redirect("conversation", phone=phone.lstrip("+"))
