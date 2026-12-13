# /// script
# requires-python = ">=3.10"
# dependencies = ["telethon==1.46.0"]
# ///

import argparse
import json
import os
import sys
from getpass import getpass
from pathlib import Path
from tempfile import NamedTemporaryFile

from telethon.errors import RPCError
from telethon.sync import TelegramClient
from telethon.tl.types import Channel, MessageEntityTextUrl


def load_credentials(path):
    with path.open() as config:
        return json.load(config)


def save_credentials(path, credentials):
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as config:
        pending = Path(config.name)
        try:
            json.dump(credentials, config)
            config.flush()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def channel_entity(client, target):
    try:
        channel_id = int(target)
    except ValueError:
        return client.get_input_entity(target)

    try:
        return client.get_input_entity(channel_id)
    except ValueError:
        for dialog in client.iter_dialogs():
            if dialog.id == channel_id:
                return dialog.input_entity
        raise ValueError(f"Channel ID {channel_id} was not found. Run --list-channels.") from None


def main():
    parser = argparse.ArgumentParser(description="Fetch recent Telegram channel posts as JSON Lines.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--setup", action="store_true", help="sign in once in an interactive terminal")
    mode.add_argument("--list-channels", action="store_true", help="show channel names and IDs")
    mode.add_argument("channel", nargs="?", help="public @username or numeric ID from --list-channels")
    parser.add_argument("--limit", type=int, default=30, help="posts to fetch (1–100, default 30)")
    args = parser.parse_args()
    if not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100")
    if args.setup and not sys.stdin.isatty():
        parser.error("Run --setup in an interactive terminal.")

    os.umask(0o077)
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "telegram-fetch"
    config_path = config_dir / "credentials.json"
    if config_path.is_file():
        credentials = load_credentials(config_path)
    elif args.setup:
        api_id = input("Telegram API ID: ").strip()
        if not api_id.isascii() or not api_id.isdecimal() or int(api_id) == 0:
            parser.error("Enter the numeric API ID from Telegram's API development tools.")
        credentials = {
            "api_id": int(api_id),
            "api_hash": getpass("Telegram API hash: ").strip(),
        }
        if not credentials["api_hash"]:
            parser.error("Enter the API hash from Telegram's API development tools.")
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        parser.error("Run --setup in an interactive terminal first.")

    client = TelegramClient(
        str(config_dir / "account"),
        **credentials,
        receive_updates=False,
        connection_retries=2,
        request_retries=2,
        flood_sleep_threshold=0,
    )
    try:
        if args.setup:
            client.start(code_callback=lambda: getpass("Telegram login code: "))
            if not config_path.exists():
                save_credentials(config_path, credentials)
            print("Telegram session is ready.")
            return

        client.connect()
        if not client.is_user_authorized():
            parser.error("Run --setup to sign in again.")

        if args.list_channels:
            for dialog in client.iter_dialogs():
                if isinstance(dialog.entity, Channel) and dialog.entity.broadcast:
                    print(f"{dialog.id}\t{dialog.name}")
            return

        channel = channel_entity(client, args.channel)
        for post in client.get_messages(channel, limit=args.limit):
            print(
                json.dumps(
                    {
                        "id": post.id,
                        "date": post.date.isoformat(),
                        "text": post.raw_text or "",
                        "links": [
                            entity.url
                            for entity in getattr(post, "entities", None) or []
                            if isinstance(entity, MessageEntityTextUrl)
                        ],
                    },
                    ensure_ascii=False,
                )
            )
    finally:
        client.disconnect()


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ValueError, RPCError) as error:
        sys.exit(f"Telegram fetch: {error}")
    except KeyboardInterrupt:
        sys.exit(130)
