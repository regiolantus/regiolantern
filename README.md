# Regiolantern

The Discord bot for [my site](https://site.regiolantus.workers.dev). Each [rambling](https://site.regiolantus.workers.dev/ramblings) gets a Discord thread, and comments go both ways between the two.

## How it works

1. The site announces a new rambling through a webhook. The bot opens a thread under the announcement and pins a notice that messages there are public.
2. The bot sends new, edited and deleted messages in that thread to the site, under the author's server nickname.
3. The site posts its own comments into the thread through the same webhook. The bot ignores webhooks and bots, so nothing loops.
4. Every five minutes the bot compares threads with the site and fixes anything either one missed. Once a day it does this for whole threads instead of the latest 100 messages.

For this it reads only the announcement channel and those threads. Deleting a thread removes its messages from the site.

`/open-thread <slug>` announces an older rambling that has no thread yet. Only the bot's owner can use it.

## Reminders

| command | what |
| --- | --- |
| `/remind set text time [date] [repeat] [private] [timezone]` | set one, e.g. `text:Raid time:6:30pm repeat:tue, thu` |
| `/remind list` | see yours |
| `/remind cancel` | cancel one. Moderators (Manage Messages) can also cancel anyone's repeating one that posts in a channel, by the number in its ping |
| `/remind timezone` | set your time zone. Discord doesn't tell bots, so the first reminder needs it |

A reminder pings only whoever set it, in the channel it was set in, or by DM with `private`. If the bot can't post in the channel any more, it sends a DM instead. Times follow the member's own clock, daylight saving included. Reminders that came due while the bot was down are sent, marked late, when it's back.

Reminders and time zones are kept in `reminders.db`, a SQLite file in `DATA_DIR`. Back it up to keep them.

## GIFs

Makes an image, GIF or video posted on Discord into a GIF, with a caption in a white bar on top if you like. There are three ways to ask:

- `/gif file [caption] [start] [duration]` with a file of your own
- right-click anyone's message (hold it on a phone), then **Apps > Make GIF**
- reply to anyone's message with `r!gif your caption`, or `@Regiolantern gif your caption`

Discord doesn't tell bots which message a slash command replies to, which is why `/gif` itself can't caption someone else's.

Videos can be up to 15 seconds; pick a part of a longer one with `start` and `duration`. A GIF too big for the server is made smaller until it fits.

It needs [ffmpeg](https://ffmpeg.org), and a font for the captions: `futura.otf` in `DATA_DIR`, or wherever `CAPTION_FONT` says. The font isn't in this repo because it isn't free to share. Characters it doesn't have, like Chinese, are drawn in Noto Sans CJK if that's installed. Emoji are pictures from [Twemoji](https://github.com/jdecked/twemoji), licensed under [CC-BY 4.0](https://creativecommons.org/licenses/by/4.0/). A server's own emoji are written as their name.

## Layout

| path | what |
| --- | --- |
| `regiolantern/cogs/` | one file per feature. To add one, write a cog and list it in `COGS` in `bot.py` |
| `regiolantern/site.py` | client for the site, with the sync API described at the top |
| `regiolantern/schedule.py` | reads the times, dates and repeats people type, and works out when they fall |
| `regiolantern/reminders.py` | where reminders are kept |
| `regiolantern/gifs.py` | makes GIFs with ffmpeg, and draws the captions |
| `regiolantern/emoji.py` | finds emoji, and has a picture of each in `twemoji.zip` |
| `regiolantern/webp.py` | reads animated WebP, which ffmpeg can't |
| `regiolantern/text.py` | turns Discord messages into plain text |
| `deploy/` | the systemd service |

## Local dev

Needs [uv](https://docs.astral.sh/uv/).

```sh
uv sync
cp .env.example .env     # fill it in; never commit it
uv run python -m regiolantern
uv run pytest
uv run ruff check . && uv run ruff format .
```

## Discord setup

1. In the [Developer Portal](https://discord.com/developers/applications), open the application's **Bot** page and turn on **Message Content Intent**.
2. Invite it with this link, using the application ID from **General Information**:
   `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=2252109051448320`

   That grants View Channels, Send Messages, Embed Links, Attach Files, Read Message History, Create Public Threads, Send Messages in Threads and Pin Messages.

## Server setup

For Oracle Linux 8. The bot only makes outgoing connections, so no ports need opening.

```sh
sudo dnf install -y git python3.12
sudo useradd --system --no-create-home --home-dir /opt/regiolantern --shell /sbin/nologin regiolantern
sudo git clone https://github.com/regiolantus/regiolantern.git /opt/regiolantern
sudo python3.12 -m venv /opt/regiolantern/.venv
sudo /opt/regiolantern/.venv/bin/pip install -e /opt/regiolantern

# settings, readable by the bot only
sudo install -m 600 -o regiolantern -g regiolantern /opt/regiolantern/.env.example /opt/regiolantern/.env
sudo vi /opt/regiolantern/.env

# ffmpeg, which Oracle Linux doesn't package. it has to match the processor: amd64, or arm64 on ARM
arch=$(uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')
curl -LO https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-$arch-static.tar.xz
tar xf ffmpeg-release-$arch-static.tar.xz
sudo install -m 755 ffmpeg-*-$arch-static/ffmpeg ffmpeg-*-$arch-static/ffprobe /usr/local/bin/

# the caption font, copied to the server beforehand
sudo install -d -m 700 -o regiolantern -g regiolantern /var/lib/regiolantern
sudo install -m 600 -o regiolantern -g regiolantern futura.otf /var/lib/regiolantern/futura.otf

# the one for Chinese, Japanese and Korean captions
sudo dnf install -y google-noto-sans-cjk-ttc-fonts

# lets systemd run it under SELinux
sudo restorecon -R /opt/regiolantern
sudo cp /opt/regiolantern/deploy/regiolantern.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now regiolantern
```

Logs: `sudo journalctl -u regiolantern -f`

To update:

```sh
sudo git -C /opt/regiolantern pull
sudo /opt/regiolantern/.venv/bin/pip install -e /opt/regiolantern
# in case the service changed
sudo cp /opt/regiolantern/deploy/regiolantern.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart regiolantern
```
