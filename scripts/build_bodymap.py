"""Build static/img/bodymap.svg (docs/15 §5, docs/04 K43 (4)) from the MIT-licensed path data of
react-native-body-highlighter (https://github.com/HichamELBSI/react-native-body-highlighter,
commit 446e6c004d131795fb4f7d0c5532446a59f63eca, files assets/bodyFront.ts, assets/bodyBack.ts).

    python scripts/build_bodymap.py <bodyFront.ts> <bodyBack.ts>

Each muscle becomes one <path> whose fill is `var(--bm-<slug>, <base>)`, so a page highlights
a muscle by setting one CSS custom property on the <svg> that <use>s it (apps/core/bodymap.py).
The back sheet's "upper-back" is split: its two large paths (source order 1 and 5) are the lats."""

import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "static" / "img" / "bodymap.svg"
LATS = {1, 5}  # source order of the six back "upper-back" paths: 1 and 5 are latissimus dorsi
PLAIN = {"head", "hair", "hands", "feet", "knees", "ankles"}  # body, not muscle
# Cropped to the drawn body (bounding box 622 x 1245 measured in a browser, plus a margin).
VIEWBOX = {"front": "43 86 642 1265", "back": "763 86 642 1265"}
NOTICE = """react-native-body-highlighter body paths. MIT License.
Copyright (c) 2022 ELABBASSI Hicham

Permission is hereby granted, free of charge, to any person obtaining a copy of this software
and associated documentation files (the "Software"), to deal in the Software without
restriction, including without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the
Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or
substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

Changes: paths regrouped per muscle, "lats" split out of "upper-back", fills made themeable."""


def parse(path: Path) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for block in re.split(r"\n\s*\{\s*\n\s*slug:", path.read_text(encoding="utf-8"))[1:]:
        found = re.match(r'\s*"([a-z-]+)"', block)
        if found is None:
            raise SystemExit("unexpected source format")
        out.setdefault(found.group(1), []).extend(re.findall(r'"(M[^"]+)"', block))
    return out


def symbol(side: str, parts: dict[str, list[str]]) -> str:
    if side == "back":
        upper = parts.pop("upper-back")
        parts["upper-back"] = [p for i, p in enumerate(upper) if i not in LATS]
        parts["lats"] = [p for i, p in enumerate(upper) if i in LATS]
    rows = []
    for slug, paths in parts.items():
        base = "var(--bm-plain,#f1f5f9)" if slug in PLAIN else "var(--bm-base,#e2e8f0)"
        rows.append(
            f'<path data-part="{slug}" style="fill:var(--bm-{slug},{base})" d="{" ".join(paths)}"/>'
        )
    return (
        f'<symbol id="{side}" viewBox="{VIEWBOX[side]}">'
        f'<g stroke="var(--bm-line,#ffffff)" stroke-width="3">{"".join(rows)}</g></symbol>'
    )


def main(front: str, back: str) -> None:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg">\n<!--\n{NOTICE}\n-->\n'
        f"{symbol('front', parse(Path(front)))}\n{symbol('back', parse(Path(back)))}\n</svg>\n"
    )
    OUT.write_text(svg, encoding="utf-8")
    print(f"wrote {OUT} ({len(svg):,} bytes)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
