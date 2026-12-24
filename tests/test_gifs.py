import asyncio
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from PIL import Image, ImageFont

from regiolantern import emoji, gifs
from regiolantern.cogs import gifs as cog_module
from regiolantern.cogs.gifs import NOTHING_THERE, GifForm, Gifs, Source, download, find_source
from regiolantern.gifs import GifError, clip_length, fit, make_gif, parse_seconds, probe, wrap
from regiolantern.webp import read_animation

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg isn't installed")
PLENTY = 10 * 1024 * 1024
CDN = "https://cdn.discordapp.com/attachments/1/2/"


# --- converting --------------------------------------------------------------------


@pytest.fixture(scope="session")
def font(tmp_path_factory) -> Path:
    """The font that comes with Pillow, as a file."""
    path = tmp_path_factory.mktemp("font") / "font.ttf"
    path.write_bytes(ImageFont.load_default(20).font_bytes)
    return path


def ffmpeg(*args: Any) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, args)], check=True)


def clip(path: Path, size: str = "320x180", seconds: float = 2, *options: str) -> Path:
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:r=20:d={seconds}", *options, path)
    return path


@pytest.mark.parametrize(("typed", "seconds"), [("5", 5), ("1:30", 90), ("01:02:03.5", 3723.5)])
def test_reads_times(typed, seconds):
    assert parse_seconds(typed) == seconds


@pytest.mark.parametrize("typed", ["soon", "-5", "1:2:3:4", "", "inf", "nan", "1:"])
def test_refuses_what_is_no_time(typed):
    with pytest.raises(GifError, match="time"):
        parse_seconds(typed)


def test_clips_have_a_longest_length():
    assert clip_length(4, 0, None) == 4
    assert clip_length(100, 95, None) == 5
    assert clip_length(100, 10, 3) == 3
    assert clip_length(None, 0, None) == gifs.MAX_LENGTH
    for total, start, length in ((100, 0, None), (None, 0, 60), (10, 10, None), (10, 0, 0)):
        with pytest.raises(GifError):
            clip_length(total, start, length)


def test_sizes_fit_a_box():
    assert fit(1920, 1080, 480) == (480, 270)
    assert fit(1080, 1920, 480) == (480, 854)
    width, height = fit(100, 10000, 480)
    assert height <= 854 and width >= 2


def test_captions_wrap(font):
    drawn = ImageFont.truetype(str(font), 40)
    lines = wrap("one two three four\nfive " + "x" * 60, drawn.getlength, 300)
    assert "".join(lines).replace(" ", "") == "onetwothreefourfive" + "x" * 60
    assert all(drawn.getlength(line) <= 300 for line in lines)
    assert "five" in lines


def test_chinese_wraps_between_characters():
    # as if every character were 10 wide
    def wrapped(text: str) -> list[str]:
        return wrap(text, lambda s: len(s) * 10, 55)

    assert wrapped("ok 今天天气很好") == ["ok 今天", "天气很好"]
    assert wrapped("今天天气好，走吧") == ["今天天气", "好，走吧"]
    assert wrapped("今天天气「好」") == ["今天天气", "「好」"]
    assert wrapped("don't stop") == ["don't", "stop"]


THUMB, FAMILY, FLAG, HEART = "👍🏽", "👨‍👩‍👧", "🇯🇵", "❤️"


def test_finds_whole_emoji():
    found = list(emoji.split(f"a{THUMB}{FAMILY}{FLAG}{HEART}1️⃣1"))
    assert [text for text, _ in found] == ["a", THUMB, FAMILY, FLAG, HEART, "1️⃣", "1"]
    assert [name for _, name in found] == [
        None,
        "1f44d-1f3fd.png",
        "1f468-200d-1f469-200d-1f467.png",
        "1f1ef-1f1f5.png",
        "2764.png",
        "31-20e3.png",
        None,
    ]
    # with or without the invisible characters some keyboards leave out
    assert next(emoji.split("❤‍🔥"))[1] == next(emoji.split("❤️‍🔥"))[1] == "2764-fe0f-200d-1f525.png"


def test_every_emoji_has_a_picture_that_opens():
    assert len(emoji.names()) > 3500
    assert emoji.picture(emoji.names()["😂"], 38).size == (38, 38)


