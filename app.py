import streamlit as st
import feedparser
import sqlite3
import pandas as pd
import requests
import hashlib
import re
import os
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from email.utils import parsedate_to_datetime
from difflib import SequenceMatcher
from fpdf import FPDF

APP_VERSION = "v0.2.6"
APP_TITLE = f"Ankara Medya ve Gündem Takip · {APP_VERSION}"
DB_PATH = "ankara_medya.db"

DEFAULT_TERMS = {
    "Valilik ve yönetim": [
        "Ankara Valiliği", "Ankara Valisi", "Ankara Valiliği açıklama", "Ankara kaymakamlık"
    ],
    "Güvenlik ve asayiş": [
        "Ankara Emniyet Müdürlüğü", "Ankara asayiş", "Ankara operasyon",
        "Ankara uyuşturucu", "Ankara terör", "Ankara jandarma",
        "Ankara cinayet", "Ankara gözaltı", "silahlı saldırı", "hırsızlık"
    ],
    "Şehir ve kamu hizmetleri": [
        "Ankara trafik", "Ankara ulaşım", "Ankara su kesintisi",
        "Ankara elektrik kesintisi", "Ankara belediye", "Ankara altyapı",
        "ASKİ", "Başkent Elektrik", "EGO", "metro arıza"
    ],
    "Afet ve acil durum": [
        "Ankara yangın", "Ankara kaza", "Ankara deprem",
        "Ankara sel", "Ankara fırtına", "Ankara AFAD", "patlama", "çökme"
    ],
    "Kamuoyu ve sosyal gündem": [
        "Ankara gündem", "Ankara'da tepki", "Ankara protesto",
        "Ankara mağduriyet", "Ankara sosyal medya"
    ],
}

ANKARA_DISTRICTS = [
    "Altındağ", "Ayaş", "Bala", "Beypazarı", "Çamlıdere", "Çankaya",
    "Çubuk", "Elmadağ", "Etimesgut", "Evren", "Gölbaşı", "Güdül",
    "Haymana", "Kahramankazan", "Kalecik", "Keçiören", "Kızılcahamam",
    "Mamak", "Nallıhan", "Polatlı", "Pursaklar", "Sincan", "Şereflikoçhisar",
    "Yenimahalle"
]

CRITICAL_KEYWORDS = [
    "ölü", "vefat", "can kaybı", "patlama", "büyük yangın", "tahliye",
    "deprem", "sel", "terör", "acil durum", "sokağa çıkma", "kritik",
    "büyük kaza", "cinayet", "rehin", "sabotaj"
]

IMPORTANT_KEYWORDS = [
    "yaralı", "yangın", "kaza", "kesinti", "su kesintisi", "elektrik kesintisi",
    "operasyon", "gözaltı", "tutuklama", "protesto", "uyarı", "valilik",
    "emniyet", "trafik kilit", "ulaşım aksadı", "afad"
]

MONITOR_KEYWORDS = [
    "soruşturma", "inceleme", "açıklama", "toplantı", "duyuru", "bakım",
    "çalışma", "tepki", "iddia", "planlanıyor", "rapor"
]

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={query}&hl=tr&gl=TR&ceid=TR:tr"

st.set_page_config(page_title=APP_TITLE, page_icon="📰", layout="wide")


