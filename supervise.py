"""Run bot.py and end the Daily call when it exits, however it exits.

Run it with a Daily room:  DAILY_ROOM_URL=<room> uv run supervise.py -d
Every argument goes to bot.py.
"""

import http.client
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from loguru import logger

API_URL = "https://api.daily.co/v1"
ATTEMPTS = 3
RETRY_DELAY_S = 0.5
HTTP_TIMEOUT_S = 10.0
BODY_LOG_BYTES = 500


class DailyError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def call_daily(method: str, path: str, api_key: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"{API_URL}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method=method,
    )
    attempt = 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
                return json.load(response)
        except urllib.error.HTTPError as err:
            text = err.read(BODY_LOG_BYTES).decode("utf-8", "replace")
            failure = f"HTTP {err.code} {text}"
            status = err.code
            retry = err.code >= 500
        except (OSError, http.client.HTTPException) as err:
            failure = f"{type(err).__name__} {err}"
            status = None
            retry = True
        if not retry or attempt == ATTEMPTS:
            raise DailyError(
                f"{method} {path} failed on attempt {attempt}: {failure}", status
            )
        logger.warning(
            "{} {} attempt {} failed, retrying: {}", method, path, attempt, failure
        )
        time.sleep(RETRY_DELAY_S)


def end_call(room: str, api_key: str) -> None:
    presence = call_daily("GET", f"/rooms/{room}/presence", api_key)
    ids = [person["id"] for person in presence["data"]]
    if not ids:
        logger.info("Room {} is empty. Nothing to eject.", room)
        return
    try:
        result = call_daily("POST", f"/rooms/{room}/eject", api_key, {"ids": ids})
    except DailyError as err:
        if err.status != 404:
            raise
        logger.info(
            "Daily reports no call in room {}. The call has already ended.", room
        )
        return
    logger.info(
        "Asked Daily to eject {} from room {}. Daily ejected {}.",
        ids,
        room,
        result["ejectedIds"],
    )


def describe_exit(returncode: int) -> str:
    if returncode >= 0:
        return f"exited with code {returncode}"
    number = -returncode
    try:
        name = f" ({signal.Signals(number).name})"
    except ValueError:
        name = ""
    return f"was killed by signal {number}{name}"


def main() -> int:
    load_dotenv()
    values = {
        name: os.environ.get(name, "") for name in ("DAILY_ROOM_URL", "DAILY_API_KEY")
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        logger.error("Set {} before starting the bot.", " and ".join(missing))
        return 2
    api_key = values["DAILY_API_KEY"]
    room = urlparse(values["DAILY_ROOM_URL"]).path.strip("/")
    if not room:
        logger.error("DAILY_ROOM_URL has no Daily room name in its path.")
        return 2

    child: subprocess.Popen[bytes] | None = None

    def forward_sigterm(*_: object) -> None:
        if child is not None:
            child.send_signal(signal.SIGTERM)

    # A handler and not SIG_IGN, because the bot would inherit an ignored SIGINT.
    signal.signal(signal.SIGINT, lambda *_: None)
    signal.signal(signal.SIGTERM, forward_sigterm)
    bot = Path(__file__).resolve().parent / "bot.py"
    child = subprocess.Popen([sys.executable, str(bot), *sys.argv[1:]])
    returncode = child.wait()
    logger.info("Bot {}.", describe_exit(returncode))
    try:
        end_call(room, api_key)
    except DailyError as err:
        logger.error("The call may still be open. {}", err)
        return 1
    return returncode if returncode >= 0 else 128 - returncode


if __name__ == "__main__":
    sys.exit(main())
