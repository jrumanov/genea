"""Which image a sidecar MD belongs to (names differ by a page marker)."""

from __future__ import annotations

import re

# what an image name may add to the MD's name: a page marker (`_a1`, `a2`, `-000`, `_2`)
_PAGE_SUFFIX = re.compile(r"[-_]\d{1,3}[a-z]?\d?|[-_]?[a-z]\d{0,2}")
_MD_PAGE_MARKER = re.compile(r"[-_][a-z]\d*$|_\d$|(?<=\d)[a-z]{1,2}\d*$")


def is_counterpart(md_stem: str, image_stem: str) -> bool:
    """The image is (a page of) the document the MD transcribes: the MD name is the image name without its page
    marker, one marker more or less (`x_b.md` with `x_a1.jpg`, `x.md` with `x-000.jpg`, `x.md` with `x1a.jpg`)."""
    bases = {md_stem, _MD_PAGE_MARKER.sub("", md_stem)}
    return any(image_stem == base or (image_stem.startswith(base) and _PAGE_SUFFIX.fullmatch(image_stem[len(base):]))
               for base in bases if base)
