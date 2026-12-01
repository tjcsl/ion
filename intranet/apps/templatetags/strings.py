import logging
import string

from bs4 import BeautifulSoup
from django import template

register = template.Library()
logger = logging.getLogger(__name__)


@register.filter
def contains_digit(s):
    return any(c in string.digits for c in s)


@register.filter
def endswith(val, arg):
    return val.endswith(arg)


@register.filter
def remove_inline_images(value: str) -> str:
    """Remove images embedded as data URLs from HTML."""
    if "data:" not in value.lower():
        return value

    html = BeautifulSoup(value, "html.parser")
    for image in html.find_all("img", src=True):
        if image["src"].lstrip()[:5].lower() == "data:":
            image.decompose()
    return str(html)