def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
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
    """)
    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(articles)").fetchall()
    }
    migrations = {
        "channel_type": "TEXT DEFAULT 'Haber'",
        "district": "TEXT DEFAULT 'Belirtilmemiş'",
        "neighborhoods": "TEXT DEFAULT ''",
        "importance": "TEXT DEFAULT 'Bilgilendirme'",
    }
    for col, col_def in migrations.items():
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {col} {col_def}")
    conn.commit()
    return conn


def parse_date(entry):
    for key in ("published", "updated"):
        raw = entry.get(key)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc).isoformat()
            except Exception:
                pass
    return datetime.now(timezone.utc).isoformat()


def clean_html(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", value).strip()


def article_key(url, title):
    raw = (url or title or "").strip().lower()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def detect_channel_type(url, label=""):
    low_url = (url or "").lower()
    low_label = (label or "").lower()
    if "youtube.com" in low_url or "youtu.be" in low_url or "youtube" in low_label:
        return "YouTube"
    if any(x in low_url for x in ["x.com", "twitter.com", "nitter", "rsshub"]) or any(
        x in low_label for x in ["x / sosyal", "sosyal", "x "]
    ):
        return "Sosyal Medya"
    return "Haber"


def extract_locations(text):
    clean_text = text or ""
    found_districts = []
    for d in ANKARA_DISTRICTS:
        if d.casefold() in clean_text.casefold():
            found_districts.append(d)

    suffixes = (
        "Mahallesi", "Mah.", "Caddesi", "Cad.",
        "Bulvarı", "Blv.", "Meydanı", "Köprüsü", "Kavşağı"
    )
    neighborhoods = []
    words = clean_text.split()
    for i, w in enumerate(words):
        clean_w = w.strip(",.;:!?()\"'“”‘’")
        if clean_w in suffixes and i > 0:
            start_idx = max(0, i - 2)
            phrase = " ".join(words[start_idx : i + 1]).strip(",.;:!?()\"'“”‘’")
            if phrase and phrase.lower() not in {x.lower() for x in neighborhoods}:
                neighborhoods.append(phrase)

    primary_district = found_districts[0] if found_districts else "Belirtilmemiş"
    return primary_district, ", ".join(neighborhoods[:6])


def classify_importance(title, summary, category):
    text = f"{title} {summary}".casefold()
    score = 0

    for kw in CRITICAL_KEYWORDS:
        if kw in text:
            score += 4

    for kw in IMPORTANT_KEYWORDS:
        if kw in text:
            score += 2

    for kw in MONITOR_KEYWORDS:
        if kw in text:
            score += 1

    if category in ("Afet ve acil durum", "Güvenlik ve asayiş"):
        score += 1

    if score >= 4:
        return "Kritik"
    if score >= 2:
        return "Önemli"
    if score >= 1:
        return "Takip edilmeli"
    return "Bilgilendirme"


def fetch_feed(url, label=None):
    headers = {"User-Agent": "AnkaraMedyaTakip/0.2.6 (RSS reader)"}
    try:
        response = requests.get(url, headers=headers, timeout=18)
        response.raise_for_status()
        parsed = feedparser.parse(response.content)
        items = []
        for entry in parsed.entries:
            source = label or ""
            if not source:
                source = (entry.get("source") or {}).get("title") or parsed.feed.get("title") or "Bilinmeyen kaynak"
            link = entry.get("link", "")
            title = clean_html(entry.get("title", "Başlıksız"))
            summary = clean_html(entry.get("summary", "") or entry.get("description", ""))
            items.append({
                "article_id": article_key(link, title),
                "title": title,
                "source": source,
                "published": parse_date(entry),
                "url": link,
                "summary": summary[:2500],
            })
        return items, None
    except Exception as exc:
        return [], str(exc)


def default_terms_list():
    return [(cat, term.strip()) for cat, terms in DEFAULT_TERMS.items() for term in terms if term.strip()]


def google_query(term):
    return GOOGLE_NEWS_RSS.format(query=quote(term))


def collect(active_terms, extra_feeds):
    conn = db()
    new_count = 0
    errors = []
    collected = []
    targets = []

    for category, term in active_terms:
        targets.append((google_query(term), f"Google Haberler · {category}", category, term, "Haber"))

    for line in extra_feeds.splitlines():
        line = line.strip()
        if not line:
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|", 1)]
            custom_label, feed_url = parts[0], parts[1]
        else:
            custom_label, feed_url = "Ek Kaynak", line

        if feed_url.startswith("http"):
            ch_type = detect_channel_type(feed_url, custom_label)
            targets.append((feed_url, custom_label, "Sosyal ve açık kaynak", "", ch_type))

    all_searchable_terms = [t for _, t in active_terms]

    for url, label, category, term, ch_type in targets:
        items, error = fetch_feed(url, label)
        if error:
            errors.append(f"{label} / {term or url}: {error}")
            continue
        for item in items:
            haystack_raw = f"{item['title']} {item['summary']}"
            haystack = haystack_raw.casefold()
            matched = [t for t in all_searchable_terms if t.casefold() in haystack]

            if term and not matched:
                matched.append(term)

            district, neighborhoods = extract_locations(haystack_raw)
            importance = classify_importance(item["title"], item["summary"], category)

            item["channel_type"] = ch_type
            item["matched_terms"] = ", ".join(dict.fromkeys(matched))
            item["category"] = category
            item["district"] = district
            item["neighborhoods"] = neighborhoods
            item["importance"] = importance
            item["collected_at"] = datetime.now(timezone.utc).isoformat()
            collected.append(item)

    for item in collected:
        cur = conn.execute("""
            INSERT OR IGNORE INTO articles
            (article_id, title, source, channel_type, published, url, summary,
             matched_terms, category, district, neighborhoods, importance, collected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            item["article_id"], item["title"], item["source"], item["channel_type"],
            item["published"], item["url"], item["summary"], item["matched_terms"],
            item["category"], item["district"], item["neighborhoods"],
            item["importance"], item["collected_at"]
        ))
        new_count += cur.rowcount

    conn.commit()
    conn.close()
    return new_count, errors


