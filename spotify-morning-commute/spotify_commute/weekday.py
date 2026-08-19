"""Weekday -> second-show mapping. Weekends raise Weekend so callers exit quietly."""
import datetime as dt

from . import config


class Weekend(Exception):
    pass


def second_show_for(day: dt.date) -> str:
    show = config.SECOND_SHOW_BY_WEEKDAY.get(day.weekday())
    if show is None:
        raise Weekend(f"{day.strftime('%A')}: no commute show today, nothing to queue.")
    return show
