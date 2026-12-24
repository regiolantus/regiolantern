"""Turns images, GIFs and videos into GIFs, with an optional caption in a white bar on top.

The work is done by ffmpeg, in a process of its own. The files come from strangers, so ffmpeg only
gets to open the kinds listed in FORMATS, and nothing they point to.
"""

import asyncio
import json
import os
import re
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from itertools import count, groupby
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import emoji, webp

# seconds. longer GIFs rarely fit in a Discord upload
MAX_LENGTH = 15.0
# width and frame rate, each smaller than the last: the next is tried when a GIF comes out too big
SIZES = ((480, 15), (400, 12), (320, 10), (240, 8))
# a phone held upright
TALLEST = 16 / 9
# past this, a single frame takes too much memory
MAX_PIXELS = 50_000_000
# an animated WebP takes several frames' worth
MAX_WEBP_PIXELS = 5_000_000
MAX_CAPTION = 200
MAX_CAPTION_LINES = 12
# too narrow to read a caption
MIN_CAPTION_WIDTH = 120

# for characters the caption font doesn't have, Chinese above all. the first of these that's installed
FALLBACK_FONTS = (
    # Oracle Linux: google-noto-sans-cjk-ttc-fonts
    Path("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Black.ttc"),
    # comes with Windows
    Path("C:/Windows/Fonts/msyhbd.ttc"),
)
# never assigned to a character, so no font has it
NO_CHARACTER = "\U0010ffff"
# what a character is drawn with: a font, or for emoji a picture
Look = ImageFont.FreeTypeFont | Image.Image
# characters set aside for private use, to stand for emoji
FIRST_STAND_IN = 0xF0000
# how wide an emoji is with the space around it, to its height
EMOJI_SPACE = 1.1

# where a line can break inside a word: around each Chinese character or Japanese kana, but not
# between one and the punctuation that belongs to it
CJK = "\u2e80-\u2fff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
OPENING, CLOSING = "（「『《【〈", "，。、！？：；）」』》】〉…～"
PIECES = re.compile(f"[{OPENING}]*(?:[{CJK}]|[^{CJK}{OPENING}{CLOSING}]+)[{CLOSING}]*|.")

STILLS = ("png_pipe", "jpeg_pipe", "webp_pipe", "bmp_pipe")
FORMATS = ",".join((*STILLS, "gif", "apng", "mov", "mp4", "matroska", "webm", "avi"))
SAFE_INPUT = ("-protocol_whitelist", "file", "-format_whitelist", FORMATS)

# what the EXIF orientation of a photo says to do to it
TURNS = {
    2: "hflip",
    3: "hflip,vflip",
    4: "vflip",
    5: "transpose=0",
    6: "transpose=1",
    7: "transpose=3",
    8: "transpose=2",
}


class GifError(Exception):
    """It can't be made into a GIF. The message is for whoever asked."""


@dataclass(frozen=True)
class Media:
    width: int
    height: int
    # None for still images, and for videos that don't say
    length: float | None
    still: bool
    # the filter that puts a photo the right way up
    turn: str = ""
    animated_webp: bool = False
    # the frame rate of what webp.unpack() made
    unpacked_fps: int | None = None


def parse_seconds(value: str) -> float:
    """Reads "90", "1:30" or "01:02:03.5"."""
    parts = value.strip().split(":")
    if len(parts) > 3 or not all(p.replace(".", "", 1).isdigit() and p.isascii() for p in parts):
        raise GifError(f"I can't read the time `{value[:20]}`. Try `5` for seconds, or `1:30`.")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


