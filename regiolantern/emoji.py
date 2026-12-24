"""Finds emoji in text, and has a picture of each.

The pictures are Twemoji (https://github.com/jdecked/twemoji, CC-BY 4.0), which Discord's look like
too. twemoji.zip is assets/72x72 of its v17.0.3, named by code points: 1f44d-1f3fd.png.
"""

import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from zipfile import ZipFile

from PIL import Image

PICTURES = Path(__file__).with_name("twemoji.zip")
# asks for the character before it to be drawn as an emoji. people's keyboards leave it out at times,
# and so do Twemoji's names
AS_EMOJI = "\ufe0f"
# these mean nothing without an emoji, and would be drawn as boxes: the one above, its opposite, and
# the one that joins emoji into one
INVISIBLE = re.compile("[\ufe0e\ufe0f\u200d]")


@cache
def names() -> dict[str, str]:
    """Every emoji, without any AS_EMOJI, to the name of its picture."""
    found = {}
    with ZipFile(PICTURES) as pictures:
        for name in pictures.namelist():
            if name.endswith(".png"):
                emoji = "".join(chr(int(code, 16)) for code in name.removesuffix(".png").split("-"))
                found[emoji.replace(AS_EMOJI, "")] = name
    return found


@cache
def longest() -> int:
    # each part of one may have an AS_EMOJI after it
    return 2 * max(map(len, names()))


def split(text: str) -> Iterator[tuple[str, str | None]]:
    """The text in order: emoji with the name of their picture, and single characters with None."""
    start = 0
    while start < len(text):
        # the longest that fits, or a family would come out as its members
        for end in range(min(len(text), start + longest()), start, -1):
            if name := names().get(text[start:end].replace(AS_EMOJI, "")):
                break
        else:
            end, name = start + 1, None
        yield text[start:end], name
        start = end


def picture(name: str, size: int) -> Image.Image:
    with ZipFile(PICTURES) as pictures, pictures.open(name) as file, Image.open(file) as image:
        return image.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
