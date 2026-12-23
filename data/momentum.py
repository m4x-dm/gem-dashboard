"""Obliczenia momentum, sygnaly GEM, backtest."""

import pandas as pd
import numpy as np


def calc_realized_vol(prices: pd.Series, window: int = 20,
                      trading_days: int = 252) -> pd.Series:
    """Zrealizowana zmiennosc roczna z rolling okna dziennych zwrotow.

    Zwraca sigma * sqrt(252). Do uzycia jako input do vol targetingu —
    pozycja = target_vol / realized_vol.
    """
    daily = prices.pct_change()
    return daily.rolling(window).std(ddof=0) * np.sqrt(trading_days)


def vol_target_position(realized_vol: float, target_vol: float,
                         max_leverage: float = 1.0,
                         min_leverage: float = 0.0) -> float:
    """Oblicz wage pozycji dla celu zmiennosci.

    pos = clamp(target_vol / realized_vol, min_leverage, max_leverage).
    NaN / zero → zwraca max_leverage (neutralny fallback).
    """
    if pd.isna(realized_vol) or realized_vol <= 0:
        return max_leverage
    raw = target_vol / realized_vol
    return max(min_leverage, min(max_leverage, raw))


def calc_returns(prices: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Oblicza stopy zwrotu dla roznych okresow. Zwraca dict z kluczami '1M','3M','6M','12M'.

    12M uzywa momentum 12-1 (skip-month): zwrot od 13 mies. wstecz do 1 mies. wstecz,
    pomijajac ostatni miesiac (unikanie efektu short-term reversal).
    """
    periods = {"1M": 21, "3M": 63, "6M": 126}
    result = {}
    for label, days in periods.items():
        if len(prices) > days:
            result[label] = prices.pct_change(periods=days)
        else:
            result[label] = pd.DataFrame(np.nan, index=prices.index, columns=prices.columns)

    # 12M momentum: skip-month (12-1)
    # price(t-21) / price(t-273) - 1 = zwrot od 13 mies. wstecz do 1 mies. wstecz
    skip = 21       # 1 miesiac (pomijamy)
    total = 273     # 13 miesiecy wstecz (12M + 1M skip)
    if len(prices) > total:
        result["12M"] = prices.shift(skip) / prices.shift(total) - 1
    else:
        result["12M"] = pd.DataFrame(np.nan, index=prices.index, columns=prices.columns)
    return result


STALE_DAYS = 10   # bez notowan dluzej niz tyle dni przed koncem tabeli = zdelistowany / zawieszony


def stale_tickers(prices: pd.DataFrame) -> dict[str, pd.Timestamp]:
    """Tickery z zamrozonym kursem: {ticker: data ostatniego notowania}. Bez zadnych danych = pomijane."""
    if prices.empty or not isinstance(prices.index, pd.DatetimeIndex):
        return {}
    out = {}
    for col in prices.columns:
        last = prices[col].last_valid_index()
        if last is not None and (prices.index[-1] - last).days > STALE_DAYS:
            out[col] = last
    return out


def _weekends(index: pd.Index) -> np.ndarray:
    return (np.asarray(index.dayofweek) >= 5 if isinstance(index, pd.DatetimeIndex)
            else np.zeros(len(index), dtype=bool))


def strategy_window(prices: pd.DataFrame) -> pd.DataFrame | None:
    """Okno 12-1 (od 13 do 1 miesiaca wstecz); None gdy za krotka historia.

    Tabela z weekendami (krypto, takze zmieszane z ETF) liczy dni kalendarzowe, inne — sesje.
    """
    total, skip = (395, 30) if _weekends(prices.index)[-60:].sum() >= 10 else (273, 21)
    return prices.iloc[-total:-skip] if len(prices) > total else None


def latest_returns(prices: pd.DataFrame, skip_month: bool = True) -> pd.DataFrame:
    """Zwraca ostatnie stopy zwrotu dla kazdego tickera. Kolumny: 1M, 3M, 6M, 12M.

    skip_month=True (akcje/krypto): 12M = 12-1, akcje price(t-21)/price(t-273)-1.
    skip_month=False (ETF, GEM): 12M = price(t)/price(t-252)-1, spojnie z backtest_gem.

    Kazda kolumna liczy notowania WLASNEGO kalendarza: dolozenie krypto albo GPW do koszyka
    nie zmienia okien ETF-ow. Szereg notowany 7 dni w tygodniu (krypto) ma okna w dniach
    kalendarzowych: 30/91/182/365, a 12-1 = t-30 / t-395.
    Ticker z zamrozonym kursem (stale_tickers) nie dostaje zadnych zwrotow.
    """
    n = len(prices)
    weekend = _weekends(prices.index)
    stale = stale_tickers(prices)
    # tabela obejmuje pelne 13 miesiecy?
    covers_13m = ((prices.index[-1] - prices.index[0]).days > 395
                  if n and isinstance(prices.index, pd.DatetimeIndex) else n > 273)

    rows = {}
    for col, a in zip(prices.columns, prices.to_numpy(dtype=float, na_value=np.nan).T):
        row = dict.fromkeys(("1M", "3M", "6M", "12M"), np.nan)
        rows[col] = row
        valid = np.flatnonzero(~np.isnan(a))
        if len(valid) == 0 or col in stale:
            continue
        # (min_rows, okno) — min obnizone ~8% bo yfinance zwraca mniej niz kalendarz
        if weekend[valid[-60:]].sum() >= 10:
            periods = {"1M": (28, 30), "3M": (84, 91), "6M": (167, 182)}
            month, year, min_year = 30, 365, 335
        else:
            periods = {"1M": (19, 21), "3M": (58, 63), "6M": (115, 126)}
            month, year, min_year = 21, 252, 230
        skip = month if skip_month else 0
        total = year + skip
        # fallback "od poczatku" tylko gdy seria zaczyna sie razem z tabela (nie dla debiutow)
        from_start = valid[0] <= 5
        s = a[valid]
        m = len(s)
        with np.errstate(divide="ignore", invalid="ignore"):
            for label, (min_rows, window) in periods.items():
                if m > window:
                    row[label] = s[-1] / s[-1 - window] - 1
                elif m >= min_rows and from_start:
                    row[label] = s[-1] / s[0] - 1
            if m > total:
                row["12M"] = s[-1 - skip] / s[-1 - total] - 1
            elif m >= min_year and from_start:
                # tabela dluga, a brakuje pojedynczych sesji → dalej 12-1, od pierwszej ceny
                row["12M"] = (s[-1 - skip] if covers_13m else s[-1]) / s[0] - 1

    out = pd.DataFrame.from_dict(rows, orient="index", columns=["1M", "3M", "6M", "12M"], dtype=float)
    return out.reindex(prices.columns).replace([np.inf, -np.inf], np.nan)


def composite_score(ret_row: pd.Series) -> float:
    """Wynik kompozytowy: 12M*50% + 6M*25% + 3M*15% + 1M*10%.

    Legacy — suma wazonych surowych zwrotow. Wrazliwy na skew miedzy aktywami
    (np. krypto 1M -30% dominuje). Preferuj rank_based_score() dla rotacji.
    """
    weights = {"12M": 0.50, "6M": 0.25, "3M": 0.15, "1M": 0.10}
    score = 0.0
    for period, w in weights.items():
        val = ret_row.get(period, np.nan)
        if pd.notna(val):
            score += val * w
        else:
            return np.nan
    return score


def rank_based_score(rets: pd.DataFrame,
                     weights: dict | None = None,
                     anti_1m: bool = True) -> pd.Series:
    """Ranking percentylowy per okres + wazona suma rankow.

    Dla kazdej kolumny (1M/3M/6M/12M) oblicza rank percentylowy (0-1, wyzej=lepiej)
    wzgledem innych tickerow. 1M jest flipowany jesli anti_1m=True (short-term reversal
    effect — Jegadeesh 1990): w 1M nizszy zwrot → wyzszy score.

    Args:
        rets: DataFrame z kolumnami 1M/3M/6M/12M (index = ticker)
        weights: wagi dla okresow (default: 12M=0.40, 6M=0.30, 3M=0.20, 1M=0.10)
        anti_1m: czy odwracac rank 1M (default True)

    Returns:
        Series z jedna wartoscia score per ticker (0-1). NaN jesli brak wszystkich.
    """
    if weights is None:
        weights = {"12M": 0.40, "6M": 0.30, "3M": 0.20, "1M": 0.10}

    available = [p for p in weights if p in rets.columns]
    if not available:
        return pd.Series(np.nan, index=rets.index)

    # Rank percentylowy per kolumna (0-1, z NaN zachowanym)
    ranks = rets[available].rank(axis=0, pct=True, na_option="keep")
    if anti_1m and "1M" in ranks.columns:
        ranks["1M"] = 1.0 - ranks["1M"]

    # Renormalizacja wag po dostepnych okresach
    total_w = sum(weights[p] for p in available)
    norm_w = {p: weights[p] / total_w for p in available}

    score = pd.Series(0.0, index=rets.index)
    mask_any = pd.Series(False, index=rets.index)
    for period in available:
        col = ranks[period]
        mask_any = mask_any | col.notna()
        score = score + col.fillna(0.5) * norm_w[period]  # NaN → neutralny 0.5
    score[~mask_any] = np.nan
    return score


def build_ranking(prices: pd.DataFrame, risk_free_annual: float,
                  skip_month: bool = True) -> pd.DataFrame:
    """Buduje ranking ETF-ow z wynikiem kompozytowym i sygnalem momentum absolutnego.

    Args:
        prices: DataFrame z cenami (kolumny = tickery)
        risk_free_annual: roczna stopa wolna od ryzyka w % (np. 4.5)
        skip_month: True dla akcji/krypto (12-1), False dla ETF (czyste 12M)

    Returns:
        DataFrame z kolumnami: 1M, 3M, 6M, 12M, Wynik, Momentum_abs
    """
    rets = latest_returns(prices, skip_month=skip_month)
    rets = rets.drop(index=list(stale_tickers(prices)))   # zamrozony kurs = poza rankingiem
    rf_decimal = risk_free_annual / 100.0

    rets["Wynik"] = rets.apply(composite_score, axis=1)
    rets["Momentum_abs"] = rets["12M"].apply(
        lambda x: "TAK" if pd.notna(x) and x > rf_decimal else "NIE"
    )
    rets = rets.sort_values("Wynik", ascending=False)
    return rets


GEM_EQUITY = ("QQQ", "VEA", "EEM", "ACWI")
GEM_SWITCH_BUFFER = 0.015   # 1,5 p.p. zwrotu 12M — prog zmiany lidera (od 2026-12-01)


def gem_pick(candidates: dict, rf_decimal: float, held: str | None = None,
             buffer: float = GEM_SWITCH_BUFFER) -> tuple[str, str]:
    """Decyzja GEM z buforem zmiany. Zwraca (sygnal, lider).

    1. Lider = ETF akcyjny z najwyzszym 12M.
    2. Bufor: jesli trzymamy inny ETF akcyjny, ktory wciaz bije stope wolna,
       a lider wyprzedza go o mniej niz `buffer` → zostajemy przy trzymanym.
    3. Momentum absolutny na liderze: 12M < stopa wolna → AGG.
    Bufor dotyczy tylko rotacji miedzy ETF-ami akcyjnymi; wejscie/wyjscie z AGG bez zmian.
    """
    leader = max(candidates, key=candidates.get)
    if candidates[leader] < rf_decimal:
        return "AGG", leader
    if (held in candidates and held != leader and candidates[held] >= rf_decimal
            and candidates[leader] - candidates[held] < buffer):
        return held, leader
    return leader, leader


def gem_current_holding(prices: pd.DataFrame, risk_free_annual: float) -> str | None:
    """Pozycja trzymana wg backtestu GEM (ostatni sygnal z logu) — punkt odniesienia dla bufora."""
    res = backtest_gem(prices, risk_free_annual)
    return res["signals"][-1][1] if res and res["signals"] else None


def gem_classic_signal(prices: pd.DataFrame, risk_free_annual: float,
                       held: str | None = None,
                       buffer: float = GEM_SWITCH_BUFFER) -> dict:
    """Klasyczny sygnał GEM (QQQ vs VEA vs EEM vs ACWI vs AGG).

    Returns dict z kluczami:
        signal: 'QQQ' | 'VEA' | 'EEM' | 'ACWI' | 'AGG'
        signal_label: opis po polsku
        qqq_12m, vea_12m, eem_12m, acwi_12m, agg_12m: stopy zwrotu 12M
        risk_free: stopa wolna

    Momentum 12M bez skip-month (price(t)/price(t-252)-1) — ta sama definicja
    co w backtest_gem (lookback=252, skip=0).

    held: aktualnie trzymane aktywo (np. z gem_current_holding). Gdy podane, dziala
    bufor zmiany: nowy lider musi wyprzedzac trzymany ETF o >= buffer (1,5 p.p.).
    None = bez bufora (czysty ranking).

    Regula (od 2026-11-22): najpierw momentum relatywny — wybierz ETF akcyjny
    z najwyzszym 12M; potem momentum absolutny NA ZWYCIEZCY — jesli jego 12M
    < stopa wolna → AGG. Wczesniej filtr absolutny sprawdzal tylko QQQ, przez
    co np. w XI 2026 sygnal byl AGG mimo VEA +9,4% > T-bill 4,1%.
    """
    rets = latest_returns(prices, skip_month=False)
    rf_decimal = risk_free_annual / 100.0

    qqq_ret = rets.loc["QQQ", "12M"] if "QQQ" in rets.index else np.nan
    vea_ret = rets.loc["VEA", "12M"] if "VEA" in rets.index else np.nan
    eem_ret = rets.loc["EEM", "12M"] if "EEM" in rets.index else np.nan
    acwi_ret = rets.loc["ACWI", "12M"] if "ACWI" in rets.index else np.nan
    agg_ret = rets.loc["AGG", "12M"] if "AGG" in rets.index else np.nan

    # Momentum relatywny: najlepszy z QQQ / VEA / EEM / ACWI
    candidates = {t: r for t, r in
                  (("QQQ", qqq_ret), ("VEA", vea_ret), ("EEM", eem_ret), ("ACWI", acwi_ret))
                  if pd.notna(r)}
    best, leader = (gem_pick(candidates, rf_decimal, held, buffer)
                    if candidates else (None, None))

    if pd.isna(qqq_ret) or best is None:
        signal = "BRAK_DANYCH"
        label = "Brak danych do obliczenia sygnalu"
    elif best == "AGG":
        # Momentum absolutny: nawet najlepszy rynek akcji przegrywa z T-billami
        signal = "AGG"
        label = "OBLIGACJE (AGG) — momentum absolutny ujemny"
    else:
        if best == "QQQ":
            signal = "QQQ"
            label = "AKCJE USA (QQQ) — momentum relatywny na korzysc USA"
        elif best == "VEA":
            signal = "VEA"
            label = "AKCJE MIEDZYNARODOWE (VEA) — momentum relatywny na korzysc rynkow rozwi."
        elif best == "EEM":
            signal = "EEM"
            label = "RYNKI WSCHODZACE (EEM) — momentum relatywny na korzysc EM"
        else:
            signal = "ACWI"
            label = "AKCJE GLOBALNE (ACWI) — momentum relatywny na korzysc rynku globalnego"

    return {
        "signal": signal,
        "signal_label": label,
        "qqq_12m": qqq_ret,
        "vea_12m": vea_ret,
        "eem_12m": eem_ret,
        "acwi_12m": acwi_ret,
        "agg_12m": agg_ret,
        "risk_free": risk_free_annual,
        "leader": leader,
        "held": held,
        "buffer": buffer,
        "buffer_kept": bool(leader and signal == held and leader != held),
        "lead_gap": (candidates[leader] - candidates[held]
                     if leader and held in candidates and leader != held else None),
    }


def backtest_gem(prices: pd.DataFrame, risk_free_annual: float,
                 start_capital: float = 10000, lookback: int = 252,
                 skip: int = 0,
                 trend_filter: bool = False,
                 sma_window: int = 200,
                 vol_target: float | None = None,
                 max_leverage: float = 1.0,
                 vol_window: int = 20,
                 transaction_cost: float = 0.0,
                 tax_belka: float = 0.0,
                 regime_series: pd.Series | None = None,
                 regime_threshold: float = 30.0,
                 switch_buffer: float = GEM_SWITCH_BUFFER) -> dict:
    """Backtest klasycznego GEM vs Buy&Hold QQQ vs ACWI vs AGG.

    UWAGA: Default zmieniony 2026-05-23 z 12M-1 skip-month (lookback=273, skip=21)
    na czyste 12M no-skip (lookback=252, skip=0). Pierwotne uzasadnienie (+4,6 p.p.
    CAGR/rok) NIE odtworzylo sie w re-tescie 2026-10-08 — patrz CLAUDE.md i
    scripts/recheck_skip_month.py (12M-1 lepsze w calym okresie 2012-2026). Skip-month (Jegadeesh & Titman
    1993) dziala dla akcji indywidualnych — na koszykach ETF tracimy timing.
    Dla porownania historycznego skip-month uzyj lookback=273, skip=21.

    Args:
        prices: DataFrame z cenami (wymagane: QQQ, VEA, EEM, ACWI, AGG)
        risk_free_annual: roczna stopa wolna w % (np. 4.5)
        start_capital: kapital poczatkowy
        lookback: okno momentum w dniach (default 252 = 12M no skip)
        skip: ile dni pominac od konca (default 0 = no skip; ustaw 21 dla 12M-1)
        trend_filter: jesli True, dodatkowo wymaga cena > SMA(sma_window) dla
            wybranego aktywa akcyjnego; inaczej → AGG. Redukuje whipsawy w
            rynku bocznym przez AND z filtrem trendu (Faber-style).
        sma_window: okno SMA dla filtra trendu (default 200 dni)
        vol_target: jesli ustawione (np. 0.15 = 15% rocznie), skaluj pozycje
            tak, aby oczekiwana zmiennosc = target. pos = target/realized, clamped
            do [0, max_leverage]. None = wylaczone (defaultowy full-position).
            Scalowanie tylko gdy sygnal = akcje; AGG zawsze full.
        max_leverage: maks. dzwignia przy vol_target (1.0 = bez dzwigni, 2.0 = 2x)
        vol_window: okno realizowanej zmiennosci (dni, default 20)
        transaction_cost: koszt roundtrip przy zmianie sygnalu, ulamek (np. 0.002 = 0.2%).
            Reprezentuje sell+buy przy pelnym przelaczeniu pozycji. Default 0 = brak.
        tax_belka: stawka podatku Belki, ulamek (np. 0.19 = 19%). Pobrany od segmentu
            w momencie zamkniecia pozycji, jesli segment_gain > 0. Straty NIE
            przenoszone (uproszczenie). Default 0 = brak podatku.
        switch_buffer: bufor zmiany lidera (ulamek zwrotu 12M, default 0.015 = 1,5 p.p.);
            0 = klasyczna regula bez bufora.

    Returns dict z:
        equity_gem, equity_qqq, equity_acwi, equity_agg: pd.Series equity curves
        stats: dict ze statystykami per strategia (CAGR, DD, Sharpe, Sortino,
               Calmar; dla "GEM" dodatkowo Win Rate, Profit Factor, Trades)
        signals: lista (date, signal) zmian sygnalu
    """
    required = ["QQQ", "VEA", "EEM", "ACWI", "AGG"]
    for t in required:
        if t not in prices.columns:
            return None

    prices_clean = prices[required].dropna()
    if len(prices_clean) < lookback + 10:
        return None

    dates = prices_clean.index[lookback:]
    daily_returns = prices_clean.pct_change()
    rf_decimal = risk_free_annual / 100.0

    equity_assets = ["QQQ", "VEA", "EEM", "ACWI"]
    sma = (prices_clean[equity_assets].rolling(sma_window, min_periods=max(50, sma_window // 4)).mean()
           if trend_filter else None)

    regime_aligned: pd.Series | None = None
    if regime_series is not None:
        regime_aligned = regime_series.reindex(prices_clean.index).ffill()

    def _resolve_signal(idx: int, held: str | None = None) -> str:
        if idx < lookback or idx < skip:
            return "AGG"
        if regime_aligned is not None:
            rv = regime_aligned.iloc[idx]
            if pd.notna(rv) and rv > regime_threshold:
                return "AGG"
        candidates = {
            a: prices_clean[a].iloc[idx - skip] / prices_clean[a].iloc[idx - lookback] - 1
            for a in equity_assets
        }
        # Momentum absolutny na zwyciezcy + bufor zmiany — spojnie z gem_classic_signal
        best, _ = gem_pick(candidates, rf_decimal, held, switch_buffer)
        if best == "AGG":
            return "AGG"
        if trend_filter and sma is not None and idx >= 1:
            # Uzyj wczorajszej ceny + SMA (no lookahead w decyzji na dzis)
            price_prev = prices_clean[best].iloc[idx - 1]
            sma_prev = sma[best].iloc[idx - 1]
            if pd.notna(sma_prev) and price_prev < sma_prev:
                return "AGG"
        return best

    idx0 = prices_clean.index.get_loc(dates[0])
    current_signal = _resolve_signal(idx0)
    signals_log = [(dates[0], current_signal)]

    # Vol targeting: precompute realized vol per equity asset (none for AGG)
    vols = None
    if vol_target is not None:
        vols = {a: calc_realized_vol(prices_clean[a], vol_window) for a in equity_assets}

    rf_daily = rf_decimal / 252

    gem_equity = [start_capital]
    segment_start_eq = start_capital
    for i in range(1, len(dates)):
        date = dates[i]
        idx = prices_clean.index.get_loc(date)

        if i % 21 == 0:
            # Sygnal z danych do zamkniecia POPRZEDNIEJ sesji — przy skip=0
            # _resolve_signal(idx) siegalo po cene z dnia idx, a potem inkasowany
            # byl zwrot z tego samego dnia (lookahead). Spojne z trend_filter
            # i vol targetingiem, ktore juz uzywaja idx-1.
            new_signal = _resolve_signal(idx - 1, current_signal)
            if new_signal != current_signal:
                # Realize segment: tax Belka na zysku, koszt roundtrip
                current_eq = gem_equity[-1]
                if tax_belka > 0:
                    seg_gain = current_eq - segment_start_eq
                    if seg_gain > 0:
                        current_eq -= tax_belka * seg_gain
                if transaction_cost > 0:
                    current_eq *= (1 - transaction_cost)
                gem_equity[-1] = current_eq
                segment_start_eq = current_eq
                signals_log.append((date, new_signal))
                current_signal = new_signal

        day_ret = daily_returns.loc[date, current_signal]
        if pd.isna(day_ret):
            gem_equity.append(gem_equity[-1])
            continue

        if vol_target is not None and current_signal in equity_assets:
            # uzyj wczorajszej realized vol (brak lookahead)
            rv_series = vols[current_signal]
            rv = rv_series.iloc[idx - 1] if idx >= 1 else np.nan
            pos = vol_target_position(rv, vol_target, max_leverage=max_leverage)
            port_ret = pos * day_ret + (1 - pos) * rf_daily
        else:
            port_ret = day_ret

        gem_equity.append(gem_equity[-1] * (1 + port_ret))

    qqq_prices = prices_clean["QQQ"].loc[dates]
    acwi_prices = prices_clean["ACWI"].loc[dates]
    agg_prices = prices_clean["AGG"].loc[dates]

    eq_gem = pd.Series(gem_equity, index=dates, name="GEM")
    eq_qqq = pd.Series((start_capital * qqq_prices / qqq_prices.iloc[0]).values, index=dates, name="QQQ Buy&Hold")
    eq_acwi = pd.Series((start_capital * acwi_prices / acwi_prices.iloc[0]).values, index=dates, name="ACWI Buy&Hold")
    eq_agg = pd.Series((start_capital * agg_prices / agg_prices.iloc[0]).values, index=dates, name="AGG Buy&Hold")

    stats = {
        "GEM": calc_stats(eq_gem, 252, rf_decimal),
        "QQQ B&H": calc_stats(eq_qqq, 252, rf_decimal),
        "ACWI B&H": calc_stats(eq_acwi, 252, rf_decimal),
        "AGG B&H": calc_stats(eq_agg, 252, rf_decimal),
    }
    stats["GEM"].update(trade_stats(signals_log, eq_gem))

    return {
        "equity_gem": eq_gem,
        "equity_qqq": eq_qqq,
        "equity_acwi": eq_acwi,
        "equity_agg": eq_agg,
        "stats": stats,
        "signals": signals_log,
        # ostatnie sprawdzenie sygnalu i ile sesji do kolejnego (co 21 sesji)
        "last_check": dates[(len(dates) - 1) // 21 * 21],
        "next_check_in": 21 - (len(dates) - 1) % 21,
    }


def backtest_sma200(prices: pd.DataFrame, risk_free_annual: float,
                    start_capital: float = 10000, sma_window: int = 200,
                    buffer_pct: float = 0.0,
                    monthly_check: bool = False,
                    vol_target: float | None = None,
                    max_leverage: float = 1.0,
                    vol_window: int = 20,
                    transaction_cost: float = 0.0,
                    tax_belka: float = 0.0,
                    regime_series: pd.Series | None = None,
                    regime_threshold: float = 30.0) -> dict | None:
    """Backtest QQQ + SMA 200: QQQ gdy cena > SMA(200), AGG gdy ponizej.

    Args:
        prices: DataFrame z cenami (wymagane: QQQ, AGG)
        risk_free_annual: roczna stopa wolna w %
        start_capital: kapital poczatkowy
        sma_window: okno SMA (default 200)
        buffer_pct: histereza (0.01 = 1%). Switch do AGG tylko gdy cena <
            SMA * (1 - buffer); switch do QQQ tylko gdy cena > SMA * (1 + buffer).
            Redukuje whipsawy w rynku bocznym — Faber rekomenduje 2%.
        monthly_check: jesli True, sprawdzaj sygnal tylko co ~21 dni (rebalans
            miesieczny zamiast dziennego). Dalej redukuje whipsawy kosztem
            opoznionej reakcji.
        vol_target: cel rocznej zmiennosci (np. 0.15 = 15%). Pozycja =
            target/realized, clamped do [0, max_leverage]. None = wylaczone.
            Scalowanie dziala tylko gdy sygnal = QQQ; AGG zawsze full.
        max_leverage: maks. dzwignia dla vol_target (1.0 = bez dzwigni)
        vol_window: okno realizowanej zmiennosci (dni, default 20)
        transaction_cost: roundtrip przy zmianie sygnalu (ulamek, default 0)
        tax_belka: stawka podatku Belki na zyskownym segmencie (default 0)

    Returns dict z equity curves, stats (z Sortino/Calmar/Win Rate), signals.
    """
    required = ["QQQ", "AGG"]
    for t in required:
        if t not in prices.columns:
            return None

    prices_clean = prices[required].dropna()
    if len(prices_clean) < sma_window + 10:
        return None

    qqq = prices_clean["QQQ"]
    sma = qqq.rolling(window=sma_window).mean()

    start_idx = prices_clean.index[sma_window]
    dates = prices_clean.index[prices_clean.index >= start_idx]
    daily_returns = prices_clean.pct_change()
    rf_decimal = risk_free_annual / 100.0
    upper_mult = 1.0 + buffer_pct
    lower_mult = 1.0 - buffer_pct

    regime_aligned: pd.Series | None = None
    if regime_series is not None:
        regime_aligned = regime_series.reindex(prices_clean.index).ffill()

    def _regime_blocks(date) -> bool:
        if regime_aligned is None:
            return False
        rv = regime_aligned.loc[date] if date in regime_aligned.index else np.nan
        return bool(pd.notna(rv) and rv > regime_threshold)

    # Poczatkowy sygnal bez histerezy (pierwsza decyzja)
    if _regime_blocks(dates[0]):
        current_signal = "AGG"
    else:
        current_signal = "QQQ" if qqq.loc[dates[0]] > sma.loc[dates[0]] else "AGG"
    signals_log = [(dates[0], current_signal)]

    # Vol targeting: precompute realized vol na QQQ (AGG niescalowany)
    qqq_vol = calc_realized_vol(qqq, vol_window) if vol_target is not None else None
    rf_daily = rf_decimal / 252

    equity = [start_capital]
    segment_start_eq = start_capital
    for i in range(1, len(dates)):
        date = dates[i]
        date_prev = dates[i - 1]

        # Sprawdzamy sygnal codziennie lub co miesiac
        check_today = (not monthly_check) or (i % 21 == 0)
        if check_today:
            p = qqq.loc[date_prev]
            s = sma.loc[date_prev]
            if pd.notna(p) and pd.notna(s):
                new_sig = None
                if _regime_blocks(date_prev) and current_signal != "AGG":
                    new_sig = "AGG"
                elif current_signal == "QQQ" and p < s * lower_mult:
                    new_sig = "AGG"
                elif current_signal == "AGG" and p > s * upper_mult and not _regime_blocks(date_prev):
                    new_sig = "QQQ"
                if new_sig is not None:
                    current_eq = equity[-1]
                    if tax_belka > 0:
                        seg_gain = current_eq - segment_start_eq
                        if seg_gain > 0:
                            current_eq -= tax_belka * seg_gain
                    if transaction_cost > 0:
                        current_eq *= (1 - transaction_cost)
                    equity[-1] = current_eq
                    segment_start_eq = current_eq
                    current_signal = new_sig
                    signals_log.append((date, new_sig))

        day_ret = daily_returns.loc[date, current_signal]
        if pd.isna(day_ret):
            equity.append(equity[-1])
            continue

        if vol_target is not None and current_signal == "QQQ":
            rv = qqq_vol.loc[date_prev]
            pos = vol_target_position(rv, vol_target, max_leverage=max_leverage)
            port_ret = pos * day_ret + (1 - pos) * rf_daily
        else:
            port_ret = day_ret

        equity.append(equity[-1] * (1 + port_ret))

    eq_sma = pd.Series(equity, index=dates, name="QQQ+SMA200")
    qqq_prices = qqq.loc[dates]
    eq_qqq = pd.Series((start_capital * qqq_prices / qqq_prices.iloc[0]).values,
                        index=dates, name="QQQ Buy&Hold")
    agg_prices = prices_clean["AGG"].loc[dates]
    eq_agg = pd.Series((start_capital * agg_prices / agg_prices.iloc[0]).values,
                        index=dates, name="AGG Buy&Hold")

    stats = {
        "QQQ+SMA200": calc_stats(eq_sma, 252, rf_decimal),
        "QQQ B&H": calc_stats(eq_qqq, 252, rf_decimal),
        "AGG B&H": calc_stats(eq_agg, 252, rf_decimal),
    }
    stats["QQQ+SMA200"].update(trade_stats(signals_log, eq_sma))

    return {
        "equity_sma": eq_sma,
        "equity_qqq": eq_qqq,
        "equity_agg": eq_agg,
        "stats": stats,
        "signals": signals_log,
    }


def backtest_tqqq_mom(prices: pd.DataFrame, risk_free_annual: float,
                      start_capital: float = 10000, lookback: int = 252,
                      skip: int = 0,
                      leverage: float = 3.0,
                      expense_ratio: float = 0.0,
                      borrow_spread: float = 0.0,
                      transaction_cost: float = 0.0,
                      tax_belka: float = 0.0,
                      regime_series: pd.Series | None = None,
                      regime_threshold: float = 30.0) -> dict | None:
    """Backtest TQQQ + Momentum: syntetyczny leveraged ETF (default 3x QQQ), timing 12M no skip.

    UWAGA: Default zmieniony 2026-05-23 z 12M-1 skip-month na czyste 12M no-skip
    (lookback=252, skip=0) — patrz docstring backtest_gem dla uzasadnienia. Dla
    skip-month historycznej semantyki uzyj lookback=273, skip=21.

    Formula realistyczna (gdy expense_ratio/borrow_spread > 0):
        daily_lev = L * qqq_daily - (L-1) * (rf + spread)/252 - expense_ratio/252

    Volatility drag jest obecny automatycznie przez compounding dziennych zwrotow
    (NIE trzeba dodawac osobno). Brakujacym elementem wzgledem realnego TQQQ jest
    koszt finansowania pozyczonej dzwigni + expense ratio — te parametry pozwalaja
    porownac naiwny 3x vs realistyczny TQQQ.

    Args:
        prices: DataFrame z cenami (wymagane: QQQ, AGG)
        risk_free_annual: roczna stopa wolna w %
        start_capital: kapital poczatkowy
        lookback: okno momentum w dniach (default 252 = 12M no skip)
        skip: ile dni pominac od konca (default 0 = no skip; ustaw 21 dla 12M-1)
        leverage: mnoznik dzwigni (default 3.0 = TQQQ, 2.0 = SSO/QLD, 1.0 = bez)
        expense_ratio: roczny koszt zarzadzania jako ulamek (TQQQ: 0.0088 = 0.88%)
            Default 0.0 = naiwny syntetyk bez kosztow.
        borrow_spread: spread ponad rf dla kosztu finansowania dzwigni, ulamek
            (typowe ~0.005 = 0.5%). Default 0.0 = tylko rf bez spreadu.

    Returns dict z equity curves, stats, signals.
    """
    required = ["QQQ", "AGG"]
    for t in required:
        if t not in prices.columns:
            return None

    prices_clean = prices[required].dropna()
    if len(prices_clean) < lookback + 10:
        return None

    dates = prices_clean.index[lookback:]
    qqq_daily = prices_clean["QQQ"].pct_change()
    agg_daily = prices_clean["AGG"].pct_change()

    rf_decimal = risk_free_annual / 100.0
    # Koszty dzienne dla leveraged ETF
    financing_daily = (leverage - 1) * (rf_decimal + borrow_spread) / 252
    expense_daily = expense_ratio / 252
    # Syntetyczny leveraged ETF z kosztami (financing + ER). Naiwny gdy obydwa = 0.
    tqqq_daily = leverage * qqq_daily - financing_daily - expense_daily

    regime_aligned: pd.Series | None = None
    if regime_series is not None:
        regime_aligned = regime_series.reindex(prices_clean.index).ffill()

    def _regime_blocks_idx(idx: int) -> bool:
        if regime_aligned is None:
            return False
        rv = regime_aligned.iloc[idx]
        return bool(pd.notna(rv) and rv > regime_threshold)

    # Poczatkowy sygnal
    idx0 = prices_clean.index.get_loc(dates[0])
    if idx0 >= lookback and idx0 >= skip:
        qqq_r0 = prices_clean["QQQ"].iloc[idx0 - skip] / prices_clean["QQQ"].iloc[idx0 - lookback] - 1
    else:
        qqq_r0 = 0

    if _regime_blocks_idx(idx0):
        current_signal = "AGG"
    else:
        current_signal = "TQQQ" if qqq_r0 > rf_decimal else "AGG"
    signals_log = [(dates[0], current_signal)]

    # TQQQ+Momentum equity
    mom_equity = [start_capital]
    segment_start_eq = start_capital
    # TQQQ Buy&Hold equity
    tqqq_bh_equity = [start_capital]

    for i in range(1, len(dates)):
        date = dates[i]
        idx = prices_clean.index.get_loc(date)

        # Rebalans co 21 dni (miesieczny)
        if i % 21 == 0:
            # Sygnal z danych do zamkniecia poprzedniej sesji (brak lookaheadu —
            # przy skip=0 cena z dnia idx decydowala o zwrocie z dnia idx).
            sig_idx = idx - 1
            if sig_idx >= lookback and sig_idx >= skip:
                qqq_ret = (prices_clean["QQQ"].iloc[sig_idx - skip]
                           / prices_clean["QQQ"].iloc[sig_idx - lookback] - 1)
            else:
                qqq_ret = 0

            if _regime_blocks_idx(sig_idx):
                new_signal = "AGG"
            else:
                new_signal = "TQQQ" if qqq_ret > rf_decimal else "AGG"
            if new_signal != current_signal:
                current_eq = mom_equity[-1]
                if tax_belka > 0:
                    seg_gain = current_eq - segment_start_eq
                    if seg_gain > 0:
                        current_eq -= tax_belka * seg_gain
                if transaction_cost > 0:
                    current_eq *= (1 - transaction_cost)
                mom_equity[-1] = current_eq
                segment_start_eq = current_eq
                signals_log.append((date, new_signal))
                current_signal = new_signal

        # Dzienny zwrot strategii
        if current_signal == "TQQQ":
            day_ret = tqqq_daily.loc[date]
        else:
            day_ret = agg_daily.loc[date]

        if pd.notna(day_ret):
            mom_equity.append(mom_equity[-1] * (1 + day_ret))
        else:
            mom_equity.append(mom_equity[-1])

        # TQQQ B&H
        tqqq_ret = tqqq_daily.loc[date]
        if pd.notna(tqqq_ret):
            tqqq_bh_equity.append(tqqq_bh_equity[-1] * (1 + tqqq_ret))
        else:
            tqqq_bh_equity.append(tqqq_bh_equity[-1])

    # Equity curves
    eq_mom = pd.Series(mom_equity, index=dates, name="TQQQ+Momentum")
    eq_tqqq_bh = pd.Series(tqqq_bh_equity, index=dates, name="TQQQ Buy&Hold")
    qqq_prices = prices_clean["QQQ"].loc[dates]
    eq_qqq = pd.Series((start_capital * qqq_prices / qqq_prices.iloc[0]).values,
                        index=dates, name="QQQ Buy&Hold")
    agg_prices = prices_clean["AGG"].loc[dates]
    eq_agg = pd.Series((start_capital * agg_prices / agg_prices.iloc[0]).values,
                        index=dates, name="AGG Buy&Hold")

    stats = {
        "TQQQ+Mom": calc_stats(eq_mom, 252, rf_decimal),
        "TQQQ B&H": calc_stats(eq_tqqq_bh, 252, rf_decimal),
        "QQQ B&H": calc_stats(eq_qqq, 252, rf_decimal),
        "AGG B&H": calc_stats(eq_agg, 252, rf_decimal),
    }
    stats["TQQQ+Mom"].update(trade_stats(signals_log, eq_mom))

    return {
        "equity_tqqq_mom": eq_mom,
        "equity_tqqq_bh": eq_tqqq_bh,
        "equity_qqq": eq_qqq,
        "equity_agg": eq_agg,
        "stats": stats,
        "signals": signals_log,
    }


def backtest_gem_extended(prices: pd.DataFrame, risk_free_annual: float,
                          risk_assets: list[str],
                          safe_asset: str = "AGG",
                          top_n: int = 2,
                          lookback: int = 252,
                          skip: int = 0,
                          start_capital: float = 10000,
                          rebalance_freq: int = 21,
                          transaction_cost: float = 0.0,
                          tax_belka: float = 0.0,
                          benchmark_ticker: str | None = None) -> dict | None:
    """Backtest GEM Extended: top N equal-weight z dowolnego universe ETF/krypto.

    Rozszerzenie klasycznego GEM (Antonacci 2014) o:
    - Dowolne universe (mozesz dodac GLD, TLT, VNQ, IWM, BTC-USD, sektory)
    - Top N equal-weight zamiast 100% all-in (lepsza dywersyfikacja)
    - Konfigurowalne safe_asset (AGG / TLT / SHV)
    - Filtr: aktywo musi miec momentum > rf zeby trafic do koszyka

    Backtest 11.5y (2014-2026) z BTC + 9 ETF (QQQ/SPY/VEA/EEM/GLD/TLT/VNQ/IWM/BTC,
    fallback AGG) Top-2 wykazal CAGR 42,8% / Sharpe 1,10 / MaxDD -52% — vs baseline
    5-ETF GEM CAGR 15,8% / Sharpe 0,65 / MaxDD -29%. Wieksza ekspozycja na trendowe
    aktywa (krypto, surowce) generuje alpha, ale za cene wiekszego drawdownu.

    Args:
        prices: DataFrame cen (musi zawierac wszystkie risk_assets + safe_asset)
        risk_free_annual: roczna stopa wolna w % (np. 4.5)
        risk_assets: lista risk ETF (np. ["QQQ","VEA","EEM","ACWI","GLD","TLT","VNQ","IWM","BTC-USD"])
        safe_asset: ticker safe haven (default "AGG" — investment grade bonds)
        top_n: ile aktywow trzymac equal-weight (default 2)
        lookback: okno momentum w dniach (default 252 = 12M no-skip)
        skip: dni pominac (default 0)
        start_capital: kapital poczatkowy
        rebalance_freq: dni miedzy rebalansami (default 21 = miesieczny)
        transaction_cost: roundtrip cost (skalowany turnoverem, default 0)
        tax_belka: stawka Belki na realizowanych zyskach (default 0)
        benchmark_ticker: opcjonalny ticker do dodania jako benchmark B&H (np. "SPY")

    Returns:
        dict z equity, equity_safe (safe_asset B&H), equity_bench (jesli ticker podany),
              stats, signals_log, holdings_history.
    """
    if top_n < 1:
        return None
    required = list(risk_assets) + [safe_asset]
    if benchmark_ticker and benchmark_ticker not in required:
        required.append(benchmark_ticker)
    available = [t for t in required if t in prices.columns]
    missing = set(required) - set(available)
    if missing:
        # Try with only available
        risk_assets = [r for r in risk_assets if r in prices.columns]
        if not risk_assets or safe_asset not in prices.columns:
            return None

    cols = list(set(risk_assets + [safe_asset]))
    if (benchmark_ticker and benchmark_ticker in prices.columns
            and benchmark_ticker not in cols):
        cols.append(benchmark_ticker)
    prices_clean = prices[cols].dropna(how="any")
    if len(prices_clean) < lookback + 10:
        return None

    dates = prices_clean.index[lookback:]
    daily_returns = prices_clean.pct_change()
    rf_decimal = risk_free_annual / 100.0

    def _signal(idx: int) -> list[str]:
        if idx < lookback or idx < skip:
            return [safe_asset]
        candidates = {}
        for a in risk_assets:
            try:
                r = (prices_clean[a].iloc[idx - skip] /
                     prices_clean[a].iloc[idx - lookback] - 1)
                if pd.notna(r):
                    candidates[a] = r
            except (IndexError, KeyError):
                continue
        positive = {a: r for a, r in candidates.items() if r > rf_decimal}
        if not positive:
            return [safe_asset]
        sorted_pos = sorted(positive.items(), key=lambda x: x[1], reverse=True)
        return [c[0] for c in sorted_pos[:top_n]]

    idx0 = prices_clean.index.get_loc(dates[0])
    current = _signal(idx0)
    signals_log: list[tuple] = [(dates[0], "+".join(current))]
    holdings_history: list[tuple] = [(dates[0], list(current))]

    equity = [start_capital]
    segment_start_eq = start_capital
    for i in range(1, len(dates)):
        date = dates[i]
        idx = prices_clean.index.get_loc(date)

        if i % rebalance_freq == 0:
            # Sygnal z danych do zamkniecia poprzedniej sesji (brak lookaheadu).
            new_sig = _signal(idx - 1)
            if set(new_sig) != set(current):
                # turnover = frakcja zmienionych
                if current:
                    changed = len(set(current) - set(new_sig))
                    turnover = changed / max(len(current), 1)
                else:
                    turnover = 0.0
                if turnover > 0 and (transaction_cost > 0 or tax_belka > 0):
                    current_eq = equity[-1]
                    if tax_belka > 0:
                        seg_gain = current_eq - segment_start_eq
                        if seg_gain > 0:
                            current_eq -= tax_belka * seg_gain * turnover
                    if transaction_cost > 0:
                        current_eq *= (1 - transaction_cost * turnover)
                    equity[-1] = current_eq
                    segment_start_eq = current_eq
                current = new_sig
                signals_log.append((date, "+".join(current)))
                holdings_history.append((date, list(current)))

        # Equal-weight return for current holdings
        rets = daily_returns.loc[date, current]
        if hasattr(rets, "mean"):
            port_ret = rets.mean()
        else:
            port_ret = rets
        if pd.isna(port_ret):
            equity.append(equity[-1])
            continue
        equity.append(equity[-1] * (1 + port_ret))

    eq = pd.Series(equity, index=dates, name=f"GEM Ext Top-{top_n}")
    stats = calc_stats(eq, 252, rf_decimal)
    stats.update(trade_stats(signals_log, eq))

    # Safe-asset B&H benchmark
    safe_prices = prices_clean[safe_asset].loc[dates]
    eq_safe = pd.Series(
        (start_capital * safe_prices / safe_prices.iloc[0]).values,
        index=dates, name=f"{safe_asset} B&H"
    )

    result = {
        "equity": eq,
        "equity_safe": eq_safe,
        "stats": {
            f"GEM Ext Top-{top_n}": stats,
            f"{safe_asset} B&H": calc_stats(eq_safe, 252, rf_decimal),
        },
        "signals": signals_log,
        "holdings_history": holdings_history,
    }

    if benchmark_ticker and benchmark_ticker in prices_clean.columns:
        bench_prices = prices_clean[benchmark_ticker].loc[dates]
        eq_bench = pd.Series(
            (start_capital * bench_prices / bench_prices.iloc[0]).values,
            index=dates, name=f"{benchmark_ticker} B&H"
        )
        result["equity_benchmark"] = eq_bench
        result["stats"][f"{benchmark_ticker} B&H"] = calc_stats(eq_bench, 252, rf_decimal)

    return result


# Rynki rozwiniete ex-US = VEA (jak w GEM klasycznym; FTSE Developed ex-US z Kanada, blizej
# MSCI World ex-US autora niz EFA/EAFE). VEA notowany od VII 2007 — wczesniej zwroty EFA.
GM_EQUITY_EX_US = ["VEA", "EEM"]    # rynki rozwiniete ex-US, rynki wschodzace
GM_EX_US_PROXY = {"VEA": "EFA"}     # uzupelnienie historii sprzed debiutu
GM_BONDS = ["TBILL", "IEF"]         # bony 3M (syntetyczne z ^IRX), obligacje USA 7-10Y
GM_SESSIONS_PER_MONTH = 21          # biezacy sygnal: 12M = 252 sesje, jak gem_classic_signal


def splice_proxy(prices: pd.DataFrame, primary: str, proxy: str) -> pd.DataFrame:
    """Uzupelnia historie `primary` sprzed jej pierwszej wyceny zwrotami `proxy`.

    Od pierwszej waznej ceny primary nic sie nie zmienia; wczesniej cena = cena proxy
    przeskalowana tak, by w dniu debiutu obie serie sie stykaly (zwroty proxy 1:1).
    Gdy primary nie ma kolumny, kopiuje proxy. Bez proxy zwraca dane bez zmian.
    """
    if proxy not in prices.columns:
        return prices
    out = prices.copy()
    prx = out[proxy]
    if primary not in out.columns or out[primary].dropna().empty:
        out[primary] = prx
        return out
    first = out[primary].first_valid_index()
    if pd.isna(prx.get(first, np.nan)):
        return out
    scale = out.at[first, primary] / prx.loc[first]
    early = out.index < first
    out.loc[early, primary] = prx.loc[early] * scale
    return out


def _gm_with_proxies(prices: pd.DataFrame) -> pd.DataFrame:
    for primary, proxy in GM_EX_US_PROXY.items():
        prices = splice_proxy(prices, primary, proxy)
    return prices


def tbill_index(irx: pd.Series) -> pd.Series:
    """Indeks total return bonow 3M z rentownosci ^IRX (w %).

    Odsetki narastaja dziennie wg rentownosci znanej na zamkniecie poprzedniej
    sesji. Pozwala trzymac "obligacje 3M" bez ETF-u (SHV/BIL startuja dopiero w 2007).
    """
    y = irx.dropna()
    if y.empty:
        return y
    daily = y.shift(1).fillna(y.iloc[0]) / 100 / 252
    return (1 + daily).cumprod() * 100


def gold_momentum_pick(mom: dict[str, float], gold: str = "GLD",
                       us: str = "SPY") -> tuple[str, str]:
    """Regula Gold Momentum (Inwestomat). Zwraca (galaz, aktywo).

    1. Momentum absolutne: najwyzszy zwrot z akcji USA (us) / zloto / bony 3M wybiera galaz.
    2. Galaz akcji: najlepszy z us / VEA / EEM (momentum relatywne; VEA jak w GEM klasycznym,
       przed VII 2007 zwroty EFA — patrz splice_proxy).
    Autor uzywa S&P 500 (us="SPY"); us="QQQ" = wariant z Nasdaq-100 jak w GEM.
       Galaz obligacji: lepsze z bonow 3M / obligacji 7-10Y. Galaz zlota: zloto.
    """
    branch = max([us, gold, "TBILL"], key=lambda a: mom[a])
    if branch == us:
        return "Akcje", max([us] + GM_EQUITY_EX_US, key=lambda a: mom[a])
    if branch == "TBILL":
        return "Obligacje", max(GM_BONDS, key=lambda a: mom[a])
    return "Zloto", gold


def _gm_monthly(prices: pd.DataFrame, tbill: pd.Series, gold: str,
                us: str = "SPY") -> pd.DataFrame | None:
    cols = [us] + GM_EQUITY_EX_US + [gold, "IEF"]
    prices = _gm_with_proxies(prices)
    if any(c not in prices.columns for c in cols) or tbill is None or tbill.empty:
        return None
    daily = prices[cols].copy()
    daily["TBILL"] = tbill.reindex(daily.index).ffill()
    return daily.ffill().dropna().resample("ME").last().dropna()


def backtest_gold_momentum(prices: pd.DataFrame, tbill: pd.Series,
                           gold: str = "GLD", lookback_months: int = 12,
                           us: str = "SPY",
                           start_capital: float = 10000,
                           transaction_cost: float = 0.0,
                           tax_belka: float = 0.0) -> dict | None:
    """Backtest strategii Gold Momentum na danych miesiecznych.

    Decyzja na zamkniecie miesiaca m (momentum z cen koncow miesiecy m i
    m-lookback), pozycja trzymana przez miesiac m+1 — brak lookaheadu.
    Ostatni wiersz moze byc niepelnym biezacym miesiacem.

    Args:
        prices: dzienne ceny (total return) us (SPY/QQQ), VEA (+ EFA do uzupelnienia sprzed 2007),
            EEM, IEF + ticker zlota
        tbill: indeks bonow 3M z tbill_index()
        tax_belka / transaction_cost: przy kazdej zmianie aktywa (jak backtest_gem)

    Returns dict: equity (nazwa -> miesieczna Series), stats, signals
        [(data_wejscia, aktywo)], branches (Series galezi per miesiac), monthly.
    """
    m = _gm_monthly(prices, tbill, gold, us)
    L = lookback_months
    if m is None or len(m) < L + 3:
        return None
    rets = m.pct_change()
    mom = m / m.shift(L) - 1
    dates = m.index[L:]

    equity = [start_capital]
    seg_start = start_capital
    signals: list[tuple] = []
    branches = {}
    current = None
    for i in range(L, len(m) - 1):
        branch, asset = gold_momentum_pick(mom.iloc[i].to_dict(), gold, us)
        branches[m.index[i]] = branch
        eq = equity[-1]
        if asset != current:
            if current is not None:
                if tax_belka > 0 and eq > seg_start:
                    eq -= tax_belka * (eq - seg_start)
                if transaction_cost > 0:
                    eq *= 1 - transaction_cost
                equity[-1] = eq
                seg_start = eq
            signals.append((m.index[i], asset))
            current = asset
        equity.append(eq * (1 + rets[asset].iloc[i + 1]))

    curves = {"GEM Gold Momentum": pd.Series(equity, index=dates, name="GEM Gold Momentum")}
    for t in (us, gold, "VEA", "EEM"):
        p = m[t].loc[dates]
        curves[f"{t} B&H"] = start_capital * p / p.iloc[0]
    tb = m["TBILL"].loc[dates]
    years = (len(dates) - 1) / 12
    rf_decimal = (tb.iloc[-1] / tb.iloc[0]) ** (1 / years) - 1 if years > 0 else 0.0

    stats = {n: calc_stats(s, 12, rf_decimal) for n, s in curves.items()}
    stats["GEM Gold Momentum"].update(trade_stats(signals, curves["GEM Gold Momentum"]))
    return {
        "equity": curves,
        "stats": stats,
        "signals": signals,
        "branches": pd.Series(branches),
        "rf_decimal": rf_decimal,
    }


def gold_momentum_now(prices: pd.DataFrame, tbill: pd.Series, gold: str = "GLD",
                      lookback_months: int = 12, us: str = "SPY") -> dict | None:
    """Biezacy sygnal z ostatniego zamkniecia.

    Okno = lookback_months * 21 sesji (12M = 252 sesje), ta sama definicja co
    gem_classic_signal, zeby oba sygnaly liczyly momentum od tej samej daty.
    Backtest (decyzje na koniec miesiaca) dalej uzywa cen koncow miesiecy.
    """
    cols = [us] + GM_EQUITY_EX_US + [gold, "IEF"]
    prices = _gm_with_proxies(prices)
    if any(c not in prices.columns for c in cols) or tbill is None or tbill.empty:
        return None
    d = prices[cols].copy()
    d["TBILL"] = tbill.reindex(d.index).ffill()
    d = d.ffill().dropna()
    # sesje gieldy akcji (bez dni, w ktore notowany byl tylko ^IRX) — jak w GEM klasycznym
    d = d[prices[us].reindex(d.index).notna()]
    n = lookback_months * GM_SESSIONS_PER_MONTH
    if len(d) <= n:
        return None
    last = d.index[-1]
    past = d.iloc[-1 - n]
    mom = (d.iloc[-1] / past - 1).to_dict()
    branch, asset = gold_momentum_pick(mom, gold, us)
    return {"date": last, "returns": mom, "branch": branch, "asset": asset}


def gold_momentum_sensitivity(prices: pd.DataFrame, tbill: pd.Series, gold: str = "GLD",
                              windows=range(3, 16), us: str = "SPY") -> pd.DataFrame:
    """CAGR / Max DD / liczba zmian dla roznych okien momentum, na WSPOLNYM okresie
    (start wyznacza najdluzsze okno, zeby krotkie okna nie mialy przewagi dluzszej historii)."""
    windows = list(windows)
    longest = max(windows)
    m = _gm_monthly(prices, tbill, gold, us)
    if m is None or len(m) < longest + 3:
        return pd.DataFrame()
    start = m.index[longest]
    rows = []
    for w in windows:
        res = backtest_gold_momentum(prices, tbill, gold, lookback_months=w, us=us)
        if res is None:
            continue
        eq = res["equity"]["GEM Gold Momentum"].loc[start:]
        eq = eq / eq.iloc[0]
        s = calc_stats(eq, 12, res["rf_decimal"])
        n_sw = sum(1 for d, _ in res["signals"] if d >= start)
        rows.append({"Okno (mies.)": w, "CAGR": s["CAGR"], "Max Drawdown": s["Max Drawdown"],
                     "Sharpe": s["Sharpe"], "Zmiany": n_sw})
    return pd.DataFrame(rows).set_index("Okno (mies.)")


def annual_returns(equity_curves: dict[str, pd.Series]) -> pd.DataFrame:
    """Zwroty kalendarzowe (rok x strategia). Pierwszy rok liczony od startu krzywej."""
    out = {}
    for name, eq in equity_curves.items():
        eq = eq.dropna()
        if eq.empty:
            continue
        year_end = eq.groupby(eq.index.year).last()
        prev = year_end.shift(1)
        prev.iloc[0] = eq.iloc[0]
        out[name] = year_end / prev - 1
    return pd.DataFrame(out)


def signal_time_share(signals_log: list, index: pd.DatetimeIndex) -> pd.Series:
    """Udzial sesji spedzonych w kazdym aktywie (suma = 1)."""
    if not signals_log or len(index) == 0:
        return pd.Series(dtype=float)
    held = pd.Series(np.nan, index=index, dtype=object)
    for date, sig in signals_log:
        held.loc[date] = sig
    held = held.ffill().dropna()
    return held.value_counts(normalize=True)


def rolling_momentum(prices: pd.Series, window: int = 252) -> pd.Series:
    """Rolling momentum (stopa zwrotu) dla jednego tickera."""
    return prices.pct_change(periods=window)


def drawdown_series(prices: pd.Series) -> pd.Series:
    """Seria drawdown (spadek od szczytu) dla jednego tickera."""
    running_max = prices.cummax()
    return (prices - running_max) / running_max


def monthly_returns_matrix(prices: pd.Series) -> pd.DataFrame:
    """Pivot rok × miesiac z miesięcznymi zwrotami.

    Returns DataFrame: index=rok, kolumny=1..12, wartosci = zwrot procentowy.
    """
    monthly = prices.resample("ME").last().pct_change().dropna()
    df = pd.DataFrame({"year": monthly.index.year, "month": monthly.index.month, "ret": monthly.values})
    pivot = df.pivot_table(index="year", columns="month", values="ret", aggfunc="first")
    pivot.columns = list(range(1, 13))[:len(pivot.columns)]
    return pivot


def top_drawdowns(prices: pd.Series, n: int = 10) -> pd.DataFrame:
    """Top N drawdownow z detalami: peak, trough, recovery, depth, duration.

    Returns DataFrame z kolumnami:
        peak_date, trough_date, recovery_date, depth_pct, days_down, days_recovery
    """
    running_max = prices.cummax()
    dd = (prices - running_max) / running_max

    records = []
    in_dd = False
    peak_date = trough_date = None
    peak_val = trough_val = 0.0

    for date, val in dd.items():
        price = prices.loc[date]
        if val < 0 and not in_dd:
            in_dd = True
            # find peak date
            peak_val = running_max.loc[date]
            mask = prices.loc[:date]
            peak_date = mask[mask == peak_val].index[-1]
            trough_date = date
            trough_val = price
        elif val < 0 and in_dd:
            if price < trough_val:
                trough_date = date
                trough_val = price
        elif val >= 0 and in_dd:
            in_dd = False
            depth = (trough_val / peak_val - 1)
            days_down = (trough_date - peak_date).days
            days_recovery = (date - trough_date).days
            records.append({
                "peak_date": peak_date,
                "trough_date": trough_date,
                "recovery_date": date,
                "depth_pct": depth,
                "days_down": days_down,
                "days_recovery": days_recovery,
            })

    # Handle ongoing drawdown
    if in_dd:
        depth = (trough_val / peak_val - 1)
        days_down = (trough_date - peak_date).days
        records.append({
            "peak_date": peak_date,
            "trough_date": trough_date,
            "recovery_date": None,
            "depth_pct": depth,
            "days_down": days_down,
            "days_recovery": None,
        })

    if not records:
        return pd.DataFrame()

    result = pd.DataFrame(records).sort_values("depth_pct").head(n).reset_index(drop=True)
    result.index = result.index + 1  # 1-based
    return result


def monte_carlo_simulation(equity: pd.Series, years: int = 10,
                           n_sims: int = 1000,
                           trading_days: int = 252) -> pd.DataFrame:
    """Bootstrap Monte Carlo simulation przyszlych sciezek.

    Returns DataFrame: index=dzien (0..years*trading_days), kolumny=symulacja 0..n_sims-1.
    """
    daily_rets = equity.pct_change().dropna().values
    n_days = years * trading_days
    start_val = equity.iloc[-1]

    rng = np.random.default_rng(42)
    sims = np.empty((n_days + 1, n_sims))
    sims[0] = start_val

    for t in range(1, n_days + 1):
        sampled = rng.choice(daily_rets, size=n_sims)
        sims[t] = sims[t - 1] * (1 + sampled)

    return pd.DataFrame(sims, columns=range(n_sims))


def calc_ema(prices: pd.Series, spans=(20, 50, 200)) -> pd.DataFrame:
    """EMA dla zadanych okien. Zwraca DataFrame z kolumnami EMA_20, EMA_50, itd."""
    result = pd.DataFrame(index=prices.index)
    for s in spans:
        result[f"EMA_{s}"] = prices.ewm(span=s, adjust=False).mean()
    return result


def calc_macd(prices: pd.Series, fast=12, slow=26, signal=9) -> pd.DataFrame:
    """MACD: linia MACD, linia Signal, Histogram."""
    ema_fast = prices.ewm(span=fast, adjust=False).mean()
    ema_slow = prices.ewm(span=slow, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    histogram = macd_line - signal_line
    return pd.DataFrame({"MACD": macd_line, "Signal": signal_line, "Histogram": histogram})


def calc_rsi(prices: pd.Series, period=14) -> pd.Series:
    """Klasyczny RSI Wildera (ewm z com=period-1). Wartosci 0-100."""
    delta = prices.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=period - 1, min_periods=period).mean()
    avg_loss = loss.ewm(com=period - 1, min_periods=period).mean()
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    return rsi


def calc_bollinger(prices: pd.Series, period=20, std_dev=2) -> pd.DataFrame:
    """Bollinger Bands: Middle (SMA), Upper, Lower."""
    middle = prices.rolling(window=period).mean()
    std = prices.rolling(window=period).std()
    upper = middle + std_dev * std
    lower = middle - std_dev * std
    return pd.DataFrame({"Middle": middle, "Upper": upper, "Lower": lower})


def relative_strength(asset: pd.Series, benchmark: pd.Series,
                      sma_windows: tuple = (50, 200)) -> pd.DataFrame:
    """Oblicza Relative Strength (asset/benchmark) + SMA linii RS.

    Returns DataFrame z kolumnami: RS, RS_SMA_50, RS_SMA_200 (znormalizowane do 100).
    """
    common = asset.dropna().index.intersection(benchmark.dropna().index)
    if len(common) < 20:
        return pd.DataFrame()

    a = asset.loc[common]
    b = benchmark.loc[common]
    rs = (a / b)
    rs = rs / rs.iloc[0] * 100  # normalizacja do bazy 100

    result = pd.DataFrame({"RS": rs}, index=common)
    for w in sma_windows:
        if len(rs) > w:
            result[f"RS_SMA_{w}"] = rs.rolling(window=w, min_periods=1).mean()
    return result


def correlation_matrix(prices: pd.DataFrame, period: int = 252) -> pd.DataFrame:
    """Macierz korelacji zwrotow dziennych za ostatnie `period` dni."""
    recent = prices.tail(period)
    returns = recent.pct_change().dropna()
    return returns.corr()


def calc_stats(equity: pd.Series, trading_days: int = 252,
               rf_decimal: float = 0.0) -> dict:
    """Oblicza statystyki backtestu: CAGR, calkowity zwrot, max DD, Sharpe, Sortino, Calmar.

    Args:
        equity: Series z wartoscia portfela
        trading_days: dni handlowe/rok (252 akcje, 365 krypto)
        rf_decimal: roczna stopa wolna od ryzyka jako ulamek (np. 0.045)
    """
    years = len(equity) / trading_days
    total_ret = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1 if years > 0 else 0
    running_max = equity.cummax()
    dd = (equity - running_max) / running_max
    max_dd = dd.min()
    dr = equity.pct_change().dropna()
    excess = dr - rf_decimal / trading_days
    std = excess.std(ddof=0)
    sharpe = excess.mean() / std * np.sqrt(trading_days) if std > 0 else 0
    downside = excess[excess < 0]
    dstd = downside.std(ddof=0) if len(downside) > 1 else 0
    sortino = excess.mean() / dstd * np.sqrt(trading_days) if dstd > 0 else 0
    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0
    return {
        "CAGR": cagr,
        "Calkowity zwrot": total_ret,
        "Max Drawdown": max_dd,
        "Sharpe": sharpe,
        "Sortino": sortino,
        "Calmar": calmar,
    }


def trade_stats(signals_log: list, equity: pd.Series) -> dict:
    """Statystyki per transakcja (segment miedzy zmianami sygnalu).

    Liczy zwrot kazdego segmentu od daty wejscia do daty zmiany na nastepny
    sygnal (ostatni segment konczy sie na ostatniej dacie equity). Pozwala na
    sensowny "win rate" per sygnal — zwyklym Sharpe dla dni nie daje sie
    wyliczyc czy strategia generuje dobre czy zle decyzje.

    Args:
        signals_log: lista (date, signal) z zmianami sygnalu (date wejscia)
        equity: Series equity curve

    Returns:
        dict: Win Rate (0-1), Profit Factor, Avg Trade (ulamek), Trades (int)
    """
    if not signals_log or len(equity) < 2:
        return {"Win Rate": 0.0, "Profit Factor": 0.0, "Avg Trade": 0.0, "Trades": 0}

    change_dates = [s[0] for s in signals_log]
    change_dates.append(equity.index[-1])
    returns = []
    for i in range(len(change_dates) - 1):
        start = change_dates[i]
        end = change_dates[i + 1]
        eq_slice = equity.loc[start:end]
        if len(eq_slice) < 2:
            continue
        start_val = eq_slice.iloc[0]
        end_val = eq_slice.iloc[-1]
        if start_val > 0:
            returns.append(end_val / start_val - 1)

    if not returns:
        return {"Win Rate": 0.0, "Profit Factor": 0.0, "Avg Trade": 0.0, "Trades": 0}

    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    win_rate = len(wins) / len(returns)
    sum_wins = sum(wins) if wins else 0.0
    sum_losses = abs(sum(losses)) if losses else 0.0
    if sum_losses > 0:
        profit_factor = sum_wins / sum_losses
    else:
        profit_factor = float("inf") if sum_wins > 0 else 0.0
    avg_trade = sum(returns) / len(returns)
    return {
        "Win Rate": win_rate,
        "Profit Factor": profit_factor,
        "Avg Trade": avg_trade,
        "Trades": len(returns),
    }


def backtest_rotation(prices: pd.DataFrame, top_n: int = 3,
                       lookback: int = 273, rebalance_freq: int = 21,
                       start_capital: float = 10000,
                       trading_days: int = 252,
                       benchmarks: dict[str, str | list[str]] | None = None,
                       score_func=None,
                       rank_based: bool = False,
                       rank_weights: dict | None = None,
                       anti_1m: bool = True,
                       transaction_cost: float = 0.0,
                       tax_belka: float = 0.0,
                       breadth_threshold: float | None = None,
                       breadth_sma_window: int = 200) -> dict | None:
    """Backtest rotacji momentum — wspolna logika dla S&P 500, GPW, krypto.

    Args:
        prices: DataFrame z cenami (kolumny = tickery)
        top_n: ile spolek trzymac w portfelu
        lookback: okno lookback w dniach
        rebalance_freq: czestotliwosc rebalansu (dni)
        start_capital: kapital poczatkowy
        trading_days: dni handlowe/rok
        benchmarks: dict z benchmarkami, np. {"SPY B&H": "SPY", "EW B&H": list_of_tickers}
        score_func: funkcja do obliczania wyniku (default: composite_score).
            Ignorowana gdy rank_based=True.
        rank_based: jesli True, uzyj rank_based_score() (percentyle per okres + 1M
            flip jako anti-signal). Bardziej odporny na outliery i skew — preferowany
            dla rotacji w heterogenicznym universe (akcje GPW, krypto)
        rank_weights: wagi dla rank scoringu (default: 12M=0.40, 6M=0.30, 3M=0.20, 1M=0.10)
        anti_1m: czy odwracac rank 1M (default True, uzywane gdy rank_based=True)
        transaction_cost: koszt roundtrip przy pelnym obrocie (np. 0.001 = 0.1%).
            Skalowane turnoverem (frakcja tickerow wymienionych w rebalansie).
            Default 0.0 (backwards compat).
        tax_belka: stawka Belki na realizowanych zyskach segmentu (np. 0.19 = 19%).
            Skalowane turnoverem — tylko czesc portfela jest "sprzedawana" przy
            rotacji. Default 0.0 (backwards compat).
        breadth_threshold: jesli ustawione (0-1), w rebalansie sprawdza jaka frakcja
            tickerow w universe jest powyzej SMA(breadth_sma_window). Gdy < threshold
            → przechodzi do cash (zerowy zwrot). Filtr regime. Default None = wylaczone.
        breadth_sma_window: okno SMA do sprawdzania breadth (default 200 dni)

    Returns:
        dict z equity curves (dict[str, pd.Series]) i stats (dict)
    """
    if score_func is None:
        score_func = composite_score

    available_cols = [c for c in prices.columns if prices[c].dropna().shape[0] > lookback]
    if len(available_cols) < top_n:
        return None

    bt_clean = prices[available_cols].dropna(how="all")
    if len(bt_clean) < lookback + 10:
        return None

    daily_rets = bt_clean.pct_change()
    dates = bt_clean.index[lookback:]
    mom_equity = [start_capital]
    current_holdings = []
    previous_holdings: list[str] = []
    segment_start_eq = start_capital

    # Precompute breadth (% tickers above SMA) for regime filter
    breadth_series: pd.Series | None = None
    if breadth_threshold is not None:
        sma_all = bt_clean.rolling(breadth_sma_window,
                                    min_periods=max(50, breadth_sma_window // 4)).mean()
        above = (bt_clean > sma_all).astype(float)
        breadth_series = above.sum(axis=1) / bt_clean.notna().sum(axis=1)

    for i, date in enumerate(dates):
        if i % rebalance_freq == 0:
            idx = bt_clean.index.get_loc(date)
            if idx >= lookback:
                # Breadth check — defensywnie cash gdy rynek ma zly breadth
                if breadth_series is not None:
                    br = breadth_series.iloc[idx]
                    if pd.notna(br) and br < breadth_threshold:
                        # Realize outstanding gains/costs, pojdz do cash
                        if previous_holdings:
                            turnover = 1.0  # pelne wyjscie
                            current_eq = mom_equity[-1]
                            if tax_belka > 0:
                                seg_gain = current_eq - segment_start_eq
                                if seg_gain > 0:
                                    current_eq -= tax_belka * seg_gain
                            if transaction_cost > 0:
                                current_eq *= (1 - transaction_cost * turnover)
                            mom_equity[-1] = current_eq
                            segment_start_eq = current_eq
                        current_holdings = []
                        previous_holdings = []
                        # przejdz do nastepnego dnia (no reallocation)
                        if date in daily_rets.index:
                            mom_equity.append(mom_equity[-1])
                        else:
                            mom_equity.append(mom_equity[-1])
                        continue
                window_prices = bt_clean.iloc[idx - lookback:idx + 1]
                rets_now = latest_returns(window_prices)
                if rank_based:
                    rets_now["score"] = rank_based_score(rets_now, rank_weights, anti_1m)
                else:
                    rets_now["score"] = rets_now.apply(score_func, axis=1)
                rets_now = rets_now.dropna(subset=["score"])
                if len(rets_now) >= top_n:
                    new_holdings = rets_now.nlargest(top_n, "score").index.tolist()
                    if previous_holdings:
                        changed = len(set(previous_holdings) - set(new_holdings))
                        turnover = changed / top_n
                    else:
                        turnover = 0.0
                    if turnover > 0 and (transaction_cost > 0 or tax_belka > 0):
                        current_eq = mom_equity[-1]
                        if tax_belka > 0:
                            seg_gain = current_eq - segment_start_eq
                            if seg_gain > 0:
                                current_eq -= tax_belka * seg_gain * turnover
                        if transaction_cost > 0:
                            current_eq *= (1 - transaction_cost * turnover)
                        mom_equity[-1] = current_eq
                        segment_start_eq = current_eq
                    current_holdings = new_holdings
                    previous_holdings = new_holdings

        if current_holdings and date in daily_rets.index:
            port_ret = daily_rets.loc[date, current_holdings].mean()
            if pd.notna(port_ret):
                mom_equity.append(mom_equity[-1] * (1 + port_ret))
            else:
                mom_equity.append(mom_equity[-1])
        else:
            mom_equity.append(mom_equity[-1])

    mom_equity = mom_equity[1:]
    eq_mom = pd.Series(mom_equity, index=dates, name=f"Momentum Top {top_n}")

    # Benchmarki
    equity_curves = {f"Momentum Top {top_n}": eq_mom}

    if benchmarks:
        for bm_name, bm_spec in benchmarks.items():
            bm_eq = [start_capital]
            if isinstance(bm_spec, str):
                # Pojedynczy ticker benchmark
                if bm_spec in prices.columns:
                    bm_rets = prices[bm_spec].pct_change()
                    for date in dates:
                        if date in bm_rets.index and pd.notna(bm_rets.loc[date]):
                            bm_eq.append(bm_eq[-1] * (1 + bm_rets.loc[date]))
                        else:
                            bm_eq.append(bm_eq[-1])
                else:
                    bm_eq.extend([start_capital] * len(dates))
            elif isinstance(bm_spec, list):
                # Equal-weight basket benchmark
                bm_cols = [c for c in bm_spec if c in daily_rets.columns]
                for date in dates:
                    if date in daily_rets.index and bm_cols:
                        bm_ret = daily_rets.loc[date, bm_cols].mean()
                        if pd.notna(bm_ret):
                            bm_eq.append(bm_eq[-1] * (1 + bm_ret))
                        else:
                            bm_eq.append(bm_eq[-1])
                    else:
                        bm_eq.append(bm_eq[-1])

            bm_eq = bm_eq[1:]
            equity_curves[bm_name] = pd.Series(bm_eq, index=dates, name=bm_name)

    # Stats
    rf_decimal = 0.0  # domyslnie bez rf, strona podaje rf osobno
    stats = {}
    for name, eq in equity_curves.items():
        stats[name] = calc_stats(eq, trading_days, rf_decimal)

    return {"equity_curves": equity_curves, "stats": stats}


def walk_forward_gem(prices: pd.DataFrame, rf: float,
                      is_years: float = 5.0,
                      oos_years: float = 1.0,
                      step_years: float = 1.0,
                      trading_days: int = 252,
                      param_grid: list[dict] | None = None,
                      select_metric: str = "Sharpe") -> dict | None:
    """Walk-forward validation dla backtest_gem.

    Kazda iteracja: na IS-window testuje siatke parametrow, wybiera najlepszy
    (metric = Sharpe/Calmar/CAGR), ocenia go na OOS-window. Folds roll forward
    o `step_years`. Aggregat OOS: chain equity curves (normalizacja per-fold
    do 1, potem mnozenie).

    Args:
        prices: DataFrame cen (wymagane: QQQ, VEA, EEM, ACWI, AGG)
        rf: roczna stopa wolna w %
        is_years: dlugosc in-sample window (default 5 lat = ~1260 dni)
        oos_years: dlugosc out-of-sample window (default 1 rok = 252 dni)
        step_years: krok rolowania (default 1 rok)
        trading_days: dni handlowe/rok (252 dla akcji, 365 krypto)
        param_grid: lista dict z parametrami dla backtest_gem (bez prices/rf).
            Default: 6 kombinacji trend_filter × vol_target.
        select_metric: "Sharpe", "Calmar" lub "CAGR" — kryterium wyboru na IS

    Returns:
        dict z:
          folds: lista dict (is_start, is_end, oos_start, oos_end, best_params,
                 oos_stats, is_stats)
          oos_chain: pd.Series skumulowana krzywa kapitalu OOS (start=1)
          oos_summary: dict statystyk agregowanych z oos_chain
          param_hits: dict {str(params): count} ile razy dany zestaw wygral
    """
    if param_grid is None:
        param_grid = [
            {"trend_filter": False, "vol_target": None},
            {"trend_filter": True,  "vol_target": None},
            {"trend_filter": False, "vol_target": 0.12},
            {"trend_filter": True,  "vol_target": 0.12},
            {"trend_filter": False, "vol_target": 0.18},
            {"trend_filter": True,  "vol_target": 0.18},
        ]

    required = ["QQQ", "VEA", "EEM", "ACWI", "AGG"]
    for t in required:
        if t not in prices.columns:
            return None
    prices_clean = prices[required].dropna()
    if len(prices_clean) < 252 + int(is_years * trading_days) + int(oos_years * trading_days):
        return None

    is_days = int(is_years * trading_days)
    oos_days = int(oos_years * trading_days)
    step_days = int(step_years * trading_days)
    lookback = 252
    rf_decimal = rf / 100.0

    folds = []
    param_hits: dict = {}

    # First IS window ends at lookback + is_days
    cursor = lookback + is_days
    while cursor + oos_days <= len(prices_clean):
        is_end_idx = cursor
        oos_end_idx = cursor + oos_days
        is_start_idx = max(0, is_end_idx - is_days)
        is_start = prices_clean.index[is_start_idx]
        is_end = prices_clean.index[is_end_idx - 1]
        oos_start = prices_clean.index[is_end_idx]
        oos_end = prices_clean.index[oos_end_idx - 1]

        # IS evaluation: run each param combo on prices up to is_end
        is_prices = prices_clean.iloc[:is_end_idx]
        best = None
        for params in param_grid:
            kwargs = {"vol_target": None, "trend_filter": False}
            kwargs.update(params)
            try:
                res_is = backtest_gem(is_prices, rf, **kwargs)
            except Exception:
                continue
            if res_is is None:
                continue
            s = res_is["stats"].get("GEM", {})
            metric_val = s.get(select_metric)
            if metric_val is None or pd.isna(metric_val):
                continue
            if best is None or metric_val > best[1]:
                best = (params, metric_val, s)

        if best is None:
            cursor += step_days
            continue
        best_params, _, is_stats = best

        # OOS: run with best params on full history up to oos_end, slice OOS tail
        full_prices = prices_clean.iloc[:oos_end_idx]
        kwargs = {"vol_target": None, "trend_filter": False}
        kwargs.update(best_params)
        try:
            res_full = backtest_gem(full_prices, rf, **kwargs)
        except Exception:
            cursor += step_days
            continue
        eq_full = res_full["equity_gem"]
        oos_mask = (eq_full.index >= oos_start) & (eq_full.index <= oos_end)
        oos_eq = eq_full[oos_mask]
        if len(oos_eq) < 10:
            cursor += step_days
            continue
        oos_eq_norm = oos_eq / oos_eq.iloc[0]
        oos_stats = calc_stats(oos_eq_norm, trading_days, rf_decimal)

        key = str(best_params)
        param_hits[key] = param_hits.get(key, 0) + 1

        folds.append({
            "is_start": is_start,
            "is_end": is_end,
            "oos_start": oos_start,
            "oos_end": oos_end,
            "best_params": best_params,
            "is_stats": is_stats,
            "oos_stats": oos_stats,
            "oos_eq_norm": oos_eq_norm,
        })

        cursor += step_days

    if not folds:
        return None

    # Chain OOS equity
    chained_parts = []
    running = 1.0
    for f in folds:
        seg = f["oos_eq_norm"] * running
        chained_parts.append(seg)
        running = float(seg.iloc[-1])
    oos_chain = pd.concat(chained_parts)
    oos_chain = oos_chain[~oos_chain.index.duplicated(keep="last")]
    oos_summary = calc_stats(oos_chain, trading_days, rf_decimal)

    # Benchmark: QQQ B&H across the same OOS span
    span_start = folds[0]["oos_start"]
    span_end = folds[-1]["oos_end"]
    qqq_slice = prices_clean["QQQ"].loc[span_start:span_end]
    if len(qqq_slice) > 10:
        qqq_norm = qqq_slice / qqq_slice.iloc[0]
        qqq_summary = calc_stats(qqq_norm, trading_days, rf_decimal)
    else:
        qqq_norm = None
        qqq_summary = None

    return {
        "folds": folds,
        "oos_chain": oos_chain,
        "oos_summary": oos_summary,
        "qqq_oos_chain": qqq_norm,
        "qqq_oos_summary": qqq_summary,
        "param_hits": param_hits,
    }


def strategy_correlations(prices: pd.DataFrame, rf: float,
                          window: int = 63) -> pd.DataFrame | None:
    """Rolling korelacja miedzy equity curves 3 strategii: GEM, SMA200, TQQQ+Mom.

    Args:
        prices: DataFrame z cenami (musi zawierac QQQ, VEA, EEM, ACWI, AGG)
        rf: roczna stopa wolna od ryzyka w %
        window: okno rolling korelacji w dniach

    Returns:
        DataFrame z kolumnami: "GEM vs SMA200", "GEM vs TQQQ+Mom", "SMA200 vs TQQQ+Mom"
        lub None jesli brak danych.
    """
    bt_gem = backtest_gem(prices, rf)
    bt_sma = backtest_sma200(prices, rf)
    bt_tqqq = backtest_tqqq_mom(prices, rf)

    if bt_gem is None or bt_sma is None or bt_tqqq is None:
        return None

    eq_gem = bt_gem["equity_gem"]
    eq_sma = bt_sma["equity_sma"]
    eq_tqqq = bt_tqqq["equity_tqqq_mom"]

    # Wspolny indeks
    common_idx = eq_gem.index.intersection(eq_sma.index).intersection(eq_tqqq.index)
    if len(common_idx) < window + 10:
        return None

    rets = pd.DataFrame({
        "GEM": eq_gem.loc[common_idx].pct_change(),
        "SMA200": eq_sma.loc[common_idx].pct_change(),
        "TQQQ+Mom": eq_tqqq.loc[common_idx].pct_change(),
    }).dropna()

    if len(rets) < window + 1:
        return None

    corr_df = pd.DataFrame(index=rets.index)
    corr_df["GEM vs SMA200"] = rets["GEM"].rolling(window).corr(rets["SMA200"])
    corr_df["GEM vs TQQQ+Mom"] = rets["GEM"].rolling(window).corr(rets["TQQQ+Mom"])
    corr_df["SMA200 vs TQQQ+Mom"] = rets["SMA200"].rolling(window).corr(rets["TQQQ+Mom"])

    return corr_df.dropna()
