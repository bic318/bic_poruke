from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from ..forms import ComposeForm
from ..models import MAX_PICTURES, AppSettings, Contact, Message, Template
from ..permissions import is_admin, require_sender, sendable_lists
from ..services import links, sender
from ..services.media import MediaError, save_upload, target_for
from ..services.phones import try_normalize
from ..services.text import estimate, strip_stop_line


def _counter_strings():
    return {
        "one_mms": _("One picture message per person"),
        "fits_one": _("Fits in one SMS"),
        "splits": _("Splits into %(n)s SMS per person"),
        "shorten": _(": consider shortening"),
        "detail_mms": _("%(units)s characters with the STOP line, up to 1,600 allowed"),
        "detail_sms": _("%(units)s of %(cap)s characters with the STOP line · %(left)s more fit before %(next)s SMS"),
        "enc_gsm": _("Standard characters: 160 for one SMS, 153 per part when longer"),
        "enc_ucs": _("Emoji or special characters found: 70 for one SMS, 67 per part"),
        "total": _("About %(people)s people × %(each)s = %(total)s (exact number on the next screen)"),
        "pick": _("Pick at least one list."),
        "replace_confirm": _("Replace the current text with this template?"),
        "remove_pic": _("Remove picture"),
        "pics_count": _("%(n)s of %(max)s pictures"),
        "pics_full": _("That's the most pictures one message can have."),
    }


def _own_draft(request, pk):
    msg = get_object_or_404(Message, pk=pk, kind=Message.Kind.BROADCAST)
    if msg.status != Message.Status.DRAFT:
        return None, redirect("message_detail", pk=msg.pk)
    if msg.created_by_id != request.user.pk and not is_admin(request.user):
        return None, redirect("compose")
    return msg, None


@login_required
def compose(request, pk=None):
    require_sender(request.user)
    s = AppSettings.get()
    allowed = sendable_lists(request.user)
    draft = None
    if pk:
        draft, resp = _own_draft(request, pk)
        if resp:
            return resp

    if request.method == "POST":
        form = ComposeForm(request.POST, request.FILES, lists=allowed)
        if form.is_valid():
            d = form.cleaned_data
            body, removed = strip_stop_line(d["body"])
            bad = links.blocked_hosts(body, s.blocked_domains)
            if bad:
                form.add_error("body", _("%(host)s is a short link. Carriers block these.") % {"host": bad[0]} + " " + links.fix_hint(bad[0]))
            elif not body.strip():
                form.add_error("body", _("Write a message."))
            else:
                removed = set(request.POST.getlist("remove_picture"))
                keep = [m for m in (draft.pictures() if draft else []) if str(m.pk) not in removed]
                uploads = d.get("pictures") or []
                new = []
                if len(keep) + len(uploads) > MAX_PICTURES:
                    form.add_error("pictures", _("You can attach up to %(n)s pictures.") % {"n": MAX_PICTURES})
                else:
                    target = target_for(len(keep) + len(uploads))
                    try:
                        new = [save_upload(f, target) for f in uploads]
                    except MediaError as exc:
                        form.add_error("pictures", str(exc))
                if not form.errors:
                    msg = draft or Message(kind=Message.Kind.BROADCAST, created_by=request.user)
                    msg.body = body
                    msg.urgent = bool(d.get("urgent")) and is_admin(request.user)
                    msg.scheduled_at = d["send_at"] if d["when"] == "later" else None
                    msg.status = Message.Status.DRAFT
                    msg.save()
                    msg.set_pictures(keep + new)
                    msg.include_lists.set(d["include_lists"])
                    msg.exclude_lists.set(d.get("exclude_lists") or [])
                    if removed:
                        messages.info(request, _("You typed the STOP line; it's added automatically, so it will appear once."))
                    return redirect("message_preview", pk=msg.pk)
    else:
        initial = {"when": "now"}
        if draft:
            initial.update({
                "include_lists": draft.include_lists.all(), "exclude_lists": draft.exclude_lists.all(),
                "body": draft.body, "urgent": draft.urgent,
                "when": "later" if draft.scheduled_at else "now",
                "send_at": timezone.localtime(draft.scheduled_at) if draft.scheduled_at else None,
            })
        elif request.GET.get("list"):
            initial["include_lists"] = allowed.filter(pk=request.GET["list"])
        elif request.GET.get("to"):
            c = Contact.objects.filter(pk=request.GET["to"]).first()
            if c:
                return redirect("conversation", phone=c.phone.lstrip("+"))
        form = ComposeForm(initial=initial, lists=allowed)

    sizes = {
        lst.pk: lst.n for lst in allowed.annotate(
            n=Count("memberships", filter=Q(memberships__contact__status=Contact.Status.ACTIVE)))
    }
    ctx = {
        "form": form, "draft": draft, "settings": s, "nav": "compose", "is_admin": is_admin(request.user),
        "sizes": sizes, "max_pictures": MAX_PICTURES,
        "draft_pictures": draft.pictures() if draft else [],
        "templates_map": {str(t.pk): t.body for t in Template.objects.all()},
        "templates": Template.objects.all(),
        "js_config": {
            "footer": s.footer, "transliterate": s.transliterate, "blocked": s.blocked_domains,
            "org": settings.ORG_NAME, "t": _counter_strings(), "max_pictures": MAX_PICTURES,
        },
    }
    return render(request, "poruke/compose.html", ctx)


