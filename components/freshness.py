"""Informacja, z ktorej sesji USA pochodza dane, i ostrzezenie o lukach."""
import pandas as pd
import streamlit as st

from components.i18n import tr
from data.momentum import stale_tickers
from data.us_sessions import missing_sessions, ny_now


def us_data_label(prices: pd.DataFrame, ticker: str = "QQQ", now: pd.Timestamp | None = None) -> str:
    """'Dane USA: sesja 2026-12-23 (w trakcie)'; '' gdy brak danych."""
    if ticker not in prices.columns or prices[ticker].dropna().empty:
        return ""
    now = now if now is not None else ny_now()
    last = prices[ticker].dropna().index[-1]
    if last.normalize() == now.normalize() and now.hour < 16:
        return tr("Dane USA: sesja {date} (w trakcie)", date=f"{last:%Y-%m-%d}")
    return tr("Dane USA: sesja {date}", date=f"{last:%Y-%m-%d}")


def us_gap_warning(prices: pd.DataFrame, ticker: str = "QQQ") -> None:
    """Ostrzezenie, gdy brakujacej sesji nie udalo sie uzupelnic."""
    missing = missing_sessions(prices[ticker]) if ticker in prices.columns else []
    if missing:
        st.warning(tr("Yahoo nie podało notowań USA z sesji: {dates}. Zwroty i sygnał mogą być przesunięte.",
                      dates=", ".join(f"{d:%Y-%m-%d}" for d in missing)))


def stale_note(prices: pd.DataFrame) -> None:
    """Wypisuje tickery pominiete w rankingu, bo ich kurs stoi w miejscu."""
    stale = stale_tickers(prices)
    if stale:
        st.caption(tr("Poza rankingiem, brak bieżących notowań: {tickers}",
                      tickers=", ".join(f"{t} ({d:%Y-%m-%d})" for t, d in sorted(stale.items()))))
