import re

from django import template
from django.utils.html import conditional_escape
from django.utils.safestring import mark_safe

register = template.Library()

# On white, the blue scales run from pale (low) to dark (high). On the dark theme they run the
# other way round, so a sentence about shades must change with them or it says the opposite.
DARK_MODE_WORD = {"dark": "bright", "darker": "brighter", "darkens": "brightens", "lighter": "darker"}
_WORDS = re.compile(r"\b(" + "|".join(sorted(DARK_MODE_WORD, key=len, reverse=True)) + r")\b", re.IGNORECASE)


@register.filter
def shade_words(text):
    """Write each shade word twice; css/theme.css shows the one that fits the current theme."""

    def both(match):
        word = match.group(0)
        other = DARK_MODE_WORD[word.lower()]
        if word[0].isupper():
            other = other.capitalize()
        return f'<span class="if-light">{word}</span><span class="if-dark">{other}</span>'

    return mark_safe(_WORDS.sub(both, conditional_escape(text)))
