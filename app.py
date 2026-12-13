import streamlit as st
import feedparser
import sqlite3
import pandas as pd
import requests
import hashlib
import re
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from email.utils import parsedate_to_datetime

APP_TITLE = "Ankara Medya ve Gündem Takip"
DB_PATH = "ankara_medya.db"

DEFAULT_TERMS = {
    "Valilik ve yönetim": [
        "Ankara Valiliği", "Ankara Valisi", "Yakup Canbolat",
        "Ankara Valiliği açıklama", "Ankara kaymakamlık"
    ],
    "Güvenlik ve asayiş": [
        "Ankara Emniyet Müdürlüğü", "Ankara asayiş", "Ankara operasyon",
        "Ankara uyuşturucu", "Ankara terör", "Ankara jandarma",
        "Ankara cinayet", "Ankara gözaltı"
    ],
    "Şehir ve kamu hizmetleri": [
        "Ankara trafik", "Ankara ulaşım", "Ankara su kesintisi",
        "Ankara elektrik kesintisi", "Ankara belediye", "Ankara altyapı"
    ],
    "Afet ve acil durum": [
        "Ankara yangın", "Ankara kaza", "Ankara deprem",
        "Ankara sel", "Ankara fırtına", "Ankara AFAD"
    ],
    "Kamuoyu ve sosyal gündem": [
        "Ankara gündem", "Ankara'da tepki", "Ankara protesto",
        "Ankara mağduriyet", "Ankara sosyal medya"
    ],
}

# Google News RSS is used as an initial public-news discovery source.
# Additional publisher RSS feeds can be added in the sidebar.
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={query}&hl=tr&gl=TR&ceid=TR:tr"

st.set_page_config(page_title=APP_TITLE, page_icon="📰", layout="wide")

