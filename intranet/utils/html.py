import base64
import urllib.parse
import zlib
from io import BytesIO
from typing import Literal, Mapping, Optional, Tuple, Union

import bleach
from bleach.css_sanitizer import CSSSanitizer
from bleach.sanitizer import ALLOWED_PROTOCOLS, BleachSanitizerFilter
from django.contrib import messages
from django.http import HttpRequest
from PIL import Image

_INLINE_IMAGE_FORMATS = {"data:image/png": "PNG", "data:image/jpeg": "JPEG"}
_MAX_INLINE_IMAGE_BYTES = 1024 * 1024
_MAX_INLINE_IMAGE_PIXELS = 1920 * 1080
_uri_sanitizer = BleachSanitizerFilter(source=())

tags = ["a", "abbr", "acronym", "b", "br", "blockquote", "code", "em", "hr", "i", "li", "ol", "strong", "ul", "iframe", "img", "div", "p"]

att = {
    "acronym": ["title"],
    "a": ["href", "title"],
    "abbr": ["title"],
    "iframe": ["src", "height", "width", "allowfullscreen", "frameborder"],
    "img": ["src", "alt", "title", "style"],
}

css_sanitizer = CSSSanitizer(
    allowed_css_properties=[
        "width",
        "height",
        "float",
        "margin-left",
        "margin-right",
        "margin-top",
        "margin-bottom",
        "margin",
        "border",
        "border-style",
        "border-width",
    ]
)


def _inline_image_error(value: str) -> Literal["invalid", "format", "bytes", "pixels"] | None:
    """Return a validation error for an inline image.

    Args:
        value: The inline image's base64 data URI.

    Returns:
        An error code, or None if the image is valid.
    """
    for prefix in _INLINE_IMAGE_FORMATS:
        prefix_end = len(prefix)
        if value[:prefix_end].lower() == prefix and value[prefix_end : prefix_end + 1] in ("", ";", ","):
            break
    else:
        return "format"

    encoding = ";base64,"
    payload_start = prefix_end + len(encoding)
    if value[prefix_end:payload_start].lower() != encoding:
        return "invalid"
    if len(value) - payload_start > 4 * ((_MAX_INLINE_IMAGE_BYTES + 2) // 3):
        return "bytes"

    try:
        data = base64.b64decode(value[payload_start:], validate=True)
        if len(data) > _MAX_INLINE_IMAGE_BYTES:
            return "bytes"

        with Image.open(BytesIO(data), formats=tuple(_INLINE_IMAGE_FORMATS.values())) as image:
            if image.get_format_mimetype() != prefix.removeprefix("data:"):  # prevent animated images from slipping through
                return "format"
            if image.width * image.height > _MAX_INLINE_IMAGE_PIXELS:
                return "pixels"
            image.load()
    except Image.DecompressionBombError:
        return "pixels"
    except (EOFError, OSError, SyntaxError, ValueError, zlib.error):
        return "invalid"
    return None


class _HTMLAttributes:
    """Filter HTML attributes and record the first image error."""

    def __init__(self) -> None:
        self.image_position = 0
        self.error: tuple[int, Literal["invalid", "format", "bytes", "pixels"]] | None = None

    def __call__(self, tag: str, name: str, value: str) -> bool:
        if name not in att.get(tag, ()):
            return False
        if (None, name) not in _uri_sanitizer.attr_val_is_uri:
            return True
        if tag == "img" and name == "src":
            self.image_position += 1
            if value[:5].lower() == "data:":
                if self.error is None:
                    error = _inline_image_error(value)
                    if error is not None:
                        self.error = (self.image_position, error)
                return self.error is None
        return _uri_sanitizer.sanitize_uri_value(value, ALLOWED_PROTOCOLS) is not None


def safe_html(txt):
    """Sanitize HTML with Bleach."""
    return bleach.linkify(bleach.clean(txt, tags=tags, attributes=att, css_sanitizer=css_sanitizer))


def safe_html_with_inline_images(txt: str, *, request: HttpRequest | None = None) -> str:
    """Sanitize HTML and preserve valid inline images.

    Keep static PNG and JPEG images within the byte and pixel limits.

    Args:
        txt: The HTML to clean, with inline images in img tags.
        request: Optional request for reporting the first image error.

    Returns:
        Sanitized HTML.
    """
    attributes = _HTMLAttributes()
    cleaned = bleach.clean(txt, tags=tags, attributes=attributes, protocols=[*ALLOWED_PROTOCOLS, "data"], css_sanitizer=css_sanitizer)
    if request is not None and attributes.error is not None:
        position, error = attributes.error
        if error == "pixels":
            messages.error(request, f"Image {position} was removed because it exceeds {_MAX_INLINE_IMAGE_PIXELS:,} pixels.")
        elif error == "bytes":
            messages.error(request, f"Image {position} was removed because it exceeds 1 MB.")
        elif error == "format":
            messages.error(request, f"Use {' or '.join(_INLINE_IMAGE_FORMATS.values())} for image {position} instead of its current format.")
        elif error == "invalid":
            messages.error(request, f"An error occurred with image {position}.")
    return bleach.linkify(cleaned)


def link_removal_callback(  # pylint: disable=unused-argument
    attrs: Mapping[Union[str, Tuple[Optional[str]]], str], new: bool = False
) -> Optional[Mapping[Union[str, Tuple[Optional[str]]], str]]:
    """Internal callback for ``nullify_links()``."""
    for key in tuple(attrs.keys()):
        if isinstance(key, tuple) and "href" in key:
            attrs[key] = "javascript:void(0)"

    return attrs


def nullify_links(text: str) -> str:
    """Given a string containing HTML, changes the ``href`` attribute of any links to "javascript:void(0)" to render
    the link useless.

    Args:
        text: The HTML string in which links should be nullified.

    Returns:
        The HTML string with all links nullified.

    """
    return bleach.linkify(text, [link_removal_callback])


def safe_fcps_emerg_html(text: str, base_url: str) -> str:
    def translate_link_attr(  # pylint: disable=unused-argument
        attrs: Mapping[Union[str, Tuple[Optional[str]]], str], new: bool = False
    ) -> Optional[Mapping[Union[str, Tuple[Optional[str]]], str]]:
        for key in tuple(attrs.keys()):
            if isinstance(key, tuple) and "href" in key:
                # Translate links that don't specify a protocol/host
                # For example, /a/b will be translated to (something like) https://fcps.edu/a/b
                attrs[key] = urllib.parse.urljoin(base_url, attrs[key])

        return attrs

    return bleach.linkify(bleach.clean(text, strip=True, tags=tags, attributes=att, css_sanitizer=css_sanitizer), [translate_link_attr])


def get_domain_name(url):
    return "https://" + urllib.parse.urlparse(url).netloc
