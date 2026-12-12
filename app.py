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

APP_VERSION = "v0.2.1"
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
        r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+){0,2})\s+(?:Mahallesi|Mah\.|Caddesi|Cad\.|Bulvarı|Blv\.|Meydanı|Köprüsü|Kavşağı)\b",
        clean_text
    )
    neighborhoods = []
    for m in loc_matches:
        phrase = m.strip()
        if phrase.lower() not in {x.lower() for x in neighborhoods}:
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
    headers = {"User-Agent": "AnkaraMedyaTakip/0.2.1 (RSS reader)"}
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

            # Metinde tam geçmese bile arama terimiyle geldiyse ve alakalıysa not düş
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
        "haberi", "haberleri", "duyuruldu", "yapildi", "yapıldı"
    }
    tokens = [w for w in cleaned.split() if len(w) > 2 and w not in stopwords]
    return set(tokens), " ".join(tokens)


def titles_similar(t1, t2):
    tok1, norm1 = normalize_title_tokens(t1)
    tok2, norm2 = normalize_title_tokens(t2)
    if not tok1 or not tok2:
        return False
    overlap = len(tok1 & tok2) / max(1, min(len(tok1), len(tok2)))
    ratio = SequenceMatcher(None, norm1, norm2).ratio()
    return overlap >= 0.45 or ratio >= 0.52


IMPORTANCE_RANK = {
    "Kritik": 0,
    "Önemli": 1,
    "Takip edilmeli": 2,
    "Bilgilendirme": 3,
}


def cluster_events(df, window_hours=12):
    if df.empty:
        return []

    sorted_df = df.sort_values("published_dt", ascending=True).reset_index(drop=True)
    clusters = []

    for _, row in sorted_df.iterrows():
        dt = row["published_dt"]
        cat = row["category"] or "Diğer"
        dist = row["district"] or "Belirtilmemiş"
        title = row["title"] or ""

        matched_cluster = None
        for cl in clusters:
            if cl["category"] != cat:
                continue
            if cl["district"] != dist:
                continue
            if pd.notna(dt) and pd.notna(cl["last_dt"]):
                if abs((dt - cl["last_dt"]).total_seconds()) > window_hours * 3600:
                    continue
            if titles_similar(title, cl["anchor_title"]):
                matched_cluster = cl
                break

        source_entry = {
            "source": row["source"],
            "channel_type": row["channel_type"],
            "url": row["url"],
            "published": row["published"],
            "title": row["title"],
            "summary": row["summary"],
        }

        if matched_cluster is None:
            imp = row["importance"]
            neigh_list = [x.strip() for x in (row["neighborhoods"] or "").split(",") if x.strip()]
            clusters.append({
                "event_id": f"EVT-{len(clusters)+1:04d}",
                "title": row["title"],
                "anchor_title": row["title"],
                "category": cat,
                "district": dist,
                "neighborhoods": neigh_list,
                "importance": imp,
                "first_dt": dt,
                "last_dt": dt,
                "latest_summary": row["summary"] or row["title"],
                "articles": [source_entry],
            })
        else:
            matched_cluster["articles"].append(source_entry)
            if pd.notna(dt):
                if pd.isna(matched_cluster["first_dt"]) or dt < matched_cluster["first_dt"]:
                    matched_cluster["first_dt"] = dt
                if pd.isna(matched_cluster["last_dt"]) or dt >= matched_cluster["last_dt"]:
                    matched_cluster["last_dt"] = dt
                    matched_cluster["title"] = row["title"]
                    matched_cluster["latest_summary"] = row["summary"] or row["title"]

            if IMPORTANCE_RANK.get(row["importance"], 9) < IMPORTANCE_RANK.get(matched_cluster["importance"], 9):
                matched_cluster["importance"] = row["importance"]

            existing_n = {x.lower() for x in matched_cluster["neighborhoods"]}
            for n in [x.strip() for x in (row["neighborhoods"] or "").split(",") if x.strip()]:
                if n.lower() not in existing_n:
                    matched_cluster["neighborhoods"].append(n)
                    existing_n.add(n.lower())

    for cl in clusters:
        unique_sources = {a["source"] for a in cl["articles"] if a.get("source")}
        cl["source_count"] = len(unique_sources)
        cl["article_count"] = len(cl["articles"])
        cl["sources_list"] = sorted(unique_sources)

    clusters.sort(
        key=lambda c: (
            IMPORTANCE_RANK.get(c["importance"], 9),
            -(c["last_dt"].timestamp() if pd.notna(c["last_dt"]) else 0),
        )
    )
    return clusters


