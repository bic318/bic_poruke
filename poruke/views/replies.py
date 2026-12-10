from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Max, Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..models import AppSettings, Contact, Inbound, Message, Recipient
from ..permissions import can_send, require_sender
from ..services import links, sender
from ..services.phones import display


RECENT = 5  # messages shown when a conversation is expanded on the list


def _item_in(ib):
    return {"t": ib.received_at, "dir": "in", "body": ib.body, "media": ib.media_urls, "note": ib.system_note}


def _item_out(r):
    return {"t": r.sent_at or r.created_at, "dir": "out", "body": r.body, "status": r.get_status_display(),
            "media": [{"url": m.path} for m in r.message.pictures()],
            "kind": _("One person") if r.message.to_contact_id else r.message.get_kind_display(), "msg_id": r.message_id}


def _history(phone, limit):
    items = [_item_in(ib) for ib in Inbound.objects.filter(phone=phone).order_by("-received_at")[:limit]]
    items += [_item_out(r) for r in Recipient.objects.filter(phone=phone).select_related("message")
              .prefetch_related("message__picture_links__media").order_by("-created_at")[:limit]]
    items.sort(key=lambda x: x["t"])
    return items[-limit:]


def waiting_phones(phones=None):
    """Phones whose latest text still needs an answer: nobody replied to them since, and nobody marked it."""
    texts = Inbound.objects.filter(no_reply_needed=False)
    answers = Recipient.objects.filter(Q(message__kind=Message.Kind.REPLY) | Q(message__to_contact__isnull=False))
    if phones is not None:
        texts = texts.filter(phone__in=phones)
        answers = answers.filter(phone__in=phones)
    last_text = dict(texts.values("phone").annotate(t=Max("received_at")).values_list("phone", "t"))
    last_answer = dict(answers.values("phone").annotate(t=Max("created_at")).values_list("phone", "t"))
    return {ph for ph, t in last_text.items() if not last_answer.get(ph) or last_answer[ph] < t}


def _search(q):
    """Filter on Inbound by contact name or part of the number."""
    q = q.strip()
    digits = "".join(ch for ch in q if ch.isdigit())
    match = Q()
    for word in q.split():
        match &= Q(first_name__icontains=word) | Q(last_name__icontains=word) | Q(last_name_key__icontains=word)
    cond = Q(phone__in=set(Contact.objects.filter(match).values_list("phone", flat=True)))
    if len(digits) >= 3:
        cond |= Q(phone__contains=digits)
    return cond


def _latest_waiting_ids(waiting):
    """For each waiting number, its newest text that still needs an answer."""
    ids, seen = [], set()
    for pk, phone in (Inbound.objects.filter(phone__in=waiting, no_reply_needed=False)
                      .order_by("phone", "-received_at").values_list("pk", "phone")):
        if phone not in seen:
            seen.add(phone)
            ids.append(pk)
    return ids


def _groups(q, show, waiting):
    """Replies grouped under the message they answer, newest activity first."""
    texts = Inbound.objects.all()
    if show == "unread":
        texts = texts.filter(read_at__isnull=True)
    elif show == "waiting":
        texts = texts.filter(pk__in=_latest_waiting_ids(waiting))
    if q.strip():
        texts = texts.filter(_search(q))
    return texts, list(texts.values("in_reply_to").annotate(
        last=Max("received_at"), n=Count("id"), people=Count("phone", distinct=True),
        unread=Count("id", filter=Q(read_at__isnull=True))).order_by("-last"))