def test_emoji_are_drawn_and_wrapped_whole(font, tmp_path):
    drawn = gifs.CaptionFont(font, 40)
    text = drawn.take_emoji(f"hi {FAMILY}{FAMILY}{THUMB}\u200d ©")
    # one character each, and nothing invisible left to draw as a box
    assert len(text) == len("hi 123 ©") and text[3] == text[4] != text[5] and text.endswith(" ©")
    assert drawn.length(text[3:6]) == pytest.approx(3 * 40 * gifs.EMOJI_SPACE)

    gifs.draw_caption("🟥" * 30, 480, font, tmp_path / "caption.png")
    with Image.open(tmp_path / "caption.png") as image:
        colors = {color for _, color in image.getcolors(1 << 20)}
        # all of them inside the bar, over several lines
        assert image.height > 100 and (255, 255, 255) in colors
        assert any(r > 200 and g < 80 and b < 100 for r, g, b in colors)
        assert all(image.getpixel((x, y)) == (255, 255, 255) for x in (5, 474) for y in range(image.height))


def test_only_missing_characters_take_the_fallback(font, monkeypatch):
    fallback = gifs.fallback_path()
    if not fallback:
        pytest.skip("no fallback font is installed")
    mixed = gifs.CaptionFont(font, 40)
    main, other = mixed.fonts
    assert mixed.runs("hi 你好!") == [(main, "hi "), (other, "你好"), (main, "!")]
    assert mixed.length("hi 你好!") == main.getlength("hi ") + other.getlength("你好") + main.getlength("!")

    monkeypatch.setattr(gifs, "FALLBACK_FONTS", ())
    alone = gifs.CaptionFont(font, 40)
    assert alone.runs("hi 你好") == [(alone.fonts[0], "hi 你好")]


@needs_ffmpeg
@pytest.mark.parametrize("name", ["in.gif", "in.mp4", "in.webm"])
async def test_moving_pictures_become_gifs(tmp_path, font, name):
    source = clip(tmp_path / name)
    plain = await make_gif(source, tmp_path, PLENTY)
    with Image.open(plain) as image:
        assert image.format == "GIF" and image.size == (480, 270)
        assert image.n_frames > 20
    captioned = await make_gif(source, tmp_path, PLENTY, "when it works", font)
    with Image.open(captioned) as image:
        assert image.n_frames > 20
        assert image.width == 480 and image.height > 300
        assert image.convert("RGB").getpixel((2, 2)) == (255, 255, 255)


COLORS = ("red", "lime", "blue")


def animated_webp(path: Path, milliseconds: int = 400, size: tuple[int, int] = (320, 180)) -> Path:
    first, *others = [Image.new("RGB", size, color) for color in COLORS]
    first.save(path, "WEBP", save_all=True, append_images=others, duration=milliseconds, lossless=True)
    return path


def test_reads_the_headers_of_animated_webps(tmp_path):
    animation = read_animation(animated_webp(tmp_path / "in"))
    assert (animation.width, animation.height, animation.frames) == (320, 180, (0.4, 0.4, 0.4))
    assert read_animation(animated_webp(tmp_path / "in", 0)).frames == (0.1, 0.1, 0.1)
    Image.new("RGB", (9, 9)).save(tmp_path / "still", "WEBP")
    (tmp_path / "empty").touch()
    assert read_animation(tmp_path / "still") is None
    assert read_animation(tmp_path / "empty") is None


@needs_ffmpeg
async def test_animated_webps_keep_moving(tmp_path, font):
    source = animated_webp(tmp_path / "in")
    gif = await make_gif(source, tmp_path, PLENTY, "caption", font)
    assert (await probe(gif)).length == pytest.approx(1.2, abs=0.1)
    with Image.open(gif) as image:
        seen = []
        for index in range(image.n_frames):
            image.seek(index)
            pixel = image.convert("RGB").getpixel((240, image.height - 20))
            seen.append(COLORS[pixel.index(max(pixel))])
    assert list(dict.fromkeys(seen)) == list(COLORS)

    part = await make_gif(source, tmp_path, PLENTY, start=0.8, length=0.4)
    with Image.open(part) as image:
        assert image.convert("RGB").getpixel((240, 100))[2] > 240


@needs_ffmpeg
async def test_refuses_webps_it_cannot_take(tmp_path):
    source = animated_webp(tmp_path / "in")
    data = bytearray(source.read_bytes())
    (tmp_path / "cut").write_bytes(data[:80])
    with pytest.raises(GifError, match="damaged"):
        await make_gif(tmp_path / "cut", tmp_path, PLENTY)
    data[24:30] = b"\xff" * 6
    source.write_bytes(data)
    with pytest.raises(GifError, match="too large"):
        await make_gif(source, tmp_path, PLENTY)


