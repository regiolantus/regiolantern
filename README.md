# Regiolantern

The Discord bot for [my site](https://site.regiolantus.workers.dev). Each [rambling](https://site.regiolantus.workers.dev/ramblings) gets a Discord thread, and comments go both ways between the two.

## How it works

1. The site announces a new rambling through a webhook. The bot opens a thread under the announcement and pins a notice that messages there are public.
2. The bot sends new, edited and deleted messages in that thread to the site, under the author's server nickname.
3. The site posts its own comments into the thread through the same webhook. The bot ignores webhooks and bots, so nothing loops.
4. Every five minutes the bot compares threads with the site and fixes anything either one missed. Once a day it does this for whole threads instead of the latest 100 messages.

It reads only the announcement channel and those threads. Deleting a thread removes its messages from the site.

`/open-thread <slug>` announces an older rambling that has no thread yet. Only the bot's owner can use it.

## Layout

| path | what |
| --- | --- |
| `regiolantern/cogs/` | one file per feature. To add one, write a cog and list it in `COGS` in `bot.py` |
| `regiolantern/site.py` | client for the site, with the sync API described at the top |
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
   `https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=2252109051415552`

   That grants View Channels, Send Messages, Embed Links, Read Message History, Create Public Threads, Send Messages in Threads and Pin Messages.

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
sudo systemctl restart regiolantern
```
