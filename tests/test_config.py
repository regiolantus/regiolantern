from pathlib import Path

import pytest

from regiolantern.bot import COGS, Regiolantern
from regiolantern.config import ConfigError, load_config

ENV = {
    "DISCORD_TOKEN": "bot-token",
    "RAMBLINGS_CHANNEL_ID": "10",
    "SITE_URL": "https://site.test/",
    "DISCORD_SYNC_TOKEN": "sync-token",
}


def test_reads_the_settings():
    config = load_config(ENV)
    assert config.ramblings_channel_id == 10
    assert config.site_url == "https://site.test"


def test_tokens_stay_out_of_the_repr():
    assert "token" not in repr(load_config(ENV)).replace("_token", "")


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"DISCORD_TOKEN": " "}, "DISCORD_TOKEN"),
        ({"RAMBLINGS_CHANNEL_ID": "general"}, "RAMBLINGS_CHANNEL_ID"),
        ({"SITE_URL": "http://site.test"}, "https"),
        ({"SITE_URL": "site.test"}, "https"),
    ],
)
def test_refuses_unusable_settings(change, problem):
    with pytest.raises(ConfigError, match=problem):
        load_config(ENV | change)


def test_allows_http_for_a_local_site():
    assert load_config(ENV | {"SITE_URL": "http://localhost:4321"}).site_url == "http://localhost:4321"


def test_reminders_have_a_default_place():
    assert load_config(ENV).data_dir == Path("data")


def test_the_caption_font_sits_with_the_data_unless_told_otherwise():
    assert load_config(ENV | {"DATA_DIR": "/data"}).caption_font == Path("/data/futura.otf")
    assert load_config(ENV | {"CAPTION_FONT": "/fonts/a.otf"}).caption_font == Path("/fonts/a.otf")


async def test_the_bot_loads_its_features(tmp_path):
    bot = Regiolantern(load_config(ENV | {"DATA_DIR": str(tmp_path / "new")}))
    for cog in COGS:
        await bot.load_extension(cog)
    assert {c.name for c in bot.tree.get_commands()} == {"open-thread", "remind", "gif", "Make GIF"}
    # what discord would be sent
    assert all(c.to_dict(bot.tree) for c in bot.tree.get_commands())
    await bot.close()


def test_an_unusable_data_dir_is_a_config_error(tmp_path):
    (tmp_path / "file").touch()
    with pytest.raises(ConfigError, match="DATA_DIR"):
        Regiolantern(load_config(ENV | {"DATA_DIR": str(tmp_path / "file")}))
