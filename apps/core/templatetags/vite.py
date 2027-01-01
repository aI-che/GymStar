"""`{% vite_assets %}`: script and CSS tags of the Vite build (docs/04 K43 (2)).

The build lives in static/dist/ (built with npm run build). In DEBUG the manifest
is re-read on every page so a rebuild shows without a restart; otherwise it is read once.
No manifest → no tags: pages stay fully usable server-rendered HTML (K40 (4))."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from django import template
from django.conf import settings
from django.templatetags.static import static
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString, mark_safe

register = template.Library()

ENTRY = "src/main.jsx"


def manifest_path() -> Path:
    return Path(settings.BASE_DIR) / "static" / "dist" / "manifest.json"


def _read() -> dict[str, Any]:
    try:
        return json.loads(manifest_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


@lru_cache(maxsize=1)
def _cached() -> dict[str, Any]:
    return _read()


def load_manifest() -> dict[str, Any]:
    return _read() if settings.DEBUG else _cached()


@register.simple_tag
def vite_assets(entry: str = ENTRY) -> SafeString:
    chunk = load_manifest().get(entry)
    if not chunk:
        return mark_safe("")  # noqa: S308 - constant empty string
    links = ((static(f"dist/{c}"),) for c in chunk.get("css", []))
    css = format_html_join("", '<link rel="stylesheet" href="{}">', links)
    src = static(f"dist/{chunk['file']}")
    script = format_html('<script type="module" src="{}"></script>', src)
    return css + script


@register.simple_tag
def static_fresh(path: str) -> str:
    """`{% static %}` plus `?v=<mtime>` in DEBUG, so a rebuilt file (e.g. css/app.css after a
    Tailwind build) is never served from the browser cache under the same URL. In production
    the hashed static storage already changes the name, so the URL is left as it is."""
    url = static(path)
    if not settings.DEBUG:
        return url
    try:
        mtime = (Path(settings.BASE_DIR) / "static" / path).stat().st_mtime_ns
    except OSError:
        return url
    return f"{url}?v={mtime}"
