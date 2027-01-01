"""`{% body_map group %}`: the muscle body map (docs/15 §5) as inline SVG that <use>s the cached
sprite static/img/bodymap.svg; no JavaScript. `side`: "auto" (the sheet that shows the group
best), "front", "back" or "both"; `size`: "sm" (cards) or "lg" (detail page); `decorative`:
hide it from screen readers where the text beside it already names the group."""

from django import template
from django.templatetags.static import static
from django.utils.html import format_html, format_html_join
from django.utils.safestring import SafeString, mark_safe

from apps.core import bodymap

register = template.Library()
SIDES = ("front", "back")
# Whole class names, so the Tailwind scan of apps/ finds them (static/src/app.css @source).
SIZE_CLASS = {"sm": "bodymap bodymap-sm", "lg": "bodymap bodymap-lg"}


def _sheet(side: str, group: str, size: str, caption: bool, decorative: bool) -> SafeString:
    label = f"{side.title()} view" + (f", target muscles: {group}" if group else "")
    a11y = (
        mark_safe('aria-hidden="true" focusable="false"')  # noqa: S308 - constant
        if decorative  # e.g. a card whose text already names the muscle group
        else format_html('role="img" aria-label="{}"', label)
    )
    svg = format_html(
        '<svg class="{}" {} style="{}"><use href="{}#{}" width="100%" height="100%"></use></svg>',
        SIZE_CLASS.get(size, SIZE_CLASS["sm"]), a11y, bodymap.style(group),
        static("img/bodymap.svg"), side,
    )  # fmt: skip
    if not caption:
        return svg
    return format_html('<figure class="bodymap-sheet">{}<figcaption>{}</figcaption></figure>',
                       svg, side.title())  # fmt: skip


@register.simple_tag
def body_map(
    group: str | None, side: str = "auto", size: str = "sm", decorative: bool = False
) -> SafeString:
    group = (group or "").strip()
    if side == "both":
        sheets = ((_sheet(s, group, size, True, decorative),) for s in SIDES)
        return format_html('<div class="bodymap-pair">{}</div>', format_html_join("", "{}", sheets))
    if side not in SIDES:
        side = bodymap.target(group).side
    return _sheet(side, group, size, False, decorative)


@register.filter
def body_map_known(group: str | None) -> bool:
    """True when the map can highlight the group (an unknown, typed-in group cannot)."""
    return bool(bodymap.target(group).parts)


HEAT_SHEET = (
    '<figure class="bodymap-sheet"><svg class="{}" aria-hidden="true" focusable="false" '
    'style="{}"><use href="{}#{}" width="100%" height="100%"></use></svg>'
    "<figcaption>{}</figcaption></figure>"
)
HEAT_STEP = (
    '<span class="heat-step" style="background:color-mix(in oklch,'
    'var(--color-brand-600) {}%,var(--color-slate-200))"></span>'
)
HEAT_MAP = (
    '<div role="img" aria-label="{}"><div class="bodymap-pair">{}</div>'
    '<div class="heat-legend" aria-hidden="true"><span>Less</span>{}<span>More</span>'
    "</div></div>"
)


@register.simple_tag
def body_heat(volumes: dict, label: str = "Training volume by muscle") -> SafeString:
    """Front and back maps shaded by volume per muscle group (View 3 muscle_group_volume_kg),
    with a five-step legend. `volumes`: {group: kg}."""
    data = {str(k): float(v or 0) for k, v in (volumes or {}).items()}
    css = bodymap.heat_style(data)
    sprite = static("img/bodymap.svg")
    sheets = format_html_join(
        "", HEAT_SHEET, ((SIZE_CLASS["lg"], css, sprite, s, s.title()) for s in SIDES)
    )
    steps = format_html_join("", HEAT_STEP, ((p,) for p in bodymap.HEAT_LEVELS))
    return format_html(HEAT_MAP, label, sheets, steps)
