from __future__ import annotations

import datetime as dt
from functools import lru_cache

import pytz

EASTERN = pytz.timezone("US/Eastern")


def _observed(date_value: dt.date) -> dt.date:
    if date_value.weekday() == 5:  # Saturday -> Friday
        return date_value - dt.timedelta(days=1)
    if date_value.weekday() == 6:  # Sunday -> Monday
        return date_value + dt.timedelta(days=1)
    return date_value


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    cur = dt.date(year, month, 1)
    while cur.weekday() != weekday:
        cur += dt.timedelta(days=1)
    return cur + dt.timedelta(days=7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    if month == 12:
        cur = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        cur = dt.date(year, month + 1, 1) - dt.timedelta(days=1)
    while cur.weekday() != weekday:
        cur -= dt.timedelta(days=1)
    return cur


def _easter_date(year: int) -> dt.date:
    # Anonymous Gregorian algorithm.
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return dt.date(year, month, day)


@lru_cache(maxsize=32)
def market_holidays(year: int) -> set[dt.date]:
    holidays: set[dt.date] = set()

    holidays.add(_observed(dt.date(year, 1, 1)))  # New Year
    holidays.add(_nth_weekday(year, 1, 0, 3))  # Martin Luther King Jr. Day
    holidays.add(_nth_weekday(year, 2, 0, 3))  # Washington's Birthday
    holidays.add(_easter_date(year) - dt.timedelta(days=2))  # Good Friday
    holidays.add(_last_weekday(year, 5, 0))  # Memorial Day
    if year >= 2022:
        holidays.add(_observed(dt.date(year, 6, 19)))  # Juneteenth
    holidays.add(_observed(dt.date(year, 7, 4)))  # Independence Day
    holidays.add(_nth_weekday(year, 9, 0, 1))  # Labor Day
    holidays.add(_nth_weekday(year, 11, 3, 4))  # Thanksgiving
    holidays.add(_observed(dt.date(year, 12, 25)))  # Christmas

    return holidays


def is_trading_day(date_value: dt.date) -> bool:
    return date_value.weekday() < 5 and date_value not in market_holidays(date_value.year)


def next_trading_day(date_value: dt.date) -> dt.date:
    cur = date_value + dt.timedelta(days=1)
    while not is_trading_day(cur):
        cur += dt.timedelta(days=1)
    return cur


def first_trading_day_of_month(year: int, month: int) -> dt.date:
    cur = dt.date(year, month, 1)
    while not is_trading_day(cur):
        cur += dt.timedelta(days=1)
    return cur


def is_first_trading_day(date_value: dt.date) -> bool:
    return is_trading_day(date_value) and date_value == first_trading_day_of_month(date_value.year, date_value.month)


def now_et() -> dt.datetime:
    return dt.datetime.now(EASTERN)


def is_market_order_window(now: dt.datetime | None = None) -> bool:
    now = now or now_et()
    if now.tzinfo is None:
        now = EASTERN.localize(now)
    local = now.astimezone(EASTERN)
    if not is_trading_day(local.date()):
        return False
    start = local.replace(hour=9, minute=40, second=0, microsecond=0)
    end = local.replace(hour=15, minute=45, second=0, microsecond=0)
    return start <= local <= end
