from django import template

from ..services.phones import display

register = template.Library()


@register.filter
def get(mapping, key):
    try:
        return mapping.get(key, "")
    except AttributeError:
        return ""


@register.filter
def phone(value):
    return display(value)


@register.filter
def money(value):
    try:
        return f"${value:,.2f}"
    except (TypeError, ValueError):
        return value
