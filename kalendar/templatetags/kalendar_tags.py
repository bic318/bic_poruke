from django import template
from django.db.models import Q
from django.utils import timezone

from ..models import Assignment

register = template.Library()


@register.simple_tag
def person_events(person, limit=8):
    """Events this person is on: coming ones first, then the latest past ones."""
    today = timezone.localdate()
    qs = Assignment.objects.filter(person=person).select_related("event")
    coming = list(qs.filter(Q(event__date__gte=today) | Q(event__end_date__gte=today)).order_by("event__date")[:limit])
    past = list(qs.filter(event__date__lt=today).exclude(event__end_date__gte=today).order_by("-event__date")[:max(0, limit - len(coming))])
    return {"coming": coming, "past": past}
