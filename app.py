import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import feedparser
import pandas as pd
import requests
import streamlit as st
from fpdf import FPDF

APP_VERSION = "v0.3.2"
APP_TITLE = f"Ankara Medya ve Gündem Takip · {APP_VERSION}"
DB_PATH = "ankara_medya.db"

DEFAULT_TERMS = {
    "Valilik ve yönetim": [
        "Ankara Valiliği",
        "Ankara Valisi",
        "Ankara Valiliği açıklama",
        "Ankara kaymakamlık",
    ],
    "Güvenlik ve asayiş": [
        "Ankara Emniyet Müdürlüğü",
        "Ankara asayiş",
        "Ankara operasyon",
        "Ankara uyuşturucu",
        "Ankara terör",
        "Ankara jandarma",
        "Ankara cinayet",
        "Ankara gözaltı",
        "silahlı saldırı",
        "hırsızlık",
    ],
    "Şehir ve kamu hizmetleri": [
        "Ankara trafik",
        "Ankara ulaşım",
        "Ankara su kesintisi",
        "Ankara elektrik kesintisi",
        "Ankara belediye",
        "Ankara altyapı",
        "ASKİ",
        "Başkent Elektrik",
        "EGO",
        "metro arıza",
    ],
    "Afet ve acil durum": [
        "Ankara yangın",
        "Ankara kaza",
        "Ankara deprem",
        "Ankara sel",
        "Ankara fırtına",
        "Ankara AFAD",
        "patlama",
        "çökme",
    ],
    "Kamuoyu ve sosyal gündem": [
        "Ankara gündem",
        "Ankara'da tepki",
        "Ankara protesto",
        "Ankara mağduriyet",
        "Ankara sosyal medya",
    ],
}

ANKARA_DISTRICTS = [
    "Altındağ",
    "Ayaş",
    "Bala",
    "Beypazarı",
    "Çamlıdere",
    "Çankaya",
    "Çubuk",
    "Elmadağ",
    "Etimesgut",
    "Evren",
    "Gölbaşı",
    "Güdül",
    "Haymana",
    "Kahramankazan",
    "Kalecik",
    "Keçiören",
    "Kızılcahamam",
    "Mamak",
    "Nallıhan",
    "Polatlı",
    "Pursaklar",
    "Sincan",
    "Şereflikoçhisar",
    "Yenimahalle",
]

CRITICAL_WORDS = [
    "ölü",
    "vefat",
    "can kaybı",
    "patlama",
    "büyük yangın",
    "tahliye",
    "deprem",
    "sel",
    "terör",
    "acil durum",
    "sokağa çıkma",
    "kritik",
    "büyük kaza",
    "cinayet",
    "rehin",
    "sabotaj",
]

IMPORTANT_WORDS = [
    "yaralı",
    "yangın",
    "kaza",
    "kesinti",
    "su kesintisi",
    "elektrik kesintisi",
    "operasyon",
    "gözaltı",
    "tutuklama",
    "protesto",
    "uyarı",
    "valilik",
    "emniyet",
    "trafik kilit",
    "ulaşım aksadı",
    "afad",
]

MONITOR_WORDS = [
    "soruşturma",
    "inceleme",
    "açıklama",
    "toplantı",
    "duyuru",
    "bakım",
    "çalışma",
    "tepki",
    "iddia",
    "planlanıyor",
    "rapor",
]

IMPORTANCE_RANK = {
    "Kritik": 0,
    "Önemli": 1,
    "Takip edilmeli": 2,
    "Bilgilendirme": 3,
}

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={query}&hl=tr&gl=TR&ceid=TR:tr"

st.set_page_config(page_title=APP_TITLE, page_icon="📰", layout="wide")


