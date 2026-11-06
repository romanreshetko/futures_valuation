from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup

import sys
from pathlib import Path as _P

import yaml

BASE = "https://t.me/s/{channel}"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) research-script",
           "Accept-Language": "ru,en;q=0.8"}
SAVE_EVERY = 25
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"


def parse_count(s: str | None) -> int | None:
    if not s:
        return None
    s = s.strip().replace(",", ".").upper()
    m = re.match(r"^([\d.]+)\s*([KM]?)$", s)
    if not m:
        return None
    mult = {"": 1, "K": 1_000, "M": 1_000_000}[m.group(2)]
    return int(round(float(m.group(1)) * mult))


def parse_page(html: str, channel: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for msg in soup.select("div.tgme_widget_message[data-post]"):
        post = msg["data-post"]
        try:
            msg_id = int(post.rsplit("/", 1)[1])
        except (IndexError, ValueError):
            continue
        t = msg.select_one("a.tgme_widget_message_date time[datetime]") or msg.select_one("time[datetime]")
        if t is None:
            continue
        text_el = msg.select_one("div.tgme_widget_message_text")
        if text_el is not None:
            for br in text_el.find_all("br"):
                br.replace_with("\n")
            text = text_el.get_text().strip()
        else:
            text = ""
        reactions = None
        reac = msg.select("span.tgme_reaction")
        if reac:
            counts = [re.search(r"([\d.,]+\s*[KM]?)\s*$", r.get_text(strip=True), re.I) for r in reac]
            reactions = sum(parse_count(m.group(1)) or 0 for m in counts if m)
        views_el = msg.select_one("span.tgme_widget_message_views")
        rows.append({
            "id": f"tg:{channel}:{msg_id}",
            "source": "telegram",
            "channel": channel,
            "msg_id": msg_id,
            "published_at_utc": pd.to_datetime(t["datetime"], utc=True),
            "text": text,
            "views": parse_count(views_el.get_text()) if views_el else None,
            "forwards": None,
            "reactions": reactions,
            "is_forward": msg.select_one(".tgme_widget_message_forwarded_from") is not None,
            "has_media": msg.select_one(".tgme_widget_message_photo_wrap, .tgme_widget_message_video_player, "
                                        ".tgme_widget_message_document") is not None,
        })
    return rows


class Fetcher:
    def __init__(self, sleep: float = 0.8, retries: int = 5):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        self.sleep, self.retries = sleep, retries

    def get(self, channel: str, before: int | None) -> str:
        params = {"before": before} if before else None
        for attempt in range(self.retries):
            try:
                r = self.s.get(BASE.format(channel=channel), params=params, timeout=30)
                if r.status_code == 429:
                    wait = int(r.headers.get("Retry-After", 30 * (attempt + 1)))
                    print(f"    429, ждём {wait} с")
                    time.sleep(wait)
                    continue
                r.raise_for_status()
                time.sleep(self.sleep)
                return r.text
            except requests.RequestException as e:
                if attempt == self.retries - 1:
                    raise
                print(f"    {type(e).__name__}, повтор через {5 * (attempt + 1)} с")
                time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"не удалось скачать {channel} before={before}")


def _save(old: pd.DataFrame | None, rows: list[dict], out: Path) -> pd.DataFrame:
    new = pd.DataFrame(rows)
    df = new if old is None else pd.concat([old, new], ignore_index=True)
    df = df.drop_duplicates("id").sort_values("msg_id").reset_index(drop=True)
    df.to_parquet(out, index=False)
    return df


def dump_channel(fetcher: Fetcher, channel: str, since: pd.Timestamp, out: Path,
                 max_pages: int | None = None) -> pd.DataFrame | None:
    old = pd.read_parquet(out) if out.exists() else None
    known = set(old["msg_id"]) if old is not None else set()
    oldest_known = int(old["msg_id"].min()) if old is not None else None
    history_done = old is not None and old["published_at_utc"].min() <= since

    before, rows, pages, jumped = None, [], 0, False
    while True:
        page = parse_page(fetcher.get(channel, before), channel)
        pages += 1
        if not page:
            if pages == 1 and old is None:
                print(f"{channel}: постов нет — канал закрыт, без превью или неверное имя")
            break
        fresh = [p for p in page if p["msg_id"] not in known]
        rows.extend(p for p in fresh if p["published_at_utc"] >= since)
        min_id = min(p["msg_id"] for p in page)
        min_date = min(p["published_at_utc"] for p in page)

        if min_date < since:
            break
        if not fresh and known:
            if history_done or jumped or oldest_known is None:
                break
            before, jumped = oldest_known, True 
            continue
        if before is not None and min_id >= before:
            break
        before = min_id
        if pages % SAVE_EVERY == 0 and rows:
            old = _save(old, rows, out)
            known |= {r["msg_id"] for r in rows}
            rows = []
            print(f"  {channel}: {len(old)} постов, дошли до {old['published_at_utc'].min():%Y-%m-%d}")
        if max_pages and pages >= max_pages:
            break
    if rows:
        old = _save(old, rows, out)
    if old is not None:
        print(f"{channel}: всего {len(old)} постов, "
              f"{old['published_at_utc'].min():%Y-%m-%d} — {old['published_at_utc'].max():%Y-%m-%d}")
    return old


def main(cfg_path: str, channels: list[str] | None, sleep: float) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    tg = cfg["telegram"]
    out_dir = BASE_DIR / cfg["paths"]["raw"] / "telegram"
    out_dir.mkdir(parents=True, exist_ok=True)
    since = pd.Timestamp(tg["since"], tz="UTC")
    fetcher = Fetcher(sleep=sleep)
    for ch in channels or tg["channels"]:
        try:
            dump_channel(fetcher, ch, since, out_dir / f"{ch}.parquet")
        except Exception as e:
            print(f"{ch}: ошибка {type(e).__name__}: {e} — перезапустите, сбор продолжится")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--channels", nargs="*", help="переопределить список каналов из конфига")
    ap.add_argument("--sleep", type=float, default=1.5, help="пауза между запросами, с")
    a = ap.parse_args()
    main(a.config, a.channels, a.sleep)
