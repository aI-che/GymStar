"""Muscle body map (docs/15 §5): the sprite, the group mapping and the template tag."""

import re
from pathlib import Path

from django.conf import settings
from django.template import Context, Template

from apps.core import bodymap

SPRITE = (Path(settings.BASE_DIR) / "static" / "img" / "bodymap.svg").read_text(encoding="utf-8")
CATALOGUE_GROUPS = {  # every group in the seeded catalogue (megaGym words, docs/10)
    "Abdominals", "Quadriceps", "Shoulders", "Chest", "Biceps", "Triceps", "Glutes",
    "Middle Back", "Lats", "Hamstrings", "Lower Back", "Calves", "Forearms", "Traps",
    "Abductors", "Adductors", "Neck", "Serratus Anterior",
}  # fmt: skip


def _parts(side: str) -> set[str]:
    symbol = re.search(rf'<symbol id="{side}".*?</symbol>', SPRITE, re.S)
    assert symbol is not None
    return set(re.findall(r'data-part="([a-z-]+)"', symbol.group(0)))


def _render(src: str, **ctx) -> str:
    return Template("{% load bodymap %}" + src).render(Context(ctx))


def test_the_sprite_keeps_its_licence_and_both_sheets():
    assert "MIT License" in SPRITE and "ELABBASSI Hicham" in SPRITE
    assert {"chest", "abs", "quadriceps", "biceps"} <= _parts("front")
    assert {"lats", "upper-back", "gluteal", "hamstring", "lower-back"} <= _parts("back")


def test_every_catalogue_group_lights_up_a_drawn_muscle():
    for group in CATALOGUE_GROUPS:
        target = bodymap.target(group)
        assert target.parts, group
        assert set(target.parts) <= _parts(target.side), group


def test_groups_match_case_insensitively_and_unknown_ones_light_nothing():
    assert bodymap.style("  middle BACK ") == (
        "--bm-upper-back:var(--bm-hit);--bm-trapezius:var(--bm-hit);"
    )
    assert bodymap.style("Cardio") == "" and bodymap.style(None) == ""


def test_the_tag_picks_the_side_that_shows_the_group():
    html = _render("{% body_map g %}", g="Lats")
    assert 'href="/static/img/bodymap.svg#back"' in html and "--bm-lats:var(--bm-hit)" in html
    assert 'role="img" aria-label="Back view, target muscles: Lats"' in html
    assert 'class="bodymap bodymap-sm"' in html


def test_the_tag_escapes_a_typed_group_and_can_be_decorative():
    html = _render("{% body_map g decorative=True %}", g='<b>"x"</b>')
    assert "<b>" not in html and 'aria-hidden="true"' in html and "role=" not in html


def test_both_sheets_for_the_detail_page():
    html = _render('{% body_map g side="both" size="lg" %}', g="Shoulders")
    assert html.count("<figure") == 2 and html.count("--bm-deltoids:var(--bm-hit)") == 2
    assert "#front" in html and "#back" in html and "bodymap-lg" in html
