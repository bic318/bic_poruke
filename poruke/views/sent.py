import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, OuterRef, Q, Subquery
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST
from django.utils.translation import gettext as _

from ..models import AppSettings, Inbound, Message, Recipient
from ..permissions import is_admin, require_sender
from ..services import limits, sender

STATUS_COLORS = {
    "delivered": "good", "sent": "neutral", "queued": "neutral", "sending": "neutral",
    "undelivered": "warn", "failed": "bad", "cancelled": "muted", "unknown": "warn",
}


@login_required
def message_list(request):
    qs = Message.objects.filter(kind=Message.Kind.BROADCAST).select_related("created_by").prefetch_related("picture_links__media",
        "include_lists", "exclude_lists").annotate(
        n=Count("recipients"),
        n_delivered=Count("recipients", filter=Q(recipients__status="delivered")),
        n_problem=Count("recipients", filter=Q(recipients__status__in=["undelivered", "failed", "unknown"])),
        n_active=Count("recipients", filter=~Q(recipients__status="cancelled")),
        n_done=Count("recipients", filter=~Q(recipients__status__in=["queued", "sending", "cancelled"])),
        n_replied=Subquery(Inbound.objects.filter(in_reply_to=OuterRef("pk")).values("in_reply_to")
                           .annotate(c=Count("phone", distinct=True)).values("c")[:1]),
    )
    drafts = qs.filter(status=Message.Status.DRAFT)
    if not is_admin(request.user):
        drafts = drafts.filter(created_by=request.user)
    sent = qs.exclude(status=Message.Status.DRAFT).order_by("-created_at")
    page = Paginator(sent, 30).get_page(request.GET.get("page"))
    s = AppSettings.get()
    sending = False
    for m in page:
        m.pending = False
        if m.status == Message.Status.QUEUED:
            m.pending = sender.pause_reason(m, s) == "limit"  # held until the daily limit resets
            sending = sending or not m.pending
    return render(request, "poruke/message_list.html", {"drafts": drafts[:20], "page": page, "nav": "sent",
                                                         "sending": sending})


@login_required
def message_detail(request, pk):
    msg = get_object_or_404(Message.objects.select_related("created_by").prefetch_related("picture_links__media"), pk=pk)
    if msg.status == Message.Status.DRAFT:
        return redirect("message_preview", pk=pk)
    sender.resume_if_stalled(msg)  # e.g. after a server restart
    msg.refresh_from_db()
    counts = dict(msg.recipients.values_list("status").annotate(n=Count("id")).values_list("status", "n"))
    total = sum(counts.values())
    opted_after = msg.recipients.filter(contact__status="opted_out", contact__opted_out_at__gte=msg.created_at).count()
    status = request.GET.get("status", "all")
    recs = msg.recipients.select_related("contact").order_by("contact__last_name_key", "phone")
    if status == "optout":
        recs = recs.filter(contact__status="opted_out", contact__opted_out_at__gte=msg.created_at)
    elif status != "all":
        recs = recs.filter(status=status)
    page = Paginator(recs, 100).get_page(request.GET.get("page"))
    order = ["delivered", "sent", "sending", "queued", "unknown", "undelivered", "failed", "cancelled"]
    bars = [{"status": s, "label": Recipient.Status(s).label, "n": counts.get(s, 0),
             "pct": round(counts.get(s, 0) * 100 / total, 2) if total else 0, "color": STATUS_COLORS[s]}
            for s in order if counts.get(s)]
    filters = [("all", _("All %(n)s") % {"n": total})] + [(b["status"], f"{b['label']} {b['n']}") for b in bars]
    if opted_after:
        filters.append(("optout", _("Opted out after %(n)s") % {"n": opted_after}))
    s = AppSettings.get()
    ctx = {"msg": msg, "total": total, "footer": s.footer,
           "n_replied": Inbound.objects.filter(in_reply_to=msg).values("phone").distinct().count(), "bars": bars, "filters": filters, "status": status, "page": page,
           "queued": counts.get("queued", 0), "colors": STATUS_COLORS, "nav": "sent",
           "progress": sender.progress(msg) if msg.status == Message.Status.QUEUED else None,
           "paused": sender.pause_reason(msg, s) if msg.status == Message.Status.QUEUED else None,
           "next_start": limits.next_allowed_start(s),
           "segments": msg.recipients.order_by("-segments").values_list("segments", flat=True).first() or 1}
    return render(request, "poruke/message_detail.html", ctx)


@login_required
@require_POST
def message_cancel(request, pk):
    require_sender(request.user)
    msg = get_object_or_404(Message, pk=pk)
    if msg.created_by_id != request.user.pk and not is_admin(request.user):
        messages.error(request, _("Only the sender or an admin can cancel this."))
        return redirect("message_detail", pk=pk)
    n = sender.cancel_remaining(msg, request.user)
    messages.success(request, _("Cancelled. %(n)s people won't get it.") % {"n": n})
    return redirect("message_detail", pk=pk)


@login_required
def message_export(request, pk):
    msg = get_object_or_404(Message, pk=pk)
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="message-{msg.pk}.csv"'
    w = csv.writer(resp)
    w.writerow(["phone", "first_name", "last_name", "status", "segments", "error_code", "error_message", "sent_at"])
    for r in msg.recipients.select_related("contact"):
        c = r.contact
        w.writerow([r.phone, c.first_name if c else "", c.last_name if c else "", r.status, r.segments,
                    r.error_code, r.error_message, r.sent_at.isoformat() if r.sent_at else ""])
    return resp
