#!/usr/bin/env python3
#
# Copyright (c) 2026 YunoHost Contributors
#
# This file is part of YunoHost (see https://yunohost.org)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#

import re
import subprocess
from datetime import datetime, timedelta
from logging import getLogger
from pathlib import Path

logger = getLogger("yunohost.sleep_schedule")

UNIT_DIR = Path("/etc/systemd/system")
RECURRING_SERVICE = UNIT_DIR / "yunohost-sleep-recurring.service"
RECURRING_TIMER = UNIT_DIR / "yunohost-sleep-recurring.timer"
PUNCTUAL_SERVICE = UNIT_DIR / "yunohost-sleep-punctual.service"
PUNCTUAL_TIMER = UNIT_DIR / "yunohost-sleep-punctual.timer"

HHMM = r"([01][0-9]|2[0-3]):[0-5][0-9]"
RECURRING_PATTERN = re.compile(rf"^{HHMM}-{HHMM}$")
PUNCTUAL_FORMAT = "%Y-%m-%d %H:%M"


def parse_recurring_window(window: str) -> tuple[str, str]:
    window = (window or "").strip()
    if not RECURRING_PATTERN.match(window):
        return ("", "")
    start, end = window.split("-")
    return (start, end)


def parse_punctual_window(
    window_start: str, window_end: str
) -> tuple[datetime | None, datetime | None]:
    try:
        start = datetime.strptime((window_start or "").strip(), PUNCTUAL_FORMAT)
        end = datetime.strptime((window_end or "").strip(), PUNCTUAL_FORMAT)
    except ValueError:
        return (None, None)
    return (start, end)


def next_occurrence(hhmm: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    hour, minute = (int(part) for part in hhmm.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def suspend_until_hhmm(wake_up: str) -> None:
    """Wake the machine up at the next occurrence of the given time."""
    _wake_alarm_and_suspend(next_occurrence(wake_up))


def suspend_until_datetime(wake_up: str) -> None:
    """Wake the machine up at the given date and time."""
    _wake_alarm_and_suspend(datetime.strptime(wake_up, PUNCTUAL_FORMAT))


def _wake_alarm_and_suspend(wake_up: datetime) -> None:
    result = subprocess.run(
        ["rtcwake", "-m", "mem", "-t", str(int(wake_up.timestamp()))],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logger.error(
            f"Could not set the RTC wake alarm ({result.stderr.strip()}), so the server was not suspended."
        )


def _as_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _service_unit(description: str, wake_up: str, function: str) -> str:
    command = f"from yunohost.sleep_schedule import {function}; {function}('{wake_up}')"
    return (
        "[Unit]\n"
        f"Description={description}\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f'ExecStart=/usr/bin/python3 -c "{command}"\n'
    )


def _timer_unit(description: str, on_calendar: str) -> str:
    return (
        "[Unit]\n"
        f"Description={description}\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={on_calendar}\n"
        "AccuracySec=1min\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def _write_unit(unit: Path, content: str) -> None:
    unit.write_text(content)
    unit.chmod(0o644)


def _daemon_reload() -> None:
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True)


def _enable_timer(timer: Path) -> None:
    result = subprocess.run(
        ["systemctl", "enable", "--now", timer.name], capture_output=True, text=True
    )
    if result.returncode != 0:
        logger.error(f"Could not enable the sleep timer: {result.stderr.strip()}")


def remove_sleep_schedule() -> None:
    removed = False
    for timer in (RECURRING_TIMER, PUNCTUAL_TIMER):
        if timer.exists():
            subprocess.run(
                ["systemctl", "disable", "--now", timer.name], capture_output=True
            )
    for unit in (RECURRING_SERVICE, RECURRING_TIMER, PUNCTUAL_SERVICE, PUNCTUAL_TIMER):
        if unit.exists():
            unit.unlink()
            removed = True
    if removed:
        _daemon_reload()


def apply_sleep_schedule() -> None:
    from .settings import settings_get

    settings = settings_get()

    enabled = _as_bool(settings.get("sleep_schedule_enabled", False))
    recurring_start, recurring_end = parse_recurring_window(
        settings.get("sleep_schedule_recurring", "")
    )
    punctual_start, punctual_end = parse_punctual_window(
        settings.get("sleep_schedule_punctual_start", ""),
        settings.get("sleep_schedule_punctual_end", ""),
    )

    remove_sleep_schedule()

    if not enabled:
        return

    planned: dict[Path, str] = {}
    timers: list[Path] = []

    if recurring_start and recurring_end:
        planned[RECURRING_SERVICE] = _service_unit(
            f"YunoHost scheduled sleep (wake up at {recurring_end})",
            recurring_end,
            "suspend_until_hhmm",
        )
        planned[RECURRING_TIMER] = _timer_unit(
            f"Suspend every day at {recurring_start} and wake up at {recurring_end}",
            f"*-*-* {recurring_start}:00",
        )
        timers.append(RECURRING_TIMER)

    if punctual_start is not None and punctual_end is not None:
        if punctual_end <= punctual_start:
            logger.warning(
                "The end of the one-off window is before its start, so the window was ignored."
            )
        elif punctual_start <= datetime.now():
            logger.warning(
                "The start of the one-off window is already in the past, so the window was ignored."
            )
        else:
            planned[PUNCTUAL_SERVICE] = _service_unit(
                f"YunoHost scheduled sleep (wake up at {punctual_end.strftime(PUNCTUAL_FORMAT)})",
                punctual_end.strftime(PUNCTUAL_FORMAT),
                "suspend_until_datetime",
            )
            planned[PUNCTUAL_TIMER] = _timer_unit(
                f"Suspend once on {punctual_start.strftime(PUNCTUAL_FORMAT)} and wake up at {punctual_end.strftime(PUNCTUAL_FORMAT)}",
                punctual_start.strftime("%Y-%m-%d %H:%M:%S"),
            )
            timers.append(PUNCTUAL_TIMER)

    if not timers:
        logger.warning("No sleep window is defined, so nothing was scheduled.")
        return

    for unit, content in planned.items():
        _write_unit(unit, content)
    _daemon_reload()
    for timer in timers:
        _enable_timer(timer)

    logger.success("Sleep schedule updated")
