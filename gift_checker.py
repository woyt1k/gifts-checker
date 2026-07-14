#!/usr/bin/env python3
"""Checks when a numbered Telegram collectible gift page appears."""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

import requests


# Main settings. You can change these values and simply run the file.
GIFT_TYPE = "DiamondRing"
TARGET_NUMBER = 32289
CHECK_INTERVAL_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 10.0

# Optional Telegram bot notification. Keep secrets outside the source code:
# export TELEGRAM_BOT_TOKEN="123456:ABC..."
# export TELEGRAM_CHAT_ID="123456789"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

BASE_URL = "https://t.me/nft"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
MAX_RESPONSE_SIZE = 1_000_000
GIFT_TYPE_PATTERN = re.compile(r"^[A-Za-z0-9]+$")


class GiftState(Enum):
    EXISTS = "exists"
    MISSING = "missing"
    ERROR = "error"


@dataclass(frozen=True)
class CheckResult:
    state: GiftState
    status: int | None
    detail: str
    retry_after: float | None = None


def gift_url(gift_type: str, number: int) -> str:
    return f"{BASE_URL}/{gift_type}-{number}"


def validate_settings(gift_type: str, number: int, interval: float) -> None:
    if not GIFT_TYPE_PATTERN.fullmatch(gift_type):
        raise ValueError("Название подарка должно содержать только латинские буквы и цифры")
    if number < 1:
        raise ValueError("Номер подарка должен быть больше нуля")
    if interval <= 0:
        raise ValueError("Интервал проверки должен быть больше нуля")


def check_gift(
    gift_type: str,
    number: int,
    timeout: float,
    session: requests.Session | None = None,
) -> CheckResult:
    """Return EXISTS only when Telegram serves the expected collectible page."""

    url = gift_url(gift_type, number)
    owns_session = session is None
    http = session or requests.Session()
    try:
        response = http.get(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "ru,en;q=0.8",
                "Cache-Control": "no-cache",
            },
            allow_redirects=False,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        if owns_session:
            http.close()
        return CheckResult(GiftState.ERROR, None, f"Ошибка сети: {exc}")

    try:
        status = response.status_code
        headers = response.headers
        body = response.content
    finally:
        response.close()
        if owns_session:
            http.close()

    if len(body) > MAX_RESPONSE_SIZE:
        return CheckResult(GiftState.ERROR, status, "Слишком большой ответ от Telegram")

    expected_slug = f"tg://nft?slug={gift_type}-{number}".encode("ascii")
    is_collectible_page = b"tgme_gift_preview" in body and expected_slug in body
    if status == 200 and is_collectible_page:
        return CheckResult(GiftState.EXISTS, status, "Страница коллекционного подарка найдена")

    location = headers.get("Location", "")
    if status in {301, 302, 303, 307, 308} and "telegram.org" in location:
        return CheckResult(GiftState.MISSING, status, "Telegram перенаправляет на главную")

    if status == 429:
        raw_retry_after = headers.get("Retry-After", "")
        try:
            retry_after = max(float(raw_retry_after), 1.0)
        except ValueError:
            retry_after = 5.0
        return CheckResult(
            GiftState.ERROR,
            status,
            f"Telegram ограничил частоту запросов; пауза {retry_after:g} сек.",
            retry_after,
        )

    if status == 200:
        return CheckResult(
            GiftState.ERROR,
            status,
            "Получен HTML без признаков нужного подарка",
        )

    return CheckResult(GiftState.ERROR, status, f"Неожиданный HTTP-статус {status}")


def send_bot_notification(message: str, timeout: float) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return

    endpoint = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        response = requests.post(
            endpoint,
            data={"chat_id": TELEGRAM_CHAT_ID, "text": message},
            timeout=timeout,
        )
        if response.status_code != 200:
            print(f"Не удалось отправить сообщение бота: HTTP {response.status_code}")
        response.close()
    except requests.RequestException as exc:
        # Do not print the request URL because it contains the bot token.
        print(f"Не удалось отправить сообщение бота: {type(exc).__name__}")


def show_desktop_notification(message: str) -> None:
    system = platform.system()
    try:
        if system == "Darwin" and shutil.which("osascript"):
            script = f'display notification "{message}" with title "Telegram Gift Checker"'
            subprocess.run(
                ["osascript", "-e", script],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif system == "Linux" and shutil.which("notify-send"):
            subprocess.run(
                ["notify-send", "Telegram Gift Checker", message],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except OSError:
        pass


def alert(gift_type: str, number: int, timeout: float) -> None:
    url = gift_url(gift_type, number)
    message = f"Подарок {gift_type} #{number} улучшен! {url}"
    print("\n" + "=" * 72)
    print(message)
    print("=" * 72)
    for _ in range(5):
        print("\a", end="", flush=True)
        time.sleep(0.2)
    show_desktop_notification(message)
    send_bot_notification(message, timeout)


def monitor(
    gift_type: str,
    number: int,
    interval: float,
    timeout: float,
    once: bool = False,
) -> int:
    validate_settings(gift_type, number, interval)
    url = gift_url(gift_type, number)
    print(f"Проверяю: {url}")
    print(f"Интервал: {interval:g} сек. Для остановки нажмите Ctrl+C.")

    checks = 0
    with requests.Session() as session:
        while True:
            started_at = time.monotonic()
            checks += 1
            result = check_gift(gift_type, number, timeout, session)
            timestamp = datetime.now().strftime("%H:%M:%S")

            if result.state is GiftState.EXISTS:
                alert(gift_type, number, timeout)
                return 0

            if result.state is GiftState.MISSING:
                print(
                    f"\r[{timestamp}] Пока не улучшен. Проверок: {checks}",
                    end="",
                    flush=True,
                )
            else:
                print(f"\n[{timestamp}] {result.detail}", flush=True)

            if once:
                print()
                return 1 if result.state is GiftState.MISSING else 2

            elapsed = time.monotonic() - started_at
            delay = max(0.0, interval - elapsed)
            if result.retry_after is not None:
                delay = max(delay, result.retry_after)
            time.sleep(delay)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Проверяет появление улучшенного подарка Telegram по его номеру."
    )
    parser.add_argument("--gift", default=GIFT_TYPE, help="Тип подарка, например DiamondRing")
    parser.add_argument("--number", type=int, default=TARGET_NUMBER, help="Отслеживаемый номер")
    parser.add_argument(
        "--interval",
        type=float,
        default=CHECK_INTERVAL_SECONDS,
        help="Интервал между запросами в секундах",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=REQUEST_TIMEOUT_SECONDS,
        help="Тайм-аут одного запроса в секундах",
    )
    parser.add_argument("--once", action="store_true", help="Выполнить только одну проверку")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        return monitor(args.gift, args.number, args.interval, args.timeout, args.once)
    except ValueError as exc:
        print(f"Ошибка настроек: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nПроверка остановлена.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