def load_articles():
    conn = db()
    df = pd.read_sql_query("SELECT * FROM articles ORDER BY published DESC", conn)
    conn.close()
    if not df.empty:
        df["published_dt"] = pd.to_datetime(df["published"], errors="coerce", utc=True)
        df["district"] = df["district"].fillna("Belirtilmemiş")
        df["neighborhoods"] = df["neighborhoods"].fillna("")
        df["importance"] = df["importance"].fillna("Bilgilendirme")
        df["channel_type"] = df["channel_type"].fillna("Haber")
        df["matched_terms"] = df["matched_terms"].fillna("")
        for idx, row in df.iterrows():
            if row["district"] == "Belirtilmemiş" and not row["neighborhoods"]:
                d, n = extract_locations(f"{row['title']} {row['summary']}")
                df.at[idx, "district"] = d
                df.at[idx, "neighborhoods"] = n
            if not row["importance"]:
                df.at[idx, "importance"] = classify_importance(row["title"], row["summary"], row["category"])
    return df


def normalize_title_tokens(title):
    cleaned = re.sub(r"[-|–—]+\s*[^-|–—]+$", "", title or "")
    cleaned = re.sub(r"[^\w\sçğıöşüÇĞİÖŞÜ]", " ", cleaned.casefold())
    stopwords = {
        "ankara", "da", "de", "ta", "te", "ve", "ile", "icin", "için",
        "bir", "bu", "son", "dakika", "yeni", "aciklama", "açıklama",
        "haberi", "haberleri", "duyuruldu", "yapildi", "yapıldı", "hakkinda", "hakkında"
    }
    tokens = [w for w in cleaned.split() if len(w) > 2 and w not in stopwords]
    return set(tokens), " ".join(tokens)


def titles_similar(t1, t2):
    tok1, norm1 = normalize_title_tokens(t1)
    tok2, norm2 = normalize_title_tokens(t2)
    if not tok1 or not tok2:
        return False
    common = tok1 & tok2
    overlap = len(common) / max(1, min(len(tok1), len(tok2)))
    ratio = SequenceMatcher(None, norm1, norm2).ratio()
    return (len(common) >= 2 and overlap >= 0.38) or ratio >= 0.48


IMPORTANCE_RANK