async def make_gif(
    source: Path,
    folder: Path,
    max_bytes: int,
    caption: str = "",
    font: Path | None = None,
    start: float = 0,
    length: float | None = None,
) -> Path:
    """Makes a GIF of at most `max_bytes`, in `folder`.

    `source` shouldn't have an extension: ffmpeg opens images differently when they do, in a way
    FORMATS doesn't allow.
    """
    media = await probe(source)
    if not media.still:
        length = clip_length(media.length, start, length)
    if media.animated_webp:
        source = await unpack_webp(source, media, folder, start, length)
        media, start = replace(media, unpacked_fps=webp.FPS), 0

    output = folder / "output.gif"
    made: tuple[int, int, int] | None = None
    for width, fps in SIZES:
        # don't bother with a size that will clearly be too big still
        if made and (width, fps) != SIZES[-1]:
            old_width, old_fps, old_bytes = made
            if old_bytes * (width / old_width) ** 2 * (fps / old_fps) > max_bytes:
                continue
        await render(source, media, folder, output, width, fps, caption, font, start, length)
        size = output.stat().st_size
        if size <= max_bytes:
            return output
        made = (width, fps, size)
    raise GifError("The GIF comes out too big for Discord. Try a shorter part.")


def clip_length(total: float | None, start: float, length: float | None) -> float:
    """How much of a video to use, in seconds."""
    if length is not None and length <= 0:
        raise GifError("The duration has to be more than 0.")
    if total is not None:
        if start and start >= total:
            raise GifError(f"The start is past the end: it's {total:.1f} seconds long.")
        length = min(length or total, total - start)
    if length is not None and length > MAX_LENGTH + 0.1:
        raise GifError(
            f"That's {length:.0f} seconds, and I stop at {MAX_LENGTH:.0f}. Pick a part of it with the start "
            "and duration in `/gif`, or in **Apps > Make GIF** on the message."
        )
    return min(length or MAX_LENGTH, MAX_LENGTH)


async def unpack_webp(source: Path, media: Media, folder: Path, start: float, length: float) -> Path:
    output = folder / "unpacked"
    width, height = fit(media.width, media.height, min(media.width, SIZES[0][0]))
    args = (source, output, str(start), str(length), str(width), str(height))
    try:
        await run(sys.executable, "-m", "regiolantern.webp", *args)
    except ProcessFailed as err:
        raise GifError("I can't read that WebP. It may be damaged.") from err
    return output


