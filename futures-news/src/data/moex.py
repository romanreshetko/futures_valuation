from __future__ import annotations

import argparse
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests
import yaml

ISS = "https://iss.moex.com/iss"
MONTH_CODES = "FGHJKMNQUVXZ"
EXPIRY_FIELDS = ("LSTTRADE", "LASTTRADEDATE", "LSTDELDATE")
PAGE = 500 
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"

_session = requests.Session()


def iss_get(path: str, params: dict | None = None, retries: int = 4) -> dict:
    params = {"iss.meta": "off", **(params or {})}
    for attempt in range(retries):
        try:
            r = _session.get(f"{ISS}/{path}.json", params=params, timeout=30)
            r.raise_for_status()
            return r.json()
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def _block(js: dict, name: str) -> pd.DataFrame:
    b = js.get(name, {"columns": [], "data": []})
    return pd.DataFrame(b["data"], columns=b["columns"])


def contract_expiry(secid: str) -> date | None:
    desc = _block(iss_get(f"securities/{secid}"), "description")
    if desc.empty:
        return None
    desc = desc.set_index("name")["value"]
    for field in EXPIRY_FIELDS:
        if field in desc.index and desc[field]:
            return pd.to_datetime(desc[field]).date()
    return None


def list_contracts(asset: str, months: list[int], start: date, end: date) -> pd.DataFrame:
    rows = []
    for year in range(start.year, end.year + 2):
        for m in months:
            secid = f"{asset}{MONTH_CODES[m - 1]}{year % 10}"
            exp = contract_expiry(secid)
            if exp is None or abs(exp.year - year) > 1:
                continue
            if exp < start or exp - timedelta(days=400) > end:
                continue
            rows.append({"asset": asset, "secid": secid, "year": year, "month": m, "expiry": exp})
            time.sleep(0.2)
    return pd.DataFrame(rows).sort_values("expiry").reset_index(drop=True)


def fetch_candles(secid: str, start: date, end: date, interval: int = 60) -> pd.DataFrame:
    path = f"engines/futures/markets/forts/securities/{secid}/candles"
    frames, offset = [], 0
    while True:
        js = iss_get(path, {"from": start.isoformat(), "till": end.isoformat(),
                            "interval": interval, "start": offset})
        df = _block(js, "candles")
        if df.empty:
            break
        frames.append(df)
        offset += len(df)
        if len(df) < PAGE:
            break
        time.sleep(0.2)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out["begin"] = pd.to_datetime(out["begin"])
    out["end"] = pd.to_datetime(out["end"])
    out["secid"] = secid
    return out


def main(cfg_path: str) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    start = pd.to_datetime(cfg["period"]["start"]).date()
    end = pd.to_datetime(cfg["period"]["end"]).date() if cfg["period"]["end"] else date.today()
    raw = BASE_DIR / cfg["paths"]["raw"] / "prices"
    lookback = cfg["prices"]["lookback_days"]

    all_contracts = []
    for asset, spec in cfg["instruments"].items():
        contracts = list_contracts(asset, spec["months"], start, end)
        print(f"{asset}: найдено контрактов {len(contracts)}")
        all_contracts.append(contracts)
        (raw / asset).mkdir(parents=True, exist_ok=True)
        for c in contracts.itertuples():
            out = raw / asset / f"{c.secid}.parquet"
            if out.exists():
                continue
            c_start = max(start, c.expiry - timedelta(days=lookback))
            c_end = min(end, c.expiry)
            df = fetch_candles(c.secid, c_start, c_end, cfg["prices"]["hourly_interval"])
            if df.empty:
                print(f"  {c.secid}: свечей нет")
                continue
            df.to_parquet(out, index=False)
            print(f"  {c.secid}: {len(df)} свечей, {df.begin.min():%Y-%m-%d} — {df.begin.max():%Y-%m-%d}")
    pd.concat(all_contracts, ignore_index=True).to_parquet(raw / "contracts.parquet", index=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    main(ap.parse_args().config)
