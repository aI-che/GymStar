"""Muscle body map (docs/15 §5): which drawn muscles stand for a `target_muscle_group`.

The drawing is static/img/bodymap.svg (scripts/build_bodymap.py, MIT). A map highlights a muscle
by setting `--bm-<part>` on the <svg> that <use>s a symbol, so one cached file serves every card.
Groups are matched case-insensitively; an unknown group (staff may type a new one) highlights
nothing and the caption still names it."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    side: str  # the sheet that shows the group best: "front" or "back"
    parts: tuple[str, ...]


# The 19 groups in the catalogue (megaGym words; MIT words are mapped to them, docs/10).
GROUPS: dict[str, Target] = {
    "abdominals": Target("front", ("abs", "obliques")),
    "abductors": Target("back", ("gluteal",)),  # gluteus medius is the main hip abductor
    "adductors": Target("front", ("adductors",)),
    "biceps": Target("front", ("biceps",)),
    "calves": Target("back", ("calves",)),
    "chest": Target("front", ("chest",)),
    "forearms": Target("front", ("forearm",)),
    "glutes": Target("back", ("gluteal",)),
    "hamstrings": Target("back", ("hamstring",)),
    "lats": Target("back", ("lats",)),
    "lower back": Target("back", ("lower-back",)),
    "middle back": Target("back", ("upper-back", "trapezius")),
    "neck": Target("front", ("neck",)),
    "quadriceps": Target("front", ("quadriceps",)),
    "serratus anterior": Target("front", ("obliques",)),
    "shoulders": Target("front", ("deltoids",)),
    "traps": Target("back", ("trapezius",)),
    "triceps": Target("back", ("triceps",)),
}
NONE = Target("front", ())


def target(group: str | None) -> Target:
    return GROUPS.get((group or "").strip().lower(), NONE)


def style(group: str | None) -> str:
    """CSS custom properties that light up the group's muscles (empty when unknown)."""
    return "".join(f"--bm-{part}:var(--bm-hit);" for part in target(group).parts)


HEAT_LEVELS = (20, 40, 60, 80, 100)  # % of the highlight colour mixed into the base colour


def heat(volumes: dict[str, float]) -> dict[str, int]:
    """Drawn part -> heat level 1..5 from volume per muscle group (View 3). Levels are the
    share of the largest group's volume; groups that share a part keep the higher level."""
    top = max((v for v in volumes.values() if v > 0), default=0)
    levels: dict[str, int] = {}
    if not top:
        return levels
    for group, volume in volumes.items():
        if volume <= 0:
            continue
        level = min(len(HEAT_LEVELS), 1 + int(len(HEAT_LEVELS) * volume / top * 0.999))
        for part in target(group).parts:
            levels[part] = max(levels.get(part, 0), level)
    return levels


def heat_style(volumes: dict[str, float]) -> str:
    return "".join(
        f"--bm-{part}:color-mix(in oklch,var(--bm-hit) {HEAT_LEVELS[level - 1]}%,var(--bm-base));"
        for part, level in sorted(heat(volumes).items())
    )
