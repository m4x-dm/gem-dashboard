"""Regresje z audytu 2026-12-23: luka w sesjach USA, wspolny kalendarz, okna 1M/3M/6M, sygnal vs pozycja."""
import numpy as np
import pandas as pd
import pytest

from data import downloader as dl
from data import us_sessions as us
from data.momentum import (backtest_gem, build_ranking, gem_classic_signal, latest_returns,
                           stale_tickers, strategy_window)

NOW = pd.Timestamp("2026-12-23 09:00")
GEM = ["QQQ", "VEA", "EEM", "ACWI", "AGG"]


def _px(cols=GEM, n=400, end="2026-12-21", seed=1):
    idx = pd.bdate_range(end=end, periods=n)
    rng = np.random.default_rng(seed)
    return pd.DataFrame({c: 100 * np.cumprod(1 + rng.normal(0.0004, 0.01, n)) for c in cols}, index=idx)


# --- okna zwrotow ---------------------------------------------------------------
@pytest.mark.parametrize("label,sessions", [("1M", 21), ("3M", 63), ("6M", 126)])
def test_windows_count_full_sessions(label, sessions):
    px = _px()
    s = px["QQQ"]
    assert latest_returns(px).loc["QQQ", label] == pytest.approx(s.iloc[-1] / s.iloc[-1 - sessions] - 1)


# --- wlasny ticker nie rusza ETF-ow GEM -------------------------------------------
@pytest.mark.parametrize("extra", ["crypto", "gpw"])
@pytest.mark.parametrize("tail", [0, 2])
def test_custom_ticker_does_not_change_gem(extra, tail):
    px = _px()
    end = px.index[-1] + pd.Timedelta(days=tail)
    idx = (pd.date_range(end=end, periods=560) if extra == "crypto"
           else pd.bdate_range(end=end, periods=400).delete([50, 180, 200, 330]))
    other = pd.Series(np.linspace(50, 90, len(idx)), index=idx)
    mixed = pd.concat([px, other.rename("X")], axis=1).sort_index()
    base, new = latest_returns(px, skip_month=False), latest_returns(mixed, skip_month=False)
    pd.testing.assert_frame_equal(base, new.loc[GEM])
    pd.testing.assert_series_equal(build_ranking(px, 4.0, skip_month=False)["Wynik"].sort_index(),
                                   build_ranking(mixed, 4.0, skip_month=False)["Wynik"].drop("X").sort_index())
    assert gem_classic_signal(px, 4.0)["signal"] == gem_classic_signal(mixed, 4.0)["signal"]


def test_recent_ipo_has_no_12m_and_frozen_ticker_has_no_returns():
    px = _px(["OLD", "IPO", "FROZEN"])
    px.loc[px.index[:150], "IPO"] = np.nan
    px.loc[px.index[-40:], "FROZEN"] = np.nan
    r = latest_returns(px)
    assert np.isnan(r.loc["IPO", "12M"]) and np.isfinite(r.loc["IPO", "6M"])
    assert r.loc["FROZEN"].isna().all()
    assert list(stale_tickers(px)) == ["FROZEN"]
    assert "FROZEN" not in build_ranking(px, 4.0).index
    px["FROZEN"] = px["OLD"].where(px.index < px.index[-5])      # kilka dni przerwy (swieta) to nie delisting
    assert not stale_tickers(px) and r.loc["OLD"].notna().all()


# --- luka w sesjach USA -------------------------------------------------------------
def test_missing_session_detected_holidays_ignored():
    s = _px()["QQQ"]
    assert us.missing_sessions(s, NOW) == [pd.Timestamp("2026-12-22")]
    after = pd.concat([s, pd.Series(1.0, index=pd.to_datetime(["2026-12-22", "2026-12-23", "2026-12-24"]))])
    assert us.missing_sessions(after, pd.Timestamp("2026-12-28 08:00")) == []       # 25.12 + weekend
    assert us.missing_sessions(s, pd.Timestamp("2027-02-01")) == []                 # zdelistowany


def test_add_sessions_skips_holidays():
    assert us.add_sessions(pd.Timestamp("2026-12-24"), 1) == pd.Timestamp("2026-12-28")
    assert us.add_sessions(pd.Timestamp("2026-12-31"), 1) == pd.Timestamp("2027-01-04")


def test_us_ticker_filter():
    assert all(map(us.is_us_ticker, ["SPY", "BRK-B", "^GSPC"]))
    assert not any(map(us.is_us_ticker, ["PKO.WA", "BTC-USD", "GC=F", "PLN=X", "DX-Y.NYB"]))


def _hourly(days: dict) -> pd.Series:
    return pd.Series({pd.Timestamp(f"{d} {h}"): v for d, v in days.items() for h in ("09:30", "15:30")})


def test_fill_uses_adjustment_of_previous_session_and_next_on_ex_day():
    d21, d22, d23 = pd.to_datetime(["2026-12-21", "2026-12-22", "2026-12-23"])
    daily = pd.Series([99.0, 101.0], index=[d21, d23])       # 21.12 skorygowane o 1%
    h = _hourly({"2026-12-21": 100.0, "2026-12-22": 100.0, "2026-12-23": 101.0})
    assert us.fill_from_hourly(daily, [d22], h).loc[d22] == pytest.approx(99.0)
    ev = pd.Series([1.0], index=[pd.Timestamp("2026-12-22 09:30")])
    assert us.fill_from_hourly(daily, [d22], h, ev).loc[d22] == pytest.approx(100.0)
    assert d22 not in us.fill_from_hourly(daily, [d22], h.drop(h.index[2:4])).index   # gielda zamknieta