async def probe(source: Path) -> Media:
    if animation := await asyncio.to_thread(webp.read_animation, source):
        width, height = animation.width, animation.height
        if width * height > MAX_WEBP_PIXELS:
            raise GifError(f"That's too large: {width}x{height} pixels.")
        return Media(width, height, sum(animation.frames), still=False, animated_webp=True)
    entries = (
        "stream=codec_type,width,height:stream_disposition=attached_pic"
        ":stream_side_data=rotation:format=format_name,duration"
    )
    try:
        out = await run(
            "ffprobe", "-v", "error", *SAFE_INPUT, "-show_entries", entries, "-of", "json", source
        )
    except ProcessFailed as err:
        raise GifError("I can't read that file. Images, GIFs and videos work.") from err
    data = json.loads(out)
    # the cover of an audio file counts as a video stream
    streams = [
        s
        for s in data.get("streams", [])
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if not streams:
        raise GifError("There's no picture in that file.")
    width, height = streams[0].get("width", 0), streams[0].get("height", 0)
    if not width or not height:
        raise GifError("I can't read that file. It may be damaged.")
    if width * height > MAX_PIXELS:
        raise GifError(f"That's too large: {width}x{height} pixels.")

    still = data["format"]["format_name"] in STILLS
    turn = photo_turn(source) if still else ""
    rotation = next((s["rotation"] for s in streams[0].get("side_data_list", []) if "rotation" in s), 0)
    if turn.startswith("transpose") or not still and abs(int(rotation)) % 180 == 90:
        width, height = height, width
    length = data["format"].get("duration")
    return Media(width, height, float(length) if length and not still else None, still, turn)


def photo_turn(source: Path) -> str:
    """ffmpeg versions differ on whether they follow a photo's EXIF orientation, so it's done here."""
    try:
        # reads the header only, not the picture
        with Image.open(source) as image:
            return TURNS.get(image.getexif().get(0x0112), "")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return ""


async def render(
    source: Path,
    media: Media,
    folder: Path,
    output: Path,
    max_width: int,
    fps: int,
    caption: str,
    font: Path | None,
    start: float,
    length: float | None,
) -> None:
    width, height = fit(media.width, media.height, max_width)
    # one thread: each more holds frames of its own in memory
    inputs = ["-threads", "1", *SAFE_INPUT]
    if media.still:
        inputs += ["-noautorotate"]
        steps = [media.turn] if media.turn else []
    else:
        inputs += ["-ss", str(start), "-t", str(length)]
        if media.unpacked_fps:
            inputs += ["-f", "png_pipe", "-framerate", str(media.unpacked_fps)]
        steps = [f"fps={fps}"]
    inputs += ["-i", source]
    steps += [f"scale={width}:{height}:flags=lanczos", "setsar=1", "format=rgba"]
    frames = f"[0:v]{','.join(steps)}"
    if caption:
        if width < MIN_CAPTION_WIDTH * max_width / SIZES[0][0]:
            raise GifError("That's too narrow to put a caption on.")
        bar = folder / "caption.png"
        bar_height = draw_caption(caption, width, font, bar)
        inputs += ["-i", bar]
        frames += f",pad=iw:ih+{bar_height}:0:{bar_height}:white[padded];[padded][1:v]overlay=format=rgb"

    # the palette is made in a run of its own: in one go, ffmpeg would hold every frame in memory
    palette = folder / "palette.png"
    stats, dither = ("full", "sierra2_4a") if media.still else ("diff", "bayer:bayer_scale=5")
    quiet = ("-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-filter_complex_threads", "1")
    try:
        # "diff" counts a color when it changes to another, so it misses what stays until the end. a
        # blank frame after the last makes everything change
        blank = "" if media.still else ",tpad=stop=1"
        graph = f"{frames}{blank},palettegen=stats_mode={stats}[out]"
        one = ("-frames:v", "1", "-update", "1")
        await run("ffmpeg", *quiet, *inputs, "-filter_complex", graph, "-map", "[out]", *one, palette)
        colors = 2 if caption else 1
        graph = f"{frames}[v];[v][{colors}:v]paletteuse=dither={dither}:diff_mode=rectangle[out]"
        inputs += ["-i", palette]
        await run("ffmpeg", *quiet, *inputs, "-filter_complex", graph, "-map", "[out]", "-loop", "0", output)
    except ProcessFailed as err:
        raise GifError("I couldn't convert that file. It may be damaged.") from err


def fit(width: int, height: int, max_width: int) -> tuple[int, int]:
    """The size to scale to: as wide as allowed, unless that makes it too tall."""
    scale = min(max_width / width, max_width * TALLEST / height)
    return max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)


def fallback_path() -> Path | None:
    return next((path for path in FALLBACK_FONTS if path.is_file()), None)


class CaptionFont:
    """The caption font, with another to draw the characters it doesn't have, and pictures for emoji."""

    def __init__(self, path: Path | None, size: int) -> None:
        self.size = size
        try:
            self.fonts = [ImageFont.truetype(str(path), size)]
        except OSError as err:
            raise GifError("Captions aren't set up: I can't open my font.") from err
        if fallback := fallback_path():
            self.fonts.append(open_chinese(fallback, size))
        # what to draw each character with
        self.looks: dict[str, Look] = {}

    def take_emoji(self, text: str) -> str:
        """Puts one made-up character in place of each emoji, which can be several. From then on it's
        text like any other, that draws as the emoji's picture."""
        stand_ins: dict[str, str] = {}
        result = ""
        for part, name in emoji.split(text):
            # signs like © are only emoji when asked for
            if name is None or len(part) == 1 and has_glyph(self.fonts[0], part):
                result += part
                continue
            if name not in stand_ins:
                stand_ins[name] = chr(FIRST_STAND_IN + len(stand_ins))
                self.looks[stand_ins[name]] = emoji.picture(name, self.size)
            result += stand_ins[name]
        return emoji.INVISIBLE.sub("", result)

    def look_of(self, char: str) -> Look:
        if char not in self.looks:
            self.looks[char] = next((f for f in self.fonts if has_glyph(f, char)), self.fonts[0])
        return self.looks[char]

    def runs(self, text: str) -> list[tuple[Look, str]]:
        """The text in pieces that are each drawn with one thing."""
        return [(look, "".join(chars)) for look, chars in groupby(text, self.look_of)]

    def run_length(self, look: Look, run: str) -> float:
        if isinstance(look, Image.Image):
            return self.size * EMOJI_SPACE * len(run)
        return look.getlength(run)

    def length(self, text: str) -> float:
        return sum(self.run_length(look, run) for look, run in self.runs(text))

    def draw(self, image: Image.Image, middle: float, foot: float, text: str) -> None:
        draw = ImageDraw.Draw(image)
        x = middle - self.length(text) / 2
        for look, run in self.runs(text):
            if isinstance(look, Image.Image):
                for i in range(len(run)):
                    left = x + self.size * (EMOJI_SPACE * (i + 0.5) - 0.5)
                    # a little below the line, so it's level with the capitals
                    image.paste(look, (round(left), round(foot - self.size * 0.85)), look)
            else:
                # "ls": starting at x, with y at the foot of the letters
                draw.text((x, foot), run, fill="black", font=look, anchor="ls")
            x += self.run_length(look, run)