def find_unicode_font():
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:\\Windows\\Fonts\\arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


def build_executive_pdf(events, period_label):
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()
    usable_w = pdf.w - pdf.l_margin - pdf.r_margin

    font_path = find_unicode_font()
    if font_path:
        pdf.add_font("TRFont", "", font_path)
        font_name = "TRFont"
        safe_text = lambda s: str(s or "")
    else:
        font_name = "Helvetica"
        tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
        safe_text = lambda s: str(s or "").translate(tr_map)

    def wrap_safe(txt, max_len=140):
        cleaned = re.sub(r"\s+", " ", str(txt or "")).strip()
        cleaned = re.sub(r"(\S{35})", r"\1 ", cleaned)
        return safe_text(cleaned[:max_len])

    pdf.set_font(font_name, size=14)
    pdf.set_x(pdf.l_margin)
    pdf.cell(usable_w, 9, wrap_safe(f"ANKARA YONETICI GUNDEM RAPORU ({APP_VERSION})", 100), ln=True)

    pdf.set_font(font_name, size=9)
    now_str = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M")
    pdf.set_x(pdf.l_margin)
    pdf.cell(usable_w, 6, wrap_safe(f"Olusturulma: {now_str} | Donem: {period_label} | Olay: {len(events)}", 120), ln=True)
    pdf.ln(3)

    for idx, ev in enumerate(events[:30], start=1):
        loc_str = ev["district"]
        if ev["neighborhoods"]:
            loc_str += f" ({', '.join(ev['neighborhoods'][:3])})"
        first_str = ev["first_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["first_dt"]) else "-"
        last_str = ev["last_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["last_dt"]) else "-"

        pdf.set_font(font_name, size=10)
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(usable_w, 5.5, wrap_safe(f"{idx}. [{ev['importance'].upper()}] {ev['title']}", 120))

        pdf.set_font(font_name, size=8.5)
        pdf.set_x(pdf.l_margin)
        meta = f"Kategori: {ev['category']} | Bolge: {loc_str} | Ilk: {first_str} - Son: {last_str} | Kaynak: {ev['source_count']}"
        pdf.multi_cell(usable_w, 5, wrap_safe(meta, 180))

        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(usable_w, 5, wrap_safe(f"Gelisme: {ev['latest_summary']}", 280))

        pdf.set_x(pdf.l_margin)
        sources_txt = ", ".join(ev["sources_list"][:5])
        pdf.multi_cell(usable_w, 5, wrap_safe(f"Kaynaklar: {sources_txt}", 180))
        pdf.ln(2.5)

    out = pdf.output()
    return bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode("latin-1", errors="replace")


def main():
    st.title("📰 Ankara Medya ve Gündem Takip")
    st.caption(f"{APP_VERSION} · Anahtar kelime filtreli, ilçe bazlı olay birleştirme ve önem analizi")

    base_terms = default_terms_list()
    base_map = {t.casefold(): (cat, t) for cat, t in base_terms}

    with st.sidebar:
        st.header("Kontrol paneli")
        st.markdown("**Tarama durumu**")
        auto = st.toggle("Otomatik yenileme", value=False, help="Panel açıkken belirlenen aralıkta yeni tarama başlatır.")
        interval = st.selectbox("Yenileme aralığı", [5, 10, 15, 30, 60], index=1, format_func=lambda x: f"{x} dakika")
        if auto:
            try:
                from streamlit_autorefresh import st_autorefresh
                st_autorefresh(interval=interval * 60 * 1000, key="auto_refresh")
                st.info("Otomatik yenileme açık.")
            except Exception:
                st.warning("Otomatik yenileme paketi yüklenemedi.")

        st.divider()
        st.subheader("Anahtar kelimeler")
        terms_text = st.text_area(
            "Her satıra bir kelime/ifade",
            value="\n".join(term for _, term in base_terms),
            height=200
        )

        st.divider()
        st.subheader("Ek RSS / Sosyal / Açık Kaynak")
        extra_feeds = st.text_area(
            "Her satıra bir RSS URL (isteğe bağlı: Etiket | URL)",
            placeholder="YouTube Kanal RSS | https://www.youtube.com/feeds/videos.xml?channel_id=...\nKurum RSS | https://ornek.gov.tr/rss.xml",
            height=100
        )

        st.divider()
        window_hours = st.slider("Olay birleştirme penceresi (saat)", min_value=3, max_value=48, value=12, step=3)

        scan_button = st.button("🔎 Şimdi tara", type="primary", use_container_width=True)
        clear_button = st.button("Filtreleri temizle", use_container_width=True)

    # Sadece kullanıcının kutuda bıraktığı kelimeler aktif olsun (tekrar ekleme yok)
    active_terms = []
    seen_cf = set()
    for raw_line in terms_text.splitlines():
        t = raw_line.strip()
        if not t:
            continue
        cf = t.casefold()
        if cf in seen_cf:
            continue
        seen_cf.add(cf)
        if cf in base_map:
            active_terms.append(base_map[cf])
        else:
            active_terms.append(("Özel anahtar kelime", t))

    if scan_button:
        with st.spinner("Anahtar kelimelere göre kaynaklar taranıyor..."):
            count, errors = collect(active_terms, extra_feeds)
        st.success(f"Tarama tamamlandı. {count} yeni içerik kaydedildi.")
        if errors:
            with st.expander(f"{len(errors)} kaynakta erişim sorunu"):
                for err in errors[:30]:
                    st.write("• " + err)

    df = load_articles()
    if df.empty:
        st.info("Henüz kayıtlı haber yok. Sol menüden **Şimdi tara** düğmesine basarak ilk taramayı başlatın.")
        return

    if clear_button:
        st.rerun()

    now = datetime.now(timezone.utc)
    recent = df[df["published_dt"] >= now - timedelta(days=1)] if "published_dt" in df else df
    crit_count = int((df["importance"] == "Kritik").sum())

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Ham kayıt", f"{len(df):,}")
    c2.metric("Son 24 saat", f"{len(recent):,}")
    c3.metric("Kritik içerik", f"{crit_count:,}")
    c4.metric("Kaynak", f"{df['source'].nunique():,}")
    c5.metric("İlçe tespitli", f"{int((df['district'] != 'Belirtilmemiş').sum()):,}")

    st.divider()
    f1, f2, f3, f4 = st.columns([2, 1, 1, 1])
    search = f1.text_input("Kelime / olay ara", placeholder="Örn. elektrik kesintisi, Keçiören, operasyon...")
    cats = ["Tümü"] + sorted([x for x in df["category"].dropna().unique()])
    category = f2.selectbox("Konu grubu", cats)
    districts_opt = ["Tümü"] + sorted([x for x in df["district"].dropna().unique()])
    district_filter = f3.selectbox("İlçe", districts_opt)
    period = f4.selectbox("Zaman", ["Tümü", "Son 24 saat", "Son 7 gün", "Son 30 gün"])

    opt_col1, opt_col2 = st.columns([1, 2])
    only_keyword_matched = opt_col1.checkbox(
        "Yalnızca aktif anahtar kelimelerle eşleşenleri göster",
        value=True
    )
    imp_filter = opt_col2.multiselect(
        "Önem seviyesi filtresi",
        ["Kritik", "Önemli", "Takip edilmeli", "Bilgilendirme"],
        default=["Kritik", "Önemli", "Takip edilmeli", "Bilgilendirme"]
    )

    view = df.copy()

    # Aktif anahtar kelimelere göre filtreleme
    if only_keyword_matched and active_terms:
        active_words = [t.casefold() for _, t in active_terms]

        def matches_active(row):
            blob = f"{row.get('title', '')} {row.get('summary', '')} {row.get('matched_terms', '')}".casefold()
            return any(w in blob for w in active_words)

        view = view[view.apply(matches_active, axis=1)]

    if search:
        mask = (
            view["title"].fillna("").str.contains(search, case=False, regex=False) |
            view["summary"].fillna("").str.contains(search, case=False, regex=False) |
            view["district"].fillna("").str.contains(search, case=False, regex=False) |
            view["neighborhoods"].fillna("").str.contains(search, case=False, regex=False) |
            view["matched_terms"].fillna("").str.contains(search, case=False, regex=False)
        )
        view = view[mask]
    if category != "Tümü":
        view = view[view["category"] == category]
    if district_filter != "Tümü":
        view = view[view["district"] == district_filter]
    if period != "Tümü":
        days = {"Son 24 saat": 1, "Son 7 gün": 7, "Son 30 gün": 30}[period]
        view = view[view["published_dt"] >= now - timedelta(days=days)]
    if imp_filter:
        view = view[view["importance"].isin(imp_filter)]

    events = cluster_events(view, window_hours=window_hours)

    st.subheader(f"Birleştirilmiş olay dosyaları · {len(events)} olay ({len(view)} içerikten)")

    if events:
        d_col1, d_col2 = st.columns(2)
        with d_col1:
            csv = view.drop(columns=["published_dt"], errors="ignore").to_csv(index=False).encode("utf-8-sig")
            st.download_button("⬇️ Ham haber CSV indir", csv, "ankara_haberleri_v02.csv", "text/csv", use_container_width=True)
        with d_col2:
            if st.button("📄 Yönetici PDF raporu oluştur", use_container_width=True):
                try:
                    pdf_bytes = build_executive_pdf(events, period)
                    st.session_state["pdf_report_bytes"] = pdf_bytes
                except Exception as e:
                    st.error(f"PDF üretilemedi: {e}")
            if "pdf_report_bytes" in st.session_state:
                st.download_button(
                    "⬇️ PDF raporunu indir",
                    data=st.session_state["pdf_report_bytes"],
                    file_name=f"ankara_gundem_raporu_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf",
                    mime="application/pdf",
                    use_container_width=True
                )

        for ev in events[:120]:
            badge_map = {
                "Kritik": "🔴 Kritik",
                "Önemli": "🟠 Önemli",
                "Takip edilmeli": "🟡 Takip edilmeli",
                "Bilgilendirme": "🔵 Bilgilendirme",
            }
            imp_badge = badge_map.get(ev["importance"], ev["importance"])
            loc_label = ev["district"] if not ev["neighborhoods"] else f"{ev['district']} · {', '.join(ev['neighborhoods'])}"
            first_str = ev["first_dt"].strftime("%d.%m.%Y %H:%M") if pd.notna(ev["first_dt"]) else "—"
            last_str = ev["last_dt"].strftime("%d.%m.%Y %H:%M") if pd.notna(ev["last_dt"]) else "—"

            with st.container(border=True):
                top_left, top_right = st.columns([4, 1])
                with top_left:
                    st.markdown(f"### {ev['title']}")
                    st.caption(
                        f"**{imp_badge}**  ·  Konu: **{ev['category']}**  ·  "
                        f"Bölge: **{loc_label}**  ·  **{ev['source_count']} kaynak** ({ev['article_count']} kayıt)"
                    )
                with top_right:
                    st.caption(f"İlk: {first_str}\nSon: {last_str}")

                st.write(f"**Kısa özet / Son gelişme:** {ev['latest_summary'][:550]}{'…' if len(ev['latest_summary']) > 550 else ''}")

                with st.expander(f"Olay ayrıntıları, kaynaklar ve bağlantılar ({ev['article_count']} kayıt)"):
                    st.markdown(f"**Etkilenen ilçe ve mahalleler:** {loc_label}")
                    st.markdown(f"**İlk haber yayınlanma zamanı:** {first_str}")
                    st.markdown(f"**Son gelişme zamanı:** {last_str}")
                    st.markdown(f"**Yayımlayan kaynaklar ({ev['source_count']}):** {', '.join(ev['sources_list']) or '—'}")
                    st.divider()
                    for art in sorted(ev["articles"], key=lambda x: x["published"], reverse=True):
                        st.markdown(f"- **[{art['source']}]** ({art['channel_type']} · {art['published']}) — {art['title']}")
                        if art["url"]:
                            st.markdown(f"  ↳ [Orijinal bağlantıya git]({art['url']})")
    else:
        st.warning("Seçtiğiniz filtrelerle eşleşen olay bulunamadı.")

    st.divider()
    st.caption(
        "Uyarı: Bu sürüm (v0.2.1) kural ve metin benzerliği tabanlı ücretsiz ön analiz sunar; "
        "kritik gelişmeler mutlaka birincil ve resmî kaynaklardan teyit edilmelidir."
    )


if __name__ == "__main__":
    main()
