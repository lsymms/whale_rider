"""Send an explicit message to the Telegram chat configured in the repository .env."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]


def load_env(path: Path) -> None:
    """Load simple .env entries without overwriting process environment values."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing environment file: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key.replace("_", "").isalnum():
            os.environ.setdefault(key, value.strip().strip("\"'"))


def send_message(text: str) -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set in .env.")

    payload: dict[str, object] = {"chat_id": chat_id, "text": text}
    thread_id = os.environ.get("TELEGRAM_MESSAGE_THREAD_ID", "").strip()
    if thread_id:
        try:
            payload["message_thread_id"] = int(thread_id)
        except ValueError as error:
            raise ValueError("TELEGRAM_MESSAGE_THREAD_ID must be an integer when set.") from error

    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=15) as response:
            body = json.loads(response.read())
    except HTTPError as error:
        raise RuntimeError(f"Telegram rejected the message (HTTP {error.code}).") from error
    except URLError as error:
        raise RuntimeError("Could not reach Telegram. Check the network connection.") from error

    if not body.get("ok"):
        raise RuntimeError("Telegram rejected the message.")
    return int(body["result"]["message_id"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("message", help="Message text to send.")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env", help="Path to .env (default: repository .env).")
    args = parser.parse_args()
    try:
        load_env(args.env_file)
        message_id = send_message(args.message)
    except (FileNotFoundError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Telegram message sent (message ID {message_id}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