def open_chinese(path: Path, size: int) -> ImageFont.FreeTypeFont:
    """Noto keeps a font per language in one file, which draw some characters differently. The one for
    simplified Chinese has the Japanese and Korean ones too."""
    first = ImageFont.truetype(str(path), size)
    with suppress(OSError):
        for index in count(1):
            font = ImageFont.truetype(str(path), size, index=index)
            if font.getname()[0] == "Noto Sans CJK SC":
                return font
    return first


def has_glyph(font: ImageFont.FreeTypeFont, char: str) -> bool:
    """Pillow can't say, but draws every character a font doesn't have the same way."""
    drawn, missing = font.getmask(char), font.getmask(NO_CHARACTER)
    return drawn.size != missing.size or bytes(drawn) != bytes(missing)


def draw_caption(text: str, width: int, font_path: Path | None, output: Path) -> int:
    """Draws the caption bar, black on white like iFunny's. Returns its height."""
    size = round(width * 0.08)
    font = CaptionFont(font_path, size)
    lines = wrap(font.take_emoji(text), font.length, width * 0.85)
    if len(lines) > MAX_CAPTION_LINES:
        raise GifError("That caption is too long.")
    height = int(size * len(lines) + width * 0.1)
    image = Image.new("RGB", (width, height), "white")
    spacing = height / (len(lines) + 1)
    for i, line in enumerate(lines, 1):
        font.draw(image, width / 2, spacing * i + size / 4, line)
    image.save(output)
    return height


def wrap(text: str, length: Callable[[str], float], max_width: float) -> list[str]:
    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            for i, piece in enumerate(PIECES.findall(word)):
                longer = f"{line} {piece}" if line and i == 0 else line + piece
                if line and length(longer) < max_width:
                    line = longer
                    continue
                if line:
                    lines.append(line)
                # one wider than the bar is broken up
                while length(piece) > max_width:
                    end = next(n for n in range(2, len(piece) + 1) if length(piece[:n]) > max_width) - 1
                    lines.append(piece[:end])
                    piece = piece[end:]
                line = piece
        if line:
            lines.append(line)
    return lines


class ProcessFailed(Exception):
    pass


async def check_ffmpeg() -> str | None:
    """What's wrong with ffmpeg here, if anything. Runs it: one for another kind of processor is found too,
    but won't start."""
    for program in ("ffmpeg", "ffprobe"):
        try:
            await run(program, "-version")
        except (OSError, ProcessFailed) as err:
            return f"{program}: {err}"
    return None


async def run(program: str, *args: str | Path) -> bytes:
    """Runs a program, and stops it if whoever is waiting gives up."""
    # not the bot's tokens
    env = {name: os.environ[name] for name in ("PATH", "SYSTEMROOT") if name in os.environ}
    process = await asyncio.create_subprocess_exec(
        program,
        *map(str, args),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await process.communicate()
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        raise ProcessFailed(err.decode(errors="replace").strip()[-500:])
    return out
