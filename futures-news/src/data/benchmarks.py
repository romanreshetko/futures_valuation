from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import pandas as pd
import requests
import yaml

CBR = "https://www.cbr.ru/scripts/XML_dynamic.asp"
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"


def yahoo_daily(tickers: dict[str, str], start: str) -> pd.DataFrame:
    import yfinance as yf
    frames = []
    for inst, t in tickers.items():
        df = yf.download(t, start=start, interval="1d", auto_adjust=False, progress=False)
        df.columns = [c[0] if isinstance(c, tuple) else c for c in df.columns]
        df = df.reset_index().rename(columns=str.lower)
        df["instrument"], df["ticker"] = inst, t
        frames.append(df[["instrument", "ticker", "date", "open", "high", "low", "close", "volume"]])
    return pd.concat(frames, ignore_index=True)


def cbr_rates(codes: dict[str, str], start: str, end: date) -> pd.DataFrame:
    rows = []
    for cur, code in codes.items():
        params = {"date_req1": pd.Timestamp(start).strftime("%d/%m/%Y"),
                  "date_req2": end.strftime("%d/%m/%Y"), "VAL_NM_RQ": code}
        root = ET.fromstring(requests.get(CBR, params=params, timeout=30).content)
        for rec in root.findall("Record"):
            nominal = float(rec.findtext("Nominal").replace(",", "."))
            value = float(rec.findtext("Value").replace(",", "."))
            rows.append({"currency": cur, "date": pd.to_datetime(rec.get("Date"), dayfirst=True),
                         "rate": value / nominal})
    return pd.DataFrame(rows)


def main(cfg_path: str) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    out = BASE_DIR / cfg["paths"]["raw"] / "benchmarks"
    out.mkdir(parents=True, exist_ok=True)
    start = cfg["period"]["start"]
    yahoo_daily(cfg["benchmarks"]["yahoo"], start).to_parquet(out / "yahoo_daily.parquet", index=False)
    cbr_rates(cfg["benchmarks"]["cbr_currency_codes"], start, date.today()).to_parquet(out / "cbr_rates.parquet", index=False)
    print("бенчмарки сохранены в", out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    main(ap.parse_args().config)
