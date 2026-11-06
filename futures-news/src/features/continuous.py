from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

MSK = "Europe/Moscow"
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"


def load_hourly(raw: Path, asset: str) -> pd.DataFrame:
    files = sorted((raw / asset).glob("*.parquet"))
    if not files:
        raise FileNotFoundError(f"нет свечей в {raw / asset}")
    df = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    df = df.drop_duplicates(["secid", "begin"]).sort_values(["begin", "secid"])
    df["date"] = df["begin"].dt.normalize()
    return df


def choose_active(hourly: pd.DataFrame, contracts: pd.DataFrame, force_days: int,
                  confirm_days: int = 2) -> pd.Series:
    """Для каждого дня — SECID активного контракта.

    Переход по объёму — когда следующий контракт торгуется активнее текущего
    confirm_days дней подряд (защита от случайных всплесков объёма).
    """
    contracts = contracts.sort_values("expiry").reset_index(drop=True)
    expiry = pd.to_datetime(contracts["expiry"])
    secids = contracts["secid"].tolist()
    vol = hourly.pivot_table(index="date", columns="secid", values="volume", aggfunc="sum").fillna(0)

    dates = vol.index
    i = int(np.searchsorted(expiry.values, dates[0].to_datetime64()))  # первый неистёкший
    active, streak = {}, 0
    for d in dates:
        while i < len(secids) - 1 and d >= expiry[i] - pd.Timedelta(days=force_days):
            i += 1
        active[d] = secids[i]
        is_front = i == 0 or expiry[i - 1] < d
        if is_front and i < len(secids) - 1:
            v = lambda s: vol.at[d, s] if s in vol.columns else 0.0
            streak = streak + 1 if v(secids[i + 1]) > v(secids[i]) else 0
            if streak >= confirm_days:
                i, streak = i + 1, 0
    return pd.Series(active, name="active")


def continuous_hourly(hourly: pd.DataFrame, active: pd.Series) -> tuple[pd.DataFrame, pd.DataFrame]:
    h = hourly.merge(active.rename("active"), left_on="date", right_index=True)
    cont = h[h["secid"] == h["active"]].drop(columns="active").sort_values("begin").reset_index(drop=True)
    cont["segment"] = (cont["secid"] != cont["secid"].shift()).cumsum() - 1

    # коэффициенты back-adjustment
    rolls, ratios = [], []
    for seg in range(1, cont["segment"].max() + 1):
        old = cont[cont["segment"] == seg - 1].iloc[-1]
        new_secid = cont.loc[cont["segment"] == seg, "secid"].iloc[0]
        new_px = hourly[(hourly["secid"] == new_secid) & (hourly["begin"] <= old["begin"])]
        if new_px.empty: 
            ratio = 1.0
        else:
            ratio = new_px.iloc[-1]["close"] / old["close"]
        ratios.append(ratio)
        rolls.append({"roll_time": cont.loc[cont["segment"] == seg, "begin"].iloc[0],
                      "from_secid": old["secid"], "to_secid": new_secid,
                      "gap_pct": (ratio - 1) * 100})
    factors = np.append(np.cumprod(np.array(ratios[::-1]))[::-1], 1.0) if ratios else np.array([1.0])
    cont["adj_factor"] = factors[cont["segment"].to_numpy()]
    return cont, pd.DataFrame(rolls)


def to_bars(cont: pd.DataFrame, rule: str, offset: str | None) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last",
           "volume": "sum", "value": "sum", "end": "max", "begin": "count",
           "adj_factor": "last", "secid": "last"}
    kw = {"label": "left", "closed": "left"}
    if offset:
        kw["offset"] = offset
    bars = (cont.set_index("begin", drop=False)
                .groupby("segment")
                .resample(rule, **kw)
                .agg(agg)
                .rename(columns={"begin": "n_hours"}))
    bars = bars[bars["n_hours"] > 0].reset_index().rename(columns={"begin": "bar_start_msk"})
    bars = bars.sort_values("bar_start_msk").reset_index(drop=True)

    for col in ("open", "high", "low", "close"):
        bars[f"{col}_raw"] = bars[col]
        bars[col] = bars[col] * bars["adj_factor"]
    bars["available_at_utc"] = ((bars["end"] + pd.Timedelta(seconds=1))
                                .dt.tz_localize(MSK).dt.tz_convert("UTC"))
    bars["bar_start_utc"] = bars["bar_start_msk"].dt.tz_localize(MSK).dt.tz_convert("UTC")
    bars["log_ret"] = np.log(bars["close"]).diff()
    bars["is_roll"] = bars["segment"].diff().fillna(0).gt(0)
    bars["slot"] = bars["bar_start_msk"].dt.hour
    bars["weekday"] = bars["bar_start_msk"].dt.weekday
    return bars.drop(columns=["end"])


def build_asset(raw: Path, asset: str, contracts: pd.DataFrame, cfg: dict) -> tuple[pd.DataFrame, ...]:
    hourly = load_hourly(raw, asset)
    start = pd.Timestamp(cfg["period"]["start"])
    end = pd.Timestamp(cfg["period"]["end"]) if cfg["period"]["end"] else None
    hourly = hourly[(hourly["begin"] >= start) & ((hourly["begin"] < end) if end is not None else True)]
    c = contracts[contracts["asset"] == asset]
    roll = cfg["prices"]["roll"]
    active = choose_active(hourly, c, roll["force_days_before_expiry"], roll.get("confirm_days", 2))
    cont, rolls = continuous_hourly(hourly, active)
    b = cfg["prices"]["bars"]
    bars4 = to_bars(cont, b["rule"], b["offset"])
    bars1d = to_bars(cont, "1D", None)
    for df in (bars4, bars1d, rolls):
        df.insert(0, "instrument", asset)
    return bars4, bars1d, rolls


def main(cfg_path: str) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    raw = BASE_DIR / cfg["paths"]["raw"] / "prices"
    out = BASE_DIR / cfg["paths"]["processed"]
    out.mkdir(parents=True, exist_ok=True)
    contracts = pd.read_parquet(raw / "contracts.parquet")
    contracts["expiry"] = pd.to_datetime(contracts["expiry"])

    res = [build_asset(raw, a, contracts, cfg) for a in cfg["instruments"]]
    for i, name in enumerate(("bars_4h", "bars_1d", "rolls")):
        df = pd.concat([r[i] for r in res], ignore_index=True)
        df.to_parquet(out / f"{name}.parquet", index=False)
        print(f"{name}: {len(df)} строк")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    main(ap.parse_args().config)
