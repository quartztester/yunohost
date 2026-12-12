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
SLEEP_SERVICE = UNIT_DIR / "yunohost-sleep.service"
SLEEP_TIMER = UNIT_DIR / "yunohost-sleep.timer"

TIME_PATTERN = re.compile(r"^([0-1]?[0-9]|2[0-3]):[0-5][0-9]$")


def parse_time(value: object) -> str:
    value = str(value or "").strip()
    if not TIME_PATTERN.match(value):
        return ""
    hour, minute = value.split(":")
    return f"{int(hour):02d}:{minute}"


def next_occurrence(hhmm: str, now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    hour, minute = (int(part) for part in hhmm.split(":"))
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def suspend_until_hhmm(wake_up: str) -> None:
    """Wake the machine up at the next occurrence of the given time."""
    wake_up_time = next_occurrence(wake_up)
    result = subprocess.run(
        ["rtcwake", "-m", "mem", "-t", str(int(wake_up_time.timestamp()))],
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


def _service_unit(wake_up: str) -> str:
    command = (
        f"from yunohost.sleep_schedule import suspend_until_hhmm; "
        f"suspend_until_hhmm('{wake_up}')"
    )
    return (
        "[Unit]\n"
        f"Description=YunoHost scheduled sleep (wake up at {wake_up})\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f'ExecStart=/usr/bin/python3 -c "{command}"\n'
    )


def _timer_unit(sleep_time: str, wake_time: str) -> str:
    return (
        "[Unit]\n"
        f"Description=Suspend every day at {sleep_time} and wake up at {wake_time}\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar=*-*-* {sleep_time}:00\n"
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
    if SLEEP_TIMER.exists():
        subprocess.run(
            ["systemctl", "disable", "--now", SLEEP_TIMER.name], capture_output=True
        )
    for unit in (SLEEP_SERVICE, SLEEP_TIMER):
        if unit.exists():
            unit.unlink()
            removed = True
    if removed:
        _daemon_reload()


def apply_sleep_schedule() -> None:
    from .settings import settings_get

    settings = settings_get()

    enabled = _as_bool(settings.get("sleep_schedule_enabled", False))
    sleep_time = parse_time(settings.get("sleep_schedule_sleep_time", ""))
    wake_time = parse_time(settings.get("sleep_schedule_wake_time", ""))

    remove_sleep_schedule()

    if not enabled:
        return

    if not (sleep_time and wake_time):
        logger.warning(
            "The sleep time or the wake up time is missing, so nothing was scheduled."
        )
        return

    _write_unit(SLEEP_SERVICE, _service_unit(wake_time))
    _write_unit(SLEEP_TIMER, _timer_unit(sleep_time, wake_time))
    _daemon_reload()
    _enable_timer(SLEEP_TIMER)

    logger.success("Sleep schedule updated")