def db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS articles (
            article_id TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            published TEXT,
            url TEXT,
            summary TEXT,
            matched_terms TEXT,
            category TEXT,
            collected_at TEXT
        )
    """)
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

def fetch_feed(url, label=None):
    headers = {"User-Agent": "AnkaraMedyaTakip/0.1 (RSS reader)"}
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

def all_terms():
    return [(cat, term.strip()) for cat, terms in DEFAULT_TERMS.items() for term in terms if term.strip()]

def google_query(term):
    return GOOGLE_NEWS_RSS.format(query=quote(term))

def collect(terms, extra_feeds):
    conn = db()
    new_count = 0
    errors = []
    collected = []
    targets = []
    for category, term in terms:
        targets.append((google_query(term), f"Google Haberler · {category}", category, term))
    for line in extra_feeds.splitlines():
        line = line.strip()
        if line and line.startswith("http"):
            targets.append((line, "Harici RSS", "Diğer", ""))
    for url, label, category, term in targets:
        items, error = fetch_feed(url, label)
        if error:
            errors.append(f"{label} / {term or url}: {error}")
            continue
        for item in items:
            haystack = (item["title"] + " " + item["summary"]).casefold()
            matched = [t for _, t in terms if t.casefold() in haystack]
            if term and term.casefold() not in haystack:
                # Search RSS can include related results; retain them but mark query term.
                matched.append(term)
            item["matched_terms"] = ", ".join(dict.fromkeys(matched))
            item["category"] = category
            item["collected_at"] = datetime.now(timezone.utc).isoformat()
            collected.append(item)
    for item in collected:
        cur = conn.execute("""
            INSERT OR IGNORE INTO articles
            (article_id,title,source,published,url,summary,matched_terms,category,collected_at)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (
            item["article_id"], item["title"], item["source"], item["published"],
            item["url"], item["summary"], item["matched_terms"], item["category"],
            item["collected_at"]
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
    return df

def main():
    st.title("📰 Ankara Medya ve Gündem Takip")
    st.caption("Ankara genelindeki haberleri tek ekranda toplamak için başlangıç sürümü")
    with st.sidebar:
        st.header("Kontrol paneli")
        st.markdown("**Tarama durumu**")
        auto = st.toggle("Otomatik yenileme", value=False, help="Panel açıkken belirlenen aralıkta yeni tarama başlatır.")
        interval = st.selectbox("Yenileme aralığı", [5, 10, 15, 30, 60], index=1, format_func=lambda x: f"{x} dakika")
        if auto:
            try:
                from streamlit_autorefresh import st_autorefresh
                st_autorefresh(interval=interval * 60 * 1000, key="auto_refresh")
                st.info("Otomatik yenileme açık. Tarama, panel oturumu açıkken yapılır.")
            except Exception:
                st.warning("Otomatik yenileme paketi yüklenemedi. Manuel tarama kullanılabilir.")
        st.divider()
        st.subheader("Anahtar kelimeler")
        terms_text = st.text_area(
            "Her satıra bir kelime/ifade",
            value="\n".join(term for _, term in all_terms()),
            height=230
        )
        st.caption("İlk sürümde kategoriler varsayılan havuzdan gelir; özel kelimeler de taramaya eklenir.")
        st.divider()
        st.subheader("Ek RSS kaynakları")
        extra_feeds = st.text_area(
            "RSS adresleri (her satıra bir URL)",
            placeholder="https://ornek.com/rss.xml",
            height=90
        )
        st.caption("Yalnızca herkese açık ve erişilebilir RSS adresleri ekleyin.")
        scan_button = st.button("🔎 Şimdi tara", type="primary", use_container_width=True)
        clear_button = st.button("Filtreleri temizle", use_container_width=True)

    terms = all_terms()
    custom_terms = [x.strip() for x in terms_text.splitlines() if x.strip()]
    known = {t.casefold() for _, t in terms}
    for t in custom_terms:
        if t.casefold() not in known:
            terms.append(("Özel anahtar kelime", t))

    if scan_button:
        with st.spinner("Haber kaynakları taranıyor..."):
            count, errors = collect(terms, extra_feeds)
        st.success(f"Tarama tamamlandı. {count} yeni içerik kaydedildi.")
        if errors:
            with st.expander(f"{len(errors)} kaynakta erişim sorunu"):
                for err in errors[:30]:
                    st.write("• " + err)

    df = load_articles()
    if df.empty:
        st.info("Henüz kayıtlı haber yok. Sol menüden **Şimdi tara** düğmesine basarak ilk taramayı başlatın.")
        st.markdown("""
        **İlk sürümün kapsamı**
        - Google Haberler RSS üzerinden anahtar kelime bazlı haber keşfi
        - Eklenebilir herkese açık RSS kaynakları
        - SQLite üzerinde haber geçmişi
        - Tekilleştirme, arama, kategori filtresi ve CSV dışa aktarma

        Sosyal medya platformlarının tamamı açık RSS sağlamaz. X, Instagram ve benzeri platformların
        içerikleri için sonraki aşamada resmî API erişimleri ve ilgili platformların kullanım şartları
        doğrultusunda bağlantı kurulacaktır.
        """)
        return

    if clear_button:
        st.rerun()

    now = datetime.now(timezone.utc)
    recent = df[df["published_dt"] >= now - timedelta(days=1)] if "published_dt" in df else df
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Toplam kayıt", f"{len(df):,}")
    c2.metric("Son 24 saat", f"{len(recent):,}")
    c3.metric("Kaynak", f"{df['source'].nunique():,}")
    c4.metric("Kategori", f"{df['category'].nunique():,}")

    st.divider()
    f1, f2, f3 = st.columns([2, 1, 1])
    search = f1.text_input("Haberlerde ara", placeholder="Örn. Ankara Valiliği, trafik, asayiş...")
    cats = ["Tümü"] + sorted([x for x in df["category"].dropna().unique()])
    category = f2.selectbox("Kategori", cats)
    period = f3.selectbox("Zaman", ["Tümü", "Son 24 saat", "Son 7 gün", "Son 30 gün"])

    view = df.copy()
    if search:
        mask = (
            view["title"].fillna("").str.contains(search, case=False, regex=False) |
            view["summary"].fillna("").str.contains(search, case=False, regex=False) |
            view["matched_terms"].fillna("").str.contains(search, case=False, regex=False)
        )
        view = view[mask]
    if category != "Tümü":
        view = view[view["category"] == category]
    if period != "Tümü":
        days = {"Son 24 saat": 1, "Son 7 gün": 7, "Son 30 gün": 30}[period]
        view = view[view["published_dt"] >= now - timedelta(days=days)]

    st.subheader(f"Haber akışı · {len(view)} içerik")
    if not view.empty:
        csv = view.drop(columns=["published_dt"], errors="ignore").to_csv(index=False).encode("utf-8-sig")
        st.download_button("⬇️ CSV raporu indir", csv, "ankara_haberleri.csv", "text/csv")
        for _, row in view.head(150).iterrows():
            with st.container(border=True):
                st.markdown(f"**{row['title']}**")
                st.caption(f"{row['source']}  ·  {row['published']}  ·  {row['category']}")
                if row["summary"]:
                    st.write(row["summary"][:500] + ("…" if len(row["summary"]) > 500 else ""))
                st.caption("Eşleşen kelimeler: " + (row["matched_terms"] or "—"))
                if row["url"]:
                    st.markdown(f"[Haberi kaynağında aç]({row['url']})")
    else:
        st.warning("Seçtiğiniz filtrelerle eşleşen içerik bulunamadı.")

    st.divider()
    st.caption(
        "Uyarı: Bu prototip haber keşif aracıdır; haberlerin doğruluğunu teyit etmez. "
        "Önem/risk puanlaması henüz eklenmemiştir. Kritik gelişmeler mutlaka birincil ve resmî kaynaklardan doğrulanmalıdır."
    )

if __name__ == "__main__":
    main()
