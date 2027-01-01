"""Front-end build and shell tags (docs/04 K43 (2), docs/15 §4)."""

import json
import re
from pathlib import Path

from django.conf import settings
from django.template import Context, Template

from apps.core.templatetags import icons, vite

ROOT = Path(settings.BASE_DIR)


def _render(src: str) -> str:
    return Template(src).render(Context({}))


def test_vite_assets_without_a_manifest_render_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(vite, "manifest_path", lambda: tmp_path / "missing.json")
    monkeypatch.setattr(vite, "load_manifest", vite._read)
    assert _render("{% load vite %}{% vite_assets %}") == ""


def test_vite_assets_emit_css_and_a_module_script(monkeypatch, tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"src/main.jsx": {"file": "assets/app-1.js",
                                                     "css": ["assets/app-1.css"]}}))  # fmt: skip
    monkeypatch.setattr(vite, "manifest_path", lambda: manifest)
    monkeypatch.setattr(vite, "load_manifest", vite._read)
    html = _render("{% load vite %}{% vite_assets %}")
    assert '<link rel="stylesheet" href="/static/dist/assets/app-1.css">' in html
    assert '<script type="module" src="/static/dist/assets/app-1.js"></script>' in html


def test_local_build_matches_its_manifest():
    manifest = json.loads((ROOT / "static" / "dist" / "manifest.json").read_text())
    entry = manifest[vite.ENTRY]
    assert entry["isEntry"] is True
    for name in [entry["file"], *entry.get("css", [])]:
        assert (ROOT / "static" / "dist" / name).is_file(), name


def test_dependencies_are_pinned_exactly():
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text())
    for group in ("dependencies", "devDependencies"):
        for name, version in pkg[group].items():
            assert re.fullmatch(r"\d+\.\d+\.\d+", version), (name, version)
    assert (ROOT / "frontend" / "package-lock.json").is_file()


def test_tailwind_tokens_match_the_shared_theme():
    """One source of colours (frontend/src/theme/tokens.js); static/src/app.css mirrors it."""
    tokens = (ROOT / "frontend" / "src" / "theme" / "tokens.js").read_text()
    brand = dict(re.findall(r"(\d+): \"(#[0-9a-f]{6})\"", tokens.split("slate:")[0]))
    css = (ROOT / "static" / "src" / "app.css").read_text()
    for step, hex_value in brand.items():
        assert f"--color-brand-{step}: {hex_value};" in css, step


def test_icon_tag_renders_known_icons_only():
    html = _render('{% load icons %}{% icon "group" 18 "x" %}')
    assert html.startswith('<svg class="x" width="18" height="18"') and 'aria-hidden="true"' in html
    assert _render('{% load icons %}{% icon "nope" %}') == ""
    assert set(icons.PATHS) >= {"dashboard", "group", "logout", "menu"}


def test_static_fresh_busts_the_cache_only_in_debug(settings):
    settings.DEBUG = True
    url = _render("{% load vite %}{% static_fresh 'css/app.css' %}")
    mtime = (ROOT / "static" / "css" / "app.css").stat().st_mtime_ns
    assert url == f"/static/css/app.css?v={mtime}"
    assert _render("{% load vite %}{% static_fresh 'css/none.css' %}") == "/static/css/none.css"
    settings.DEBUG = False
    assert _render("{% load vite %}{% static_fresh 'css/app.css' %}") == "/static/css/app.css"
