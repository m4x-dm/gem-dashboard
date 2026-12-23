"""Sesje NYSE: kalendarz oraz wykrywanie i uzupelnianie luk w dziennych danych Yahoo.

Powod (2026-12-23): Yahoo nie oddalo dziennego zamkniecia z 22.12 dla calego rynku USA,
a aplikacja po cichu pokazywala sesje z 21.12 jako ostatnia. Swiece godzinowe z tego dnia
byly dostepne, wiec brakujace zamkniecie bierzemy z nich. Czyste funkcje, bez sieci.
"""
from __future__ import annotations

import re

import pandas as pd
from pandas.tseries.holiday import (AbstractHolidayCalendar, GoodFriday, Holiday, USLaborDay,
                                    USMartinLutherKingJr, USMemorialDay, USPresidentsDay,
                                    USThanksgivingDay, nearest_workday, sunday_to_monday)
from pandas.tseries.offsets import CustomBusinessDay

NY = "America/New_York"
LOOKBACK_SESSIONS = 5       # ile ostatnich zakonczonych sesji sprawdzamy
MAX_STALE_DAYS = 10         # ticker bez notowan dluzej = zdelistowany, nie luka
_US_INDICES = {"^GSPC", "^IXIC", "^NDX", "^DJI", "^RUT", "^VIX"}


class _NYSECalendar(AbstractHolidayCalendar):
    rules = [
        Holiday("NewYear", month=1, day=1, observance=sunday_to_monday),
        USMartinLutherKingJr, USPresidentsDay, GoodFriday, USMemorialDay,
        Holiday("Juneteenth", month=6, day=19, start_date="2022-06-19", observance=nearest_workday),
        Holiday("Independence", month=7, day=4, observance=nearest_workday),
        USLaborDay, USThanksgivingDay,
        Holiday("Christmas", month=12, day=25, observance=nearest_workday),
    ]


_SESSION = CustomBusinessDay(calendar=_NYSECalendar())


def is_us_ticker(ticker: str) -> bool:
    """Akcje i ETF-y z USA oraz glowne indeksy (bez GPW, walut, krypto i kontraktow)."""
    return ticker in _US_INDICES or bool(re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", ticker))


def ny_now() -> pd.Timestamp:
    return pd.Timestamp.now(tz=NY).tz_localize(None)


def add_sessions(date: pd.Timestamp, n: int) -> pd.Timestamp:
    """Data n-tej sesji NYSE po `date`."""
    return pd.Timestamp(date).normalize() + n * _SESSION


def missing_sessions(series: pd.Series, now: pd.Timestamp | None = None) -> list[pd.Timestamp]:
    """Zakonczone sesje z ostatnich LOOKBACK_SESSIONS, ktorych brakuje w serii."""
    s = series.dropna()
    if s.empty or not isinstance(s.index, pd.DatetimeIndex):
        return []
    today = (now if now is not None else ny_now()).normalize()
    if (today - s.index[-1]).days > MAX_STALE_DAYS:
        return []
    have = set(s.index.normalize())
    expected = pd.date_range(end=today - pd.Timedelta(days=1), periods=LOOKBACK_SESSIONS, freq=_SESSION)
    return [d for d in expected if d > s.index[0] and d not in have]


def fill_from_hourly(daily: pd.Series, missing: list[pd.Timestamp], close_h: pd.Series,
                     events: pd.Series | None = None) -> pd.Series:
    """Wstawia zamkniecia brakujacych sesji z ostatniej swiecy godzinowej danego dnia.

    daily    — zamkniecia dzienne skorygowane o dywidendy i splity,
    close_h  — swiece godzinowe (indeks w czasie nowojorskim), nieskorygowane,
    events   — niezerowe wartosci = dywidenda/split (indeks jak close_h).
    Skale korekty bierze z sasiedniej sesji: poprzedniej, a gdy w brakujacym dniu bylo
    odciecie dywidendy — nastepnej. Dni bez swiec (gielda zamknieta) zostaja puste.
    """
    daily = daily.dropna()
    h = close_h.dropna()
    if h.empty or not missing:
        return daily
    last = h.groupby(h.index.normalize()).last()
    ex_days = set() if events is None else set(events[events.fillna(0) != 0].index.normalize())
    common = daily.index.intersection(last.index)
    new = {}
    for d in missing:
        if d not in last.index:
            continue
        side = common[common > d][:1] if d in ex_days else common[common < d][-1:]
        factor = float(daily.loc[side[0]] / last.loc[side[0]]) if len(side) else 1.0
        new[d] = float(last.loc[d]) * factor
    return pd.concat([daily, pd.Series(new, dtype=float)]).sort_index() if new else daily
