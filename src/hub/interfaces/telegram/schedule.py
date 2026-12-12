"""Kept for old imports: schedules now live in :mod:`hub.schedules` (shared by Telegram, VS Code and the CLI)."""
from ...schedules import (  # noqa: F401
    HELP,
    MAX_SCHEDULES,
    Schedule,
    ScheduleStore,
    catchup_minutes,
    format_schedules,
    parse_schedule_args,
    parse_time,
)