@needs_ffmpeg
@pytest.mark.parametrize("name", ["in.png", "in.jpg"])
async def test_still_images_become_still_gifs(tmp_path, font, name):
    Image.new("RGB", (640, 360), "red").save(tmp_path / name)
    # as downloads are kept: without an extension
    source = (tmp_path / name).rename(tmp_path / "original")
    with Image.open(await make_gif(source, tmp_path, PLENTY, "caption", font)) as image:
        assert image.format == "GIF" and image.n_frames == 1
        red, green, blue = image.convert("RGB").getpixel((240, image.height - 20))
        assert red > 245 and green < 10 and blue < 10


@needs_ffmpeg
async def test_photos_come_out_the_right_way_up(tmp_path):
    photo = Image.new("RGB", (400, 200), "red")
    photo.paste("blue", (0, 0, 200, 200))
    exif = Image.Exif()
    # turned a quarter clockwise to view: the left side ends up on top
    exif[0x0112] = 6
    photo.save(tmp_path / "in", "JPEG", exif=exif)
    with Image.open(await make_gif(tmp_path / "in", tmp_path, PLENTY)) as image:
        assert image.height > image.width
        assert image.convert("RGB").getpixel((image.width // 2, 20))[2] > 200


@needs_ffmpeg
async def test_only_the_part_asked_for_is_used(tmp_path):
    source = clip(tmp_path / "in.mp4", seconds=20)
    with pytest.raises(GifError, match="20 seconds"):
        await make_gif(source, tmp_path, PLENTY)
    gif = await make_gif(source, tmp_path, PLENTY, start=18, length=1)
    assert (await probe(gif)).length == pytest.approx(1, abs=0.1)


@needs_ffmpeg
async def test_shrinks_until_it_fits(tmp_path):
    source = clip(tmp_path / "in.mp4")
    full = (await make_gif(source, tmp_path, PLENTY)).stat().st_size
    smaller = await make_gif(source, tmp_path, full - 1)
    assert smaller.stat().st_size < full
    with Image.open(smaller) as image:
        assert image.width < 480
    with pytest.raises(GifError, match="too big"):
        await make_gif(source, tmp_path, 1000)


@needs_ffmpeg
async def test_refuses_files_that_point_to_others(tmp_path):
    clip(tmp_path / "secret.ts", "320x180", 1, "-c:v", "mpeg2video")
    playlist = tmp_path / "playlist"
    playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nsecret.ts\n#EXT-X-ENDLIST\n")
    concat = tmp_path / "concat"
    concat.write_text("ffconcat version 1.0\nfile secret.ts\n")
    # ffmpeg would follow them if it were let
    await gifs.run("ffprobe", "-v", "error", concat)
    for source in (playlist, concat):
        with pytest.raises(GifError, match="can't read"):
            await make_gif(source, tmp_path, PLENTY)


@needs_ffmpeg
async def test_explains_what_it_cannot_use(tmp_path, font):
    (tmp_path / "text").write_text("hello")
    with pytest.raises(GifError, match="can't read"):
        await make_gif(tmp_path / "text", tmp_path, PLENTY)
    Image.new("RGB", (20, 2000)).save(tmp_path / "thin", "PNG")
    with pytest.raises(GifError, match="narrow"):
        await make_gif(tmp_path / "thin", tmp_path, PLENTY, "caption", font)
    Image.new("RGB", (200, 200)).save(tmp_path / "ok", "PNG")
    with pytest.raises(GifError, match="font"):
        await make_gif(tmp_path / "ok", tmp_path, PLENTY, "caption", tmp_path / "missing.otf")


@needs_ffmpeg
async def test_giving_up_stops_ffmpeg(monkeypatch):
    started = []
    create = asyncio.create_subprocess_exec

    async def spy(*args: Any, **options: Any) -> Any:
        started.append(await create(*args, **options))
        return started[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await gifs.run("ffmpeg", "-re", "-f", "lavfi", "-i", "testsrc2", "-f", "null", "-")
    assert started[0].returncode is not None


async def test_notices_an_ffmpeg_that_does_not_run(monkeypatch):
    broken = AsyncMock(side_effect=OSError(8, "Exec format error"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", broken)
    assert "Exec format error" in await gifs.check_ffmpeg()


@needs_ffmpeg
async def test_is_happy_with_one_that_does():
    assert await gifs.check_ffmpeg() is None


# --- finding the picture ----------------------------------------------------------------


def attachment(name: str = "cat.png", kind: str | None = "image/png") -> Any:
    spoiler = name.startswith("SPOILER_")
    return SimpleNamespace(filename=name, content_type=kind, url=CDN + name, is_spoiler=lambda: spoiler)


def message(**changes: Any) -> Any:
    fields = {"attachments": [], "embeds": [], "message_snapshots": [], "reference": None}
    return MagicMock(spec=discord.Message, **(fields | changes))


PICKED = discord.Embed.from_dict(
    {
        "type": "gifv",
        "url": "https://tenor.com/view/cat-1",
        "thumbnail": {"url": "https://media.tenor.com/a/cat.png"},
        "video": {
            "url": "https://media.tenor.com/a/cat.mp4",
            "proxy_url": "https://images-ext-1.discordapp.net/external/x/https/media.tenor.com/a/cat.mp4",
        },
    }
)


def test_asks_discord_for_the_whole_animation():
    def found(url: str, flags: int = 0) -> str:
        thumbnail = {"url": "https://x.test/a", "proxy_url": url, "flags": flags}
        return find_source(
            message(embeds=[discord.Embed.from_dict({"type": "image", "thumbnail": thumbnail})])
        ).url

    proxy = "https://images-ext-1.discordapp.net/external/x/https/pbs.twimg.com/"
    assert found(proxy + "a.webp") == proxy + "a.webp?animated=true"
    assert found(proxy + "a?b", discord.AttachmentFlags(animated=True).value) == proxy + "a?b&animated=true"
    assert found(proxy + "a.png") == proxy + "a.png"


def test_finds_what_was_posted():
    text = attachment("notes.txt", "text/plain")
    assert find_source(message(attachments=[text, attachment()])) == Source(CDN + "cat.png", "cat")
    assert find_source(message(embeds=[PICKED])).url == PICKED.video.proxy_url
    forwarded = SimpleNamespace(attachments=[attachment()], embeds=[])
    assert find_source(message(message_snapshots=[forwarded])).name == "cat"
    assert find_source(message(attachments=[attachment("SPOILER_a.png")])).spoiler
    article = discord.Embed.from_dict({"type": "article", "thumbnail": {"url": CDN + "a.png"}})
    assert find_source(message(attachments=[text], embeds=[article])) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest",
        "https://169.254.169.254/latest",
        "http://cdn.discordapp.com/a.png",
        "https://cdn.discordapp.com.evil.test/a.png",
        "https://cdn.discordapp.com@evil.test/a.png",
        "file:///etc/passwd",
    ],
)
async def test_downloads_only_from_discord(tmp_path, monkeypatch, url):
    session = MagicMock()
    monkeypatch.setattr(cog_module.aiohttp, "ClientSession", session)
    with pytest.raises(GifError, match="on Discord"):
        await download(Source(url), tmp_path / "file")
    session.assert_not_called()


# --- answering --------------------------------------------------------------------------

EVERYTHING = discord.Permissions.all()


@pytest.fixture
def cog(monkeypatch):
    async def fake_make(source: Path, folder: Path, *args: Any) -> Path:
        cog.asked.append(args)
        if cog.fails:
            raise cog.fails
        (folder / "output.gif").write_bytes(b"GIF89a")
        return folder / "output.gif"

    monkeypatch.setattr(cog_module, "download", AsyncMock())
    monkeypatch.setattr(cog_module, "make_gif", fake_make)
    cog = Gifs(SimpleNamespace(config=SimpleNamespace(caption_font=Path("font.otf"))))
    cog.asked, cog.fails = [], None
    return cog


GUILD = SimpleNamespace(filesize_limit=1234)


def interaction(**changes: Any) -> Any:
    fields = {
        "user": SimpleNamespace(id=7),
        "guild": GUILD,
        "channel": SimpleNamespace(id=30),
        "permissions": EVERYTHING,
        "response": SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), send_modal=AsyncMock()),
        "followup": SimpleNamespace(send=AsyncMock()),
        "delete_original_response": AsyncMock(),
    }
    return SimpleNamespace(**(fields | changes))


def context(replied: Any = None, **changes: Any) -> Any:
    reference = replied and SimpleNamespace(message_id=1, resolved=replied)
    fields = {
        "author": SimpleNamespace(id=7),
        "guild": GUILD,
        "channel": SimpleNamespace(id=30),
        "message": message(reference=reference),
        "permissions": EVERYTHING,
        "bot_permissions": EVERYTHING,
        "typing": MagicMock(),
        "reply": AsyncMock(),
        "send": AsyncMock(),
    }
    return SimpleNamespace(**(fields | changes))


async def test_the_slash_command_posts_a_gif(cog):
    it = interaction()
    await cog.gif_command.callback(cog, it, attachment(), "hi <:pog:123>", "1:00", "3")
    assert it.followup.send.await_args.kwargs["file"].filename == "cat.gif"
    assert cog.asked == [(1234, "hi :pog:", Path("font.otf"), 60, 3)]
    assert not cog.waiting


async def test_problems_are_told_only_to_who_asked(cog):
    it = interaction()
    await cog.gif_command.callback(cog, it, attachment("a.txt", "text/plain"))
    assert it.response.send_message.await_args.kwargs["ephemeral"]

    it = interaction()
    await cog.gif_command.callback(cog, it, attachment(), start="soon")
    assert it.response.send_message.await_args.kwargs["ephemeral"]
    it.response.defer.assert_not_awaited()

    for problem, said in ((GifError("too long"), "too long"), (RuntimeError("secret"), "went wrong")):
        cog.fails = problem
        it = interaction()
        await cog.gif_command.callback(cog, it, attachment())
        it.delete_original_response.assert_awaited_once()
        assert said in it.followup.send.await_args.args[0]
        assert it.followup.send.await_args.kwargs["ephemeral"]
        assert not cog.waiting


async def test_nobody_posts_where_they_may_not(cog):
    it = interaction(permissions=discord.Permissions(view_channel=True, send_messages=True))
    await cog.gif_command.callback(cog, it, attachment())
    assert "can't post" in it.response.send_message.await_args.args[0]
    ctx = context(message(attachments=[attachment()]), permissions=discord.Permissions.none())
    await cog.gif_reply.callback(cog, ctx, caption="hi")
    assert "can't post" in ctx.reply.await_args.args[0]
    assert not cog.asked


async def test_one_gif_each_and_a_short_line(cog):
    cog.waiting = {7}
    with pytest.raises(GifError, match="last one"):
        await cog.make(7, GUILD, Source(CDN))
    cog.waiting = {1, 2, 3}
    with pytest.raises(GifError, match="busy"):
        await cog.make(7, GUILD, Source(CDN))
    assert cog.waiting == {1, 2, 3}


async def test_the_menu_asks_for_a_caption(cog):
    it = interaction()
    await cog.make_gif_menu(it, message())
    assert it.response.send_message.await_args.args[0] == NOTHING_THERE

    await cog.make_gif_menu(it, message(embeds=[PICKED]))
    form = it.response.send_modal.await_args.args[0]
    assert isinstance(form, GifForm) and form.to_dict()
    form.caption.component._value = "from the form"
    await form.on_submit(it)
    assert cog.asked[0][1] == "from the form"
    assert it.followup.send.await_args.kwargs["file"].filename == "gif.gif"


async def test_a_reply_captions_the_message_it_answers(cog):
    ctx = context(message(attachments=[attachment("theirs.gif", "image/gif")]))
    await cog.gif_reply.callback(cog, ctx, caption="same")
    assert ctx.reply.await_args.kwargs["file"].filename == "theirs.gif"
    assert cog.asked[0][1] == "same"

    ctx = context(message())
    await cog.gif_reply.callback(cog, ctx, caption="same")
    assert ctx.reply.await_args.args[0] == NOTHING_THERE


async def test_a_reply_without_attach_files_says_so(cog):
    allowed = discord.Permissions(view_channel=True, send_messages=True, read_message_history=True)
    ctx = context(message(attachments=[attachment()]), bot_permissions=allowed)
    await cog.gif_reply.callback(cog, ctx, caption="hi")
    assert "Attach Files" in ctx.reply.await_args.args[0]


async def test_answers_without_replying_when_it_cannot_read_history(cog):
    allowed = discord.Permissions(view_channel=True, send_messages=True, attach_files=True)
    ctx = context(message(attachments=[attachment()]), bot_permissions=allowed)
    await cog.gif_reply.callback(cog, ctx, caption="hi")
    assert ctx.send.await_args.kwargs["file"].filename == "cat.gif"
    ctx = context(message(), bot_permissions=allowed)
    await cog.gif_reply.callback(cog, ctx, caption="hi")
    assert ctx.send.await_args.args[0] == NOTHING_THERE
    ctx.reply.assert_not_awaited()


async def test_a_reply_that_breaks_is_answered(cog):
    cog.fails = OSError(8, "Exec format error")
    ctx = context(message(attachments=[attachment()]))
    await cog.gif_reply.callback(cog, ctx, caption="hi")
    assert "went wrong" in ctx.reply.await_args.args[0]
    assert not cog.waiting