def _decorate_groups(texts, rows, waiting):
    waiting_where = dict(Inbound.objects.filter(pk__in=_latest_waiting_ids(waiting)).values_list("phone", "in_reply_to"))
    msgs = Message.objects.in_bulk([r["in_reply_to"] for r in rows if r["in_reply_to"]])
    out = []
    for r in rows:
        key = r["in_reply_to"]
        mine = texts.filter(in_reply_to=key) if key else texts.filter(in_reply_to__isnull=True)
        people = list(mine.values("phone").annotate(last=Max("received_at"), n=Count("id"),
                                                    unread=Count("id", filter=Q(read_at__isnull=True))).order_by("-last"))
        phones = [p["phone"] for p in people]
        contacts = {c.phone: c for c in Contact.objects.filter(phone__in=phones)}
        latest = {}
        for ib in mine.filter(phone__in=phones).order_by("phone", "-received_at"):
            latest.setdefault(ib.phone, ib)
        n_in = dict(Inbound.objects.filter(phone__in=phones).values("phone").annotate(n=Count("id")).values_list("phone", "n"))
        n_out = dict(Recipient.objects.filter(phone__in=phones).values("phone").annotate(n=Count("id")).values_list("phone", "n"))
        rows_people = []
        for p in people:
            c, ib = contacts.get(p["phone"]), latest.get(p["phone"])
            rows_people.append({
                "phone": p["phone"], "slug": p["phone"].lstrip("+"), "contact": c,
                "phone_display": display(p["phone"]),
                "name": c.display_name if c and c.has_name else display(p["phone"]),
                "initials": c.initials if c and c.has_name else "#",
                "last": p["last"], "n": p["n"], "unread": p["unread"], "latest": ib,
                "waiting": p["phone"] in waiting_where and waiting_where[p["phone"]] == key,
                "total": n_in.get(p["phone"], 0) + n_out.get(p["phone"], 0),
            })
        out.append({"key": key or 0, "msg": msgs.get(key), "last": r["last"], "n": r["n"], "people": rows_people,
                    "n_people": r["people"], "unread": r["unread"],
                    "waiting": sum(1 for x in rows_people if x["waiting"])})
    return out


def _threads(q="", unread_only=False, waiting=None):
    """One row per phone number that has texted us: unread first, then newest."""
    rows = Inbound.objects.values("phone").annotate(last=Max("received_at"),
                                                    unread=Count("id", filter=Q(read_at__isnull=True)))
    if unread_only:
        rows = rows.filter(unread__gt=0)
    if waiting is not None:
        rows = rows.filter(phone__in=waiting)
    if q.strip():
        rows = rows.filter(_search(q))
    rows = sorted(rows, key=lambda r: r["last"], reverse=True)
    rows.sort(key=lambda r: r["unread"] == 0)  # unread conversations on top
    return rows


def _decorate(rows):
    phones = [r["phone"] for r in rows]
    waiting = waiting_phones(phones)
    contacts = {c.phone: c for c in Contact.objects.filter(phone__in=phones)
                .prefetch_related("memberships__contact_list")}
    n_in = dict(Inbound.objects.filter(phone__in=phones).values("phone").annotate(n=Count("id")).values_list("phone", "n"))
    n_out = dict(Recipient.objects.filter(phone__in=phones).values("phone").annotate(n=Count("id")).values_list("phone", "n"))
    last_in = {}
    for ib in Inbound.objects.filter(phone__in=phones).order_by("phone", "-received_at"):
        last_in.setdefault(ib.phone, ib)
    out = []
    for r in rows:
        c = contacts.get(r["phone"])
        ib = last_in.get(r["phone"])
        out.append({
            "phone": r["phone"], "slug": r["phone"].lstrip("+"), "contact": c,
            "phone_display": display(r["phone"]),
            "name": c.display_name if c and c.has_name else display(r["phone"]),
            "initials": c.initials if c and c.has_name else "#",
            "last": r["last"], "unread": r["unread"], "waiting": r["phone"] in waiting,
            "total": n_in.get(r["phone"], 0) + n_out.get(r["phone"], 0),
            "preview": (ib.body or ib.system_note) if ib else "",
            "recent": _history(r["phone"], RECENT),
        })
    return out


