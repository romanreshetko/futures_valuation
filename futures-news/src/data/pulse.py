from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pandas as pd
import requests

import sys
from pathlib import Path as _P
import yaml
import urllib3
import re

HOSTS = ["https://www.tbank.ru", "https://www.tinkoff.ru"]
PATH = "/api/invest-gw/social/v1/post/instrument/{ticker}"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) research-script", "Accept": "application/json"}
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"


def _g(d, *path, default=None):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return default
        d = d[k]
    return d


def _first(*vals):
    return next((v for v in vals if v not in (None, "", [])), None)


def parse_post(p: dict, ticker: str, instrument: str) -> dict:
    content = p.get("content") if isinstance(p.get("content"), dict) else {}
    text = _first(content.get("text"), p.get("text"), p.get("content") if isinstance(p.get("content"), str) else None) or ""
    text = re.sub(r"\{(\$[A-Z0-9_.]+)\}", r"\1", text)
    mentioned = _first(content.get("instruments"), p.get("instruments")) or []
    reactions = _first(_g(p, "reactions", "totalCount"), p.get("likesCount"))
    return {
        "id": f"pulse:{p.get('id')}",
        "source": "pulse",
        "channel": _first(_g(p, "owner", "nickname"), p.get("nickname")),
        "published_at_utc": pd.to_datetime(_first(p.get("inserted"), p.get("createdAt")), utc=True),
        "text": text.strip(),
        "reactions": reactions,
        "comments": _first(p.get("commentsCount"), _g(p, "comments", "count")),
        "mentioned_tickers": ",".join(sorted({i.get("ticker") for i in mentioned if isinstance(i, dict) and i.get("ticker")})),
        "ticker": ticker,
        "instrument_hint": instrument,
    }


class Pulse:
    def __init__(self, sleep: float = 1.0, retries: int = 5, verify_ssl: bool = True):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        if not verify_ssl:
            self.s.verify = False
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self.sleep, self.retries, self.host = sleep, retries, None

    def page(self, ticker: str, cursor, limit: int) -> dict:
        params = {"limit": limit, "appName": "invest", "platform": "web", **({"cursor": cursor} if cursor else {})}
        hosts = [self.host] if self.host else HOSTS
        last_err = None
        for host in hosts:
            for attempt in range(self.retries):
                try:
                    r = self.s.get(host + PATH.format(ticker=ticker), params=params, timeout=30)
                    if r.status_code == 429:
                        time.sleep(15 * (attempt + 1)); continue
                    if r.status_code == 404:
                        return {"payload": {"items": [], "nextCursor": None}}
                    r.raise_for_status()
                    self.host = host
                    time.sleep(self.sleep)
                    return r.json()
                except requests.exceptions.SSLError as e:
                    last_err = e
                    break 
                except (requests.RequestException, ValueError) as e:
                    last_err = e
                    time.sleep(3 * (attempt + 1))
        if isinstance(last_err, requests.exceptions.SSLError):
            raise RuntimeError("Ошибка проверки сертификата HTTPS."
                               f"Детали: {last_err}")
        raise RuntimeError(f"Пульс недоступен для {ticker}: {last_err}")


def fetch_ticker(api: Pulse, ticker: str, instrument: str, since: pd.Timestamp, out: Path,
                 limit: int = 30, debug: bool = False) -> pd.DataFrame:
    old = pd.read_parquet(out) if out.exists() else None
    known = set(old["id"]) if old is not None else set()
    rows, cursor, pages = [], None, 0
    while True:
        js = api.page(ticker, cursor, limit)
        if debug and pages == 0:
            dbg = out.with_suffix(".sample.json")
            dbg.write_text(json.dumps(js, ensure_ascii=False, indent=2)[:200_000], encoding="utf-8")
            print(f"  сырой ответ сохранён в {dbg}")
        items = _g(js, "payload", "items") or js.get("items") or []
        posts = [parse_post(p, ticker, instrument) for p in items]
        pages += 1
        fresh = [p for p in posts if p["id"] not in known]
        rows += [p for p in fresh if p["published_at_utc"] >= since]
        cursor = _first(_g(js, "payload", "nextCursor"), js.get("nextCursor"))
        has_next = _g(js, "payload", "hasNext", default=True)
        oldest = min((p["published_at_utc"] for p in posts), default=None)
        if (not posts or cursor is None or not has_next
                or (oldest is not None and oldest < since) or (known and len(fresh) < len(posts))):
            break
    new = pd.DataFrame(rows)
    df = new if old is None else pd.concat([old, new], ignore_index=True)
    if not df.empty:
        df = df.drop_duplicates("id").sort_values("published_at_utc").reset_index(drop=True)
        df.to_parquet(out, index=False)
    print(f"{instrument}/{ticker}: +{len(new)} новых, всего {len(df)} ({pages} стр.)")
    return df


def resolve_tickers(cfg: dict) -> dict[str, list[str]]:
    pc = cfg["pulse"]
    tickers = pc.get("tickers", "auto")
    extra = pc.get("extra_tickers") or {}
    if tickers == "auto":
        cpath = BASE_DIR / cfg["paths"]["raw"] / "prices" / "contracts.parquet"
        if not cpath.exists():
            raise SystemExit("Нет contracts.parquet — сначала запустите python -m src.data.moex")
        c = pd.read_parquet(cpath)
        c["expiry"] = pd.to_datetime(c["expiry"])
        today = pd.Timestamp.today().normalize()
        tickers = {a: [g.loc[g["expiry"] >= today].sort_values("expiry")["secid"].iloc[0]
                       if (g["expiry"] >= today).any() else g.sort_values("expiry")["secid"].iloc[-1]]
                   for a, g in c.groupby("asset")}
    return {k: list(tickers.get(k, [])) + list(extra.get(k, [])) for k in set(tickers) | set(extra)}


def main(cfg_path: str, only: list[str] | None, debug: bool) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    pc = cfg["pulse"]
    out = BASE_DIR / cfg["paths"]["raw"] / "pulse"
    out.mkdir(parents=True, exist_ok=True)
    since = pd.Timestamp(cfg["period"]["start"], tz="UTC")
    api = Pulse(sleep=pc.get("sleep_sec", 1.0), verify_ssl=pc.get("verify_ssl", True))
    resolved = resolve_tickers(cfg)
    print("тикеры:", resolved)
    if not any(resolved.values()):
        raise SystemExit("Список тикеров пуст — проверьте contracts.parquet или задайте pulse.tickers в конфиге")
    for instrument, tickers in resolve_tickers(cfg).items():
        for t in tickers:
            if only and t not in only:
                continue
            try:
                fetch_ticker(api, t, instrument, since, out / f"{t}.parquet", pc.get("page_limit", 30), debug)
            except Exception as e:
                print(f"{t}: ошибка {type(e).__name__}: {e}")
    if only:
        for t in set(only) - {x for v in resolve_tickers(cfg).values() for x in v}:
            fetch_ticker(api, t, "", since, out / f"{t}.parquet", pc.get("page_limit", 30), debug)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--tickers", nargs="*", help="собрать только эти тикеры")
    ap.add_argument("--debug", action="store_true", help="сохранить сырой JSON первой страницы")
    a = ap.parse_args()
    main(a.config, a.tickers, a.debug)
