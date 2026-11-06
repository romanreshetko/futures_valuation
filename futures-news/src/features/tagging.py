from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd
import yaml

import sys
from pathlib import Path as _P

VOCAB = {
    "BR": [r"нефт", r"brent", r"брент", r"\bopec", r"\bопек", r"\bwti\b", r"баррел", r"\burals",
           r"нефтедобыч", r"\beia\b", r"crude", r"\boil\b"],
    "NG": [r"природн\w* газ", r"\bгаз\b", r"\bгаза\b", r"\bгазу\b", r"\bспг\b", r"\blng\b",
           r"henry hub", r"\bttf\b", r"natural gas", r"газпром"],
    "GD": [r"золот", r"\bgold\b", r"xau", r"драгметалл", r"слитк", r"bullion", r"полюс\b"],
}
TICKER = {"BR": r"\$?BR[FGHJKMNQUVXZ]\d", "NG": r"\$?NG[FGHJKMNQUVXZ]\d", "GD": r"\$?GD[FGHJKMNQUVXZ]\d"}
PATTERNS = {k: re.compile("|".join(v + [TICKER[k]]), re.IGNORECASE) for k, v in VOCAB.items()}
BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG = BASE_DIR / "configs" / "config.yaml"


def tag(text: str) -> list[str]:
    return [k for k, p in PATTERNS.items() if p.search(text or "")]


def build_corpus(raw: Path) -> pd.DataFrame:
    frames = [pd.read_parquet(f) for src in ("telegram", "pulse", "rss", "gdelt")
              for f in sorted((raw / src).glob("*.parquet"))
              if not f.name.startswith("timeline")] 
    if not frames:
        raise FileNotFoundError("в data/raw нет текстов")
    df = pd.concat(frames, ignore_index=True)
    if "instrument_hint" in df:
        hints = df.groupby("id")["instrument_hint"].agg(lambda s: sorted({h for h in s if isinstance(h, str) and h}))
    df = df.drop_duplicates("id")
    df["text"] = df["text"].fillna("").str.strip()
    df = df[df["text"].str.len() > 0]
    df["instruments"] = df["text"].map(tag)
    if "instrument_hint" in df:
        df["instruments"] = [sorted(set(t) | set(hints.get(i, []))) for t, i in zip(df["instruments"], df["id"])]
    df["lang"] = df["text"].str.contains(r"[а-яё]", case=False, regex=True).map({True: "ru", False: "en"})
    df["n_chars"] = df["text"].str.len()
    return df.sort_values("published_at_utc").reset_index(drop=True)


def main(cfg_path: str) -> None:
    cfg = yaml.safe_load(Path(cfg_path).read_text(encoding="utf-8"))
    df = build_corpus(BASE_DIR / cfg["paths"]["raw"])
    out = BASE_DIR / cfg["paths"]["processed"]
    out.mkdir(parents=True, exist_ok=True)
    df.drop(columns=["raw"], errors="ignore").to_parquet(out / "texts.parquet", index=False)
    ex = df["instruments"].explode().value_counts(dropna=False)
    print(f"текстов: {len(df)}\n{ex}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    main(ap.parse_args().config)