@login_required
def replies(request):
    show = request.GET.get("show") if request.GET.get("show") in ("unread", "waiting") else "all"
    view = "people" if request.GET.get("view") == "people" else "messages"
    q = request.GET.get("q", "")
    waiting = waiting_phones()
    ctx = {"show": show, "q": q, "view": view, "nav": "replies"}
    if view == "people":
        rows = _threads(q, unread_only=(show == "unread"), waiting=waiting if show == "waiting" else None)
        page = Paginator(rows, 25).get_page(request.GET.get("page"))
        ctx["threads"] = _decorate(list(page))
    else:
        texts, rows = _groups(q, show, waiting)
        focus = request.GET.get("m", "")
        if focus.isdigit():
            rows = [r for r in rows if (r["in_reply_to"] or 0) == int(focus)]
        page = Paginator(rows, 15).get_page(request.GET.get("page"))
        ctx["groups"] = _decorate_groups(texts, list(page), waiting)
        ctx["focus"] = focus
    ctx.update({
        "page": page,
        "n_unread": Inbound.objects.filter(read_at__isnull=True).values("phone").distinct().count(),
        "any": Inbound.objects.exists(), "n_waiting": len(waiting),
    })
    return render(request, "poruke/replies.html", ctx)


@login_required
@require_POST
def mark_read(request):
    unread = Inbound.objects.filter(read_at__isnull=True)
    if request.POST.get("message", "").isdigit():
        key = int(request.POST["message"])
        unread = unread.filter(in_reply_to=key) if key else unread.filter(in_reply_to__isnull=True)
    elif request.POST.get("all") != "1":
        unread = unread.filter(phone="+" + (request.POST.get("phone") or "").lstrip("+"))
    n = unread.update(read_at=timezone.now(), read_by=request.user)
    if n:
        messages.success(request, _("Marked as read."))
    back = request.POST.get("back") or ""
    return redirect(back if back.startswith("/replies/") else "replies")


@login_required
@require_POST
def no_reply(request):
    """“No answer needed”: the person's texts so far drop out of “Waiting for an answer”. Undo puts them back."""
    phone = "+" + (request.POST.get("phone") or "").lstrip("+")
    now = timezone.now()
    if request.POST.get("undo") == "1":
        last = Inbound.objects.filter(phone=phone, no_reply_by__isnull=False).order_by("-no_reply_at").first()
        if last:
            Inbound.objects.filter(phone=phone, no_reply_at=last.no_reply_at).update(
                no_reply_needed=False, no_reply_at=None, no_reply_by=None)
            messages.success(request, _("Marked as waiting for an answer again."))
    else:
        Inbound.objects.filter(phone=phone, read_at__isnull=True).update(read_at=now, read_by=request.user)
        n = Inbound.objects.filter(phone=phone, no_reply_needed=False).update(
            no_reply_needed=True, no_reply_at=now, no_reply_by=request.user)
        if n:
            messages.success(request, _("Marked: no answer needed."))
    back = request.POST.get("back") or ""
    return redirect(back if back.startswith("/replies/") else "replies")


@login_required
def conversation(request, phone):
    phone = "+" + phone.lstrip("+")
    contact = Contact.objects.filter(phone=phone).prefetch_related("memberships__contact_list").first()
    Inbound.objects.filter(phone=phone, read_at__isnull=True).update(read_at=timezone.now(), read_by=request.user)
    ctx = {
        "phone": phone, "slug": phone.lstrip("+"), "phone_display": display(phone),
        "contact": contact, "items": _history(phone, 150), "can_reply": can_send(request.user),
        "blocked": contact is not None and contact.status == Contact.Status.OPTED_OUT,
        "footer": AppSettings.get().footer, "nav": "replies",
        "n_unread": Inbound.objects.filter(read_at__isnull=True).values("phone").distinct().count(),
        "waiting": phone in waiting_phones([phone]),
    }
    latest = Inbound.objects.filter(phone=phone).select_related("no_reply_by").first()  # newest first
    # Show “marked by …, Undo” only while the person's latest text is the one staff marked
    ctx["marked"] = latest if latest and latest.no_reply_by_id else None
    return render(request, "poruke/conversation.html", ctx)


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