def test_downloader_fills_gap_only_for_us(monkeypatch):
    monkeypatch.setattr(us, "ny_now", lambda: NOW)
    px = _px(["SPY", "PKO.WA"])
    days = {"2026-12-21": px["SPY"].iloc[-1], "2026-12-22": px["SPY"].iloc[-1] * 1.01}
    calls = []
    def fake(tickers):
        calls.append(tickers)
        return pd.concat({"Close": _hourly(days).to_frame("SPY")}, axis=1)
    monkeypatch.setattr(dl, "_download_hourly", fake)
    out = dl._fill_us_gaps(px)
    assert calls == [["SPY"]]
    assert out["SPY"].iloc[-1] == pytest.approx(px["SPY"].iloc[-1] * 1.01)
    assert np.isnan(out["PKO.WA"].iloc[-1])
    monkeypatch.setattr(dl, "_download_hourly", lambda t: 1 / 0)
    pd.testing.assert_frame_equal(dl._fill_us_gaps(px), px)


# --- sygnal na dzis vs pozycja modelu --------------------------------------------------
def test_backtest_reports_next_check():
    for n in (400, 401, 420):
        px = _px(n=n)
        r = backtest_gem(px, 4.0)
        pos = len(px) - 1 - px.index.get_loc(r["last_check"])
        assert 0 <= pos < 21 and pos + r["next_check_in"] == 21
        assert (px.index.get_loc(r["last_check"]) - 252) % 21 == 0


def test_position_note_names_the_model_position():
    from components.cards import model_position_note
    start = pd.Timestamp.now().normalize() - pd.Timedelta(days=47)
    assert model_position_note({"signals": [(start, "VEA")]}) == "Pozycja modelu: VEA od 47 dni"
    assert model_position_note(None) == ""


# --- krypto: dni kalendarzowe, symbole Yahoo -----------------------------------------------
def _crypto(n=500, end="2026-12-23"):
    idx = pd.date_range(end=end, periods=n)
    return pd.Series(100 * np.cumprod(1 + np.random.default_rng(3).normal(0, 0.03, n)), index=idx, name="BTC-USD")


def test_crypto_windows_are_calendar_days():
    s = _crypto()
    r, plain = latest_returns(s.to_frame()).iloc[0], latest_returns(s.to_frame(), skip_month=False).iloc[0]
    at = lambda days: s.loc[s.index[-1] - pd.Timedelta(days=days)]
    for label, days in (("1M", 30), ("3M", 91), ("6M", 182)):
        assert r[label] == pytest.approx(at(0) / at(days) - 1)
    assert r["12M"] == pytest.approx(at(30) / at(395) - 1)
    assert plain["12M"] == pytest.approx(at(0) / at(365) - 1)


def test_strategy_window_and_trimmed_mix():
    s, etf = _crypto(700), _px(["SPY"], n=480, end="2026-12-23")
    assert strategy_window(etf).index.equals(etf.index[-273:-21])
    mix = pd.concat([etf, s], axis=1).sort_index()
    w = strategy_window(mix)
    assert (mix.index[-1] - w.index[-1]).days == 30 and len(w) == 365
    r = latest_returns(w)
    own = w["SPY"].dropna()
    assert r.loc["SPY", "12M"] == pytest.approx(own.iloc[-1] / own.iloc[0] - 1)
    assert strategy_window(s.to_frame().tail(300)) is None


def test_yahoo_symbols_consistent_and_translated(monkeypatch):
    from data.crypto_universe import ALL_CRYPTO_TICKERS, CRYPTO_BY_MCAP, YAHOO_SYMBOLS
    assert set(YAHOO_SYMBOLS) <= set(ALL_CRYPTO_TICKERS) and set(CRYPTO_BY_MCAP) <= set(ALL_CRYPTO_TICKERS)
    assert len(set(YAHOO_SYMBOLS.values())) == len(YAHOO_SYMBOLS)
    assert not set(YAHOO_SYMBOLS.values()) & set(ALL_CRYPTO_TICKERS)
    s, asked = _crypto(), []
    def fake(tickers, **kw):
        asked.append(tickers)
        cols = tickers.split()
        if kw.get("group_by") == "ticker":
            return pd.concat({t: pd.DataFrame({"Close": s}) for t in cols}, axis=1)
        return pd.concat({"Close": pd.DataFrame({t: s for t in cols})}, axis=1)
    monkeypatch.setattr(dl.yf, "download", fake)
    dl.download_prices.clear()
    out = dl.download_prices(["BTC-USD", "SUI-USD"], period="2y")
    assert asked[0] == "BTC-USD SUI20947-USD" and list(out.columns) == ["BTC-USD", "SUI-USD"]
    assert dl._yfinance_single("ARB-USD", "2y") is not None and asked[-1].startswith("ARB11841-USD")
    dl.download_prices.clear()


def test_glitch_cleaner_does_not_revive_delisted_coin():
    s = _crypto()
    dead = s.where(s.index < s.index[-40])
    out = dl.clean_price_glitches(pd.DataFrame({"A": s, "DEAD": dead}))
    assert out["DEAD"].iloc[-39:].isna().all() and list(stale_tickers(out)) == ["DEAD"]