@login_required
def message_preview(request, pk):
    require_sender(request.user)
    msg, resp = _own_draft(request, pk)
    if resp:
        return resp
    s = AppSettings.get()
    p = sender.preview(msg, s)
    est = estimate(msg.body, s.footer, s.transliterate)
    ctx = {"msg": msg, "p": p, "est": est, "settings": s, "nav": "compose",
           "after": p["used_today"] + p["total_units"],
           "full_text": p["sample"][1] if p["sample"] else "",
           "sample_contact": p["sample"][0] if p["sample"] else None,
           "test_phone": request.session.get("test_phone", "")}
    return render(request, "poruke/preview.html", ctx)


@login_required
@require_POST
def message_send(request, pk):
    require_sender(request.user)
    msg, resp = _own_draft(request, pk)
    if resp:
        return resp
    allowed = set(sendable_lists(request.user).values_list("pk", flat=True))
    if not set(msg.include_lists.values_list("pk", flat=True)) <= allowed:
        messages.error(request, _("You can only send to lists you manage."))
        return redirect("compose_edit", pk=msg.pk)
    if msg.scheduled_at and msg.scheduled_at <= timezone.now():
        msg.scheduled_at = None
    n = sender.queue_message(msg, request.user, when=msg.scheduled_at)
    if n == 0:
        messages.warning(request, _("Nobody on those lists can receive texts, so nothing was sent."))
    elif msg.status == Message.Status.SCHEDULED:
        messages.success(request, _("Scheduled for %(when)s to %(n)s people.") % {"when": date_format(timezone.localtime(msg.scheduled_at), "SHORT_DATETIME_FORMAT"), "n": n})
    else:
        if n <= sender.INSTANT_LIMIT:
            messages.success(request, _("Sending to %(n)s people.") % {"n": n})
        else:
            messages.success(request, _("Sending to %(n)s people in the background. You can leave this page; sending carries on.") % {"n": n})
        sender.start_sending(msg)
    return redirect("message_detail", pk=msg.pk)


@login_required
@require_POST
def message_test(request, pk):
    require_sender(request.user)
    msg = get_object_or_404(Message, pk=pk)
    phone, why = try_normalize(request.POST.get("phone"))
    if not phone:
        messages.error(request, _("Test number: %(why)s.") % {"why": why})
        return redirect("message_preview", pk=pk)
    request.session["test_phone"] = phone
    contact = Contact.objects.filter(phone=phone).first()
    from ..services.text import render as render_text

    body = render_text(msg.body, contact, msg.include_lists.first().name if msg.include_lists.exists() else "",
                       settings.ORG_NAME)
    sender.send_single(phone, body, contact=contact, kind=Message.Kind.TEST, user=request.user, pictures=msg.pictures())
    messages.success(request, _("Test sent to %(phone)s.") % {"phone": phone})
    return redirect("message_preview", pk=pk)
