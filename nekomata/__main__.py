"""Starts the bot: python -m nekomata"""

import sys

import discord
from dotenv import load_dotenv

from .bot import Nekomata
from .config import ConfigError, load_config

# "configuration error" in sysexits.h. restarting can't fix one, so the systemd service
# doesn't try (deploy/nekomata.service)
EX_CONFIG = 78


def main() -> int:
    load_dotenv(".env")
    try:
        config = load_config()
        Nekomata(config).run(config.discord_token, root_logger=True)
    except ConfigError as err:
        print(err, file=sys.stderr)
        return EX_CONFIG
    except discord.LoginFailure:
        print("Discord refused DISCORD_TOKEN.", file=sys.stderr)
        return EX_CONFIG
    except discord.PrivilegedIntentsRequired:
        print("Turn on Message Content Intent in the Developer Portal (Bot page).", file=sys.stderr)
        return EX_CONFIG
    return 0


if __name__ == "__main__":
    sys.exit(main())
