"""Reads animated WebP, which ffmpeg can't. Pillow can, and turns it into something ffmpeg reads.

Unpacking runs as a process of its own (python -m regiolantern.webp), so that a file that takes too
long or too much memory can be stopped without the bot.
"""

import io
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

# frames a second to unpack
FPS = 15
ANIMATED = 0x02


@dataclass(frozen=True)
class Animation:
    width: int
    height: int
    # how long each frame is shown, in seconds
    frames: tuple[float, ...]


def read_animation(source: Path) -> Animation | None:
    """What an animated WebP's headers say, without decoding it. None for any other file."""
    with source.open("rb") as file:
        # the layout: https://developers.google.com/speed/webp/docs/riff_container
        head = file.read(30)
        if head[:4] != b"RIFF" or head[8:16] != b"WEBPVP8X" or len(head) < 30 or not head[20] & ANIMATED:
            return None
        width = int.from_bytes(head[24:27], "little") + 1
        height = int.from_bytes(head[27:30], "little") + 1
        frames = []
        position = 12
        while len(chunk := file.read(8) if file.seek(position) else b"") == 8:
            size = int.from_bytes(chunk[4:], "little")
            if chunk[:4] == b"ANMF":
                milliseconds = int.from_bytes(file.read(16)[12:15], "little")
                # browsers show frames that claim to be this short for longer too
                frames.append((milliseconds if milliseconds > 10 else 100) / 1000)
            position += 8 + size + size % 2
    return Animation(width, height, tuple(frames)) if frames else None


def unpack(source: Path, output: Path, start: float, length: float, width: int, height: int) -> None:
    """Writes the frames as PNGs, one after the other in one file, FPS of them for each second."""
    animation = read_animation(source)
    with Image.open(source) as image, output.open("wb") as file:
        written, shown_until = 0, 0.0
        for index, lasts in enumerate(animation.frames):
            shown_until += lasts
            png = b""
            while written / FPS < length and start + written / FPS < shown_until:
                if not png:
                    image.seek(index)
                    frame = image.convert("RGBA").resize((width, height), Image.Resampling.LANCZOS)
                    buffer = io.BytesIO()
                    frame.save(buffer, "PNG", compress_level=1)
                    png = buffer.getvalue()
                file.write(png)
                written += 1
            if written / FPS >= length:
                break


if __name__ == "__main__":
    unpack(Path(sys.argv[1]), Path(sys.argv[2]), *map(float, sys.argv[3:5]), *map(int, sys.argv[5:7]))