def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS articles (
            article_id TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            channel_type TEXT DEFAULT 'Haber',
            published TEXT,
            url TEXT,
            summary TEXT,
            matched_terms TEXT,
            category TEXT,
            district TEXT DEFAULT 'Belirtilmemiş',
            neighborhoods TEXT DEFAULT '',
            importance TEXT DEFAULT 'Bilgilendirme',
            collected_at TEXT
        )
        """
    )
    existing = {r[1] for r in conn.execute("PRAGMA table_info(articles)").fetchall()}
    extra_cols = {
        "channel_type": "TEXT DEFAULT 'Haber'",
        "district": "TEXT DEFAULT 'Belirtilmemiş'",
        "neighborhoods": "TEXT DEFAULT ''",
        "importance": "TEXT DEFAULT 'Bilgilendirme'",
    }
    for col_name, col_type in extra_cols.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {col_name} {col_type}")
    conn.commit()
    return conn


def clean_text(val):
    no_tags = re.sub(r"<[^>]+>", " ", val or "")
    return " ".join(no_tags.split())


def parse_entry_date(entry):
    for field in ("published", "updated"):
        raw = entry.get(field)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc).isoformat()
            except Exception:
                pass
    return datetime.now(timezone.utc).isoformat()


def make_id(url, title):
    base = (url or title or "").strip().lower()
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def detect_channel(url, label=""):
    u = (url or "").lower()
    l = (label or "").lower()
    if "youtube.com" in u or "youtu.be" in u or "youtube" in l:
        return "YouTube"
    if any(k in u for k in ("x.com", "twitter.com", "nitter", "rsshub")) or any(
        k in l for k in ("x ", "sosyal")
    ):
        return "Sosyal Medya"
    return "Haber"


def extract_district_and_places(text):
    src = text or ""
    low = src.casefold()
    found_districts = [d for d in ANKARA_DISTRICTS if d.casefold() in low]

    place_words = (
        "Mahallesi",
        "Mah.",
        "Caddesi",
        "Cad.",
        "Bulvarı",
        "Blv.",
        "Meydanı",
        "Köprüsü",
        "Kavşağı",
    )
    tokens = src.split()
    places = []
    for idx, tok in enumerate(tokens):
        clean_tok = tok.strip(",.;:!?()\"'“”‘’")
        if clean_tok in place_words and idx > 0:
            start = max(0, idx - 2)
            phrase = " ".join(tokens[start : idx + 1]).strip(",.;:!?()\"'“”‘’")
            if phrase and phrase.lower() not in {p.lower() for p in places}:
                places.append(phrase)

    district = found_districts[0] if found_districts else "Belirtilmemiş"
    return district, ", ".join(places[:6])


def score_importance(title, summary, category):
    blob = f"{title} {summary}".casefold()
    pts = 0
    for w in CRITICAL_WORDS:
        if w in blob:
            pts += 4
    for w in IMPORTANT_WORDS:
        if w in blob:
            pts += 2
    for w in MONITOR_WORDS:
        if w in blob:
            pts += 1
    if category in ("Afet ve acil durum", "Güvenlik ve asayiş"):
        pts += 1

    if pts >= 4:
        return "Kritik"
    if pts >= 2:
        return "Önemli"
    if pts >= 1:
        return "Takip edilmeli"
    return "Bilgilendirme"


def fetch_rss(url, label=None):
    headers = {"User-Agent": "AnkaraMedyaTakip/0.3.2"}
    try:
        resp = requests.get(url, headers=headers, timeout=18)
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        rows = []
        for entry in feed.entries:
            src_name = label or ""
            if not src_name:
                src_name = (
                    (entry.get("source") or {}).get("title")
                    or feed.feed.get("title")
                    or "Bilinmeyen kaynak"
                )
            link = entry.get("link", "")
            title = clean_text(entry.get("title", "Başlıksız"))
            summary = clean_text(entry.get("summary", "") or entry.get("description", ""))
            rows.append(
                {
                    "article_id": make_id(link, title),
                    "title": title,
                    "source": src_name,
                    "published": parse_entry_date(entry),
                    "url": link,
                    "summary": summary[:2500],
                }
            )
        return rows, None
    except Exception as exc:
        return [], str(exc)


def default_term_pairs():
    pairs = []
    for cat, words in DEFAULT_TERMS.items():
        for w in words:
            if w.strip():
                pairs.append((cat, w.strip()))
    return pairs


def collect_items(active_terms, extra_feeds):
    conn = get_db()
    added = 0
    errors = []
    all_items = []
    targets = []

    for cat, term in active_terms:
        q_url = GOOGLE_NEWS_RSS.format(query=quote(term))
        targets.append((q_url, f"Google Haberler · {cat}", cat, term, "Haber"))

    for raw_line in extra_feeds.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|", 1)]
            lbl, f_url = parts[0], parts[1]
        else:
            lbl, f_url = "Ek Kaynak", line
        if f_url.startswith("http"):
            ch = detect_channel(f_url, lbl)
            targets.append((f_url, lbl, "Sosyal ve açık kaynak", "", ch))

    searchable = [t for _, t in active_terms]

    for url, label, category, term, ch_type in targets:
        items, err = fetch_rss(url, label)
        if err:
            errors.append(f"{label} / {term or url}: {err}")
            continue
        for item in items:
            raw_blob = f"{item['title']} {item['summary']}"
            low_blob = raw_blob.casefold()
            matched = [t for t in searchable if t.casefold() in low_blob]
            if term and not matched:
                matched.append(term)

            district, places = extract_district_and_places(raw_blob)
            imp = score_importance(item["title"], item["summary"], category)

            item["channel_type"] = ch_type
            item["matched_terms"] = ", ".join(dict.fromkeys(matched))
            item["category"] = category
            item["district"] = district
            item["neighborhoods"] = places
            item["importance"] = imp
            item["collected_at"] = datetime.now(timezone.utc).isoformat()
            all_items.append(item)

    for item in all_items:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO articles
            (article_id, title, source, channel_type, published, url, summary,
             matched_terms, category, district, neighborhoods, importance, collected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["article_id"],
                item["title"],
                item["source"],
                item["channel_type"],
                item["published"],
                item["url"],
                item["summary"],
                item["matched_terms"],
                item["category"],
                item["district"],
                item["neighborhoods"],
                item["importance"],
                item["collected_at"],
            ),
        )
        added += cur.rowcount

    conn.commit()
    conn.close()
    return added, errors


def load_data():
    conn = get_db()
    df = pd.read_sql_query("SELECT * FROM articles ORDER BY published DESC", conn)
    conn.close()
    if df.empty:
        return df

    df["published_dt"] = pd.to_datetime(df["published"], errors="coerce", utc=True)
    df["district"] = df["district"].fillna("Belirtilmemiş")
    df["neighborhoods"] = df["neighborhoods"].fillna("")
    df["importance"] = df["importance"].fillna("Bilgilendirme")
    df["channel_type"] = df["channel_type"].fillna("Haber")
    df["matched_terms"] = df["matched_terms"].fillna("")

    for i, r in df.iterrows():
        if r["district"] == "Belirtilmemiş" and not r["neighborhoods"]:
            d, p = extract_district_and_places(f"{r['title']} {r['summary']}")
            df.at[i, "district"] = d
            df.at[i, "neighborhoods"] = p
        if not r["importance"]:
            df.at[i, "importance"] = score_importance(r["title"], r["summary"], r["category"])
    return df


def tokenize_title(title):
    stripped = re.sub
