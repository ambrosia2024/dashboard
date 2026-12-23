from django import template
from django.utils.timesince import timesince

register = template.Library()


@register.filter
def ago(value):
    """'11 hours ago' rather than timesince's two-unit '10 hours, 58 minutes ago'."""
    if not value:
        return ""
    return f"{timesince(value, depth=1)} ago"
