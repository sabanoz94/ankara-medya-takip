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

APP_VERSION = "v0.2.4"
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
        if re.search(rf"\b{re.escape(d)}(?:'|’|\w)*", clean_text, flags=re.IGNORECASE):
            found_districts.append(d)

    loc_matches = re.findall(
        r"\
