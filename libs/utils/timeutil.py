import time
from datetime import datetime


def time_diff_str(
    ts: float, *, calendar_days: bool = False, show_today: bool = True
) -> str:
    """Use local calendar days when requested, with optional elapsed time for today."""
    now = time.time()
    seconds = round(ts - now)
    if calendar_days:
        target_date = datetime.fromtimestamp(ts).date()
        days = (target_date - datetime.fromtimestamp(now).date()).days
        if days == 0 and show_today:
            return "today"
    else:
        days = abs(seconds) // 86400

    sign = "+" if seconds > 0 else "-"
    days = abs(days)
    if calendar_days and days >= 365:
        return f"{sign}{days // 365}y"
    if calendar_days and days >= 30:
        return f"{sign}{days // 30}mo"
    if days:
        return f"{sign}{days}d"
    seconds = abs(seconds)
    if seconds >= 3600:
        return f"{sign}{seconds // 3600}h"
    if seconds >= 60:
        return f"{sign}{seconds // 60}m"
    return f"{sign}{seconds}s"
