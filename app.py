import streamlit as st
import feedparser
import sqlite3
import pandas as pd
import requests
import hashlib
import re
import os
import json
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from email.utils import parsedate_to_datetime
from difflib import SequenceMatcher
from fpdf import FPDF

APP_VERSION = "v0.4.1"
APP_TITLE = f"Ankara Medya ve Gündem Takip · {APP_VERSION}"
DB_PATH = "ankara_medya.db"

DEFAULT_TERMS = {
    "Valilik ve yönetim": ["Ankara Valiliği", "Ankara Valisi", "Ankara kaymakamlık"],
    "Güvenlik ve asayiş": ["Ankara Emniyet Müdürlüğü", "Ankara asayiş", "Ankara operasyon",
        "Ankara uyuşturucu", "Ankara terör", "Ankara jandarma", "Ankara cinayet",
        "Ankara gözaltı", "silahlı saldırı", "hırsızlık"],
    "Şehir ve kamu hizmetleri": ["Ankara trafik", "Ankara ulaşım", "Ankara su kesintisi",
        "Ankara elektrik kesintisi", "Ankara belediye", "Ankara altyapı",
        "ASKİ", "Başkent Elektrik", "EGO", "metro arıza"],
    "Afet ve acil durum": ["Ankara yangın", "Ankara kaza", "Ankara deprem",
        "Ankara sel", "Ankara fırtına", "Ankara AFAD", "patlama", "çökme"],
    "Kamuoyu ve sosyal gündem": ["Ankara gündem", "Ankara'da tepki", "Ankara protesto",
        "Ankara mağduriyet", "Ankara sosyal medya"],
}

ANKARA_DISTRICTS = ["Altındağ","Ayaş","Bala","Beypazarı","Çamlıdere","Çankaya","Çubuk",
    "Elmadağ","Etimesgut","Evren","Gölbaşı","Güdül","Haymana","Kahramankazan","Kalecik",
    "Keçiören","Kızılcahamam","Mamak","Nallıhan","Polatlı","Pursaklar","Sincan",
    "Şereflikoçhisar","Yenimahalle"]

CRITICAL_KEYWORDS = ["ölü","vefat","can kaybı","patlama","büyük yangın","tahliye","deprem",
    "sel","terör","acil durum","sokağa çıkma","kritik","büyük kaza","cinayet","rehin","sabotaj"]
IMPORTANT_KEYWORDS = ["yaralı","yangın","kaza","kesinti","su kesintisi","elektrik kesintisi",
    "operasyon","gözaltı","tutuklama","protesto","uyarı","valilik","emniyet",
    "trafik kilit","ulaşım aksadı","afad"]
MONITOR_KEYWORDS = ["soruşturma","inceleme","açıklama","toplantı","duyuru","bakım",
    "çalışma","tepki","iddia","planlanıyor","rapor"]

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search?q={query}&hl=tr&gl=TR&ceid=TR:tr"
IMPORTANCE_LEVELS = ["Kritik", "Önemli", "Takip edilmeli", "Bilgilendirme"]
IMPORTANCE_RANK = {"Kritik": 0, "Önemli": 1, "Takip edilmeli": 2, "Bilgilendirme": 3}

AI_SYSTEM_PROMPT = """Sen Ankara merkezli bir haber editörüsün. Verilen haberleri 4 önem grubuna ayır.

Gruplar:
- "Kritik": Can kaybı, ağır yaralanma, patlama, büyük yangın, deprem, sel, terör, rehin, tahliye, acil durum.
- "Önemli": Yaralanmalı kaza, ciddi yangın, emniyet operasyonu, gözaltı/tutuklama, geniş kesinti, resmi açıklama, büyük protesto.
- "Takip edilmeli": Soruşturma, inceleme, iddia, rutin duyuru, toplantı, planlama.
- "Bilgilendirme": Rutin haberler, tanıtım, kültürel etkinlik.

Kurallar: Sadece verilen başlık/özete bak. "reason" en fazla 12 kelime. Yanıt SADECE JSON array:
[{"id":"...","importance":"...","reason":"..."}]"""

st.set_page_config(page_title=APP_TITLE, page_icon="📰", layout="wide")


# ========== VERİTABANI ==========
def _secret(name, default=""):
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default


USE_PG = bool(_secret("SUPABASE_DB_URL", ""))
PH = "%s" if USE_PG else "?"


def db():
    if USE_PG:
        import psycopg2
        conn = psycopg2.connect(st.secrets["SUPABASE_DB_URL"])
        conn.autocommit = True
    else:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)

    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS articles (
            article_id TEXT PRIMARY KEY, title TEXT, source TEXT,
            channel_type TEXT DEFAULT 'Haber', published TEXT, url TEXT,
            summary TEXT, matched_terms TEXT, category TEXT,
            district TEXT DEFAULT 'Belirtilmemiş', neighborhoods TEXT DEFAULT '',
            importance TEXT DEFAULT 'Bilgilendirme', collected_at TEXT,
            ai_importance TEXT, ai_reason TEXT, ai_model TEXT, ai_processed_at TEXT
        )""")

    if USE_PG:
        cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='articles'")
        existing = {r[0] for r in cur.fetchall()}
    else:
        cur.execute("PRAGMA table_info(articles)")
        existing = {r[1] for r in cur.fetchall()}

    migrations = {
        "channel_type": "TEXT DEFAULT 'Haber'",
        "district": "TEXT DEFAULT 'Belirtilmemiş'",
        "neighborhoods": "TEXT DEFAULT ''",
        "importance": "TEXT DEFAULT 'Bilgilendirme'",
        "ai_importance": "TEXT", "ai_reason": "TEXT",
        "ai_model": "TEXT", "ai_processed_at": "TEXT",
    }
    for col, coldef in migrations.items():
        if col not in existing:
            cur.execute(f"ALTER TABLE articles ADD COLUMN {col} {coldef}")

    if not USE_PG:
        conn.commit()
    cur.close()
    return conn


def _insert_sql():
    cols = ("article_id,title,source,channel_type,published,url,summary,"
            "matched_terms,category,district,neighborhoods,importance,collected_at")
    placeholders = ",".join([PH] * 13)
    if USE_PG:
        return f"INSERT INTO articles ({cols}) VALUES ({placeholders}) ON CONFLICT (article_id) DO NOTHING"
    return f"INSERT OR IGNORE INTO articles ({cols}) VALUES ({placeholders})"


# ========== YARDIMCILAR ==========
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


def clean_html(v):
    v = re.sub(r"<[^>]+>", " ", v or "")
    return re.sub(r"\s+", " ", v).strip()


def article_key(url, title):
    raw = (url or title or "").strip().lower()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def turkish_lower(s):
    return (s or "").replace("İ", "i").replace("I", "ı").lower()


def detect_channel_type(url, label=""):
    u, l = (url or "").lower(), turkish_lower(label)
    if "youtube.com" in u or "youtu.be" in u or "youtube" in l: return "YouTube"
    if "t.me" in u or "telegram" in l: return "Telegram"
    if "bsky.app" in u or "bluesky" in l: return "Bluesky"
    if "mastodon" in u: return "Mastodon"
    if any(x in u for x in ["x.com", "twitter.com"]) or "/twitter/" in u or "/x/" in u \
       or any(x in l for x in ["x ·", "x/", "twitter"]):
        return "X (Twitter)"
    if "rsshub" in u: return "RSS Köprüsü"
    return "Haber"


def extract_locations(text):
    t = text or ""
    found = []
    for d in ANKARA_DISTRICTS:
        if re.search(rf"\b{re.escape(d)}(?:'|’|\w)*", t, flags=re.IGNORECASE):
            found.append(d)
    loc = re.findall(
        r"\b([A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+){0,2})\s+"
        r"(?:Mahallesi|Mah\.|Caddesi|Cad\.|Bulvarı|Blv\.|Meydanı|Köprüsü|Kavşağı)\b",
        t, flags=re.IGNORECASE)
    neigh = []
    for m in loc:
        p = m.strip()
        if p and turkish_lower(p) not in {turkish_lower(x) for x in neigh}:
            neigh.append(p)
    return (found[0] if found else "Belirtilmemiş"), ", ".join(neigh[:6])


def classify_importance_rule(title, summary, category):
    text = turkish_lower(f"{title} {summary}")
    score = 0
    for kw in CRITICAL_KEYWORDS:
        if turkish_lower(kw) in text: score += 4
    for kw in IMPORTANT_KEYWORDS:
        if turkish_lower(kw) in text: score += 2
    for kw in MONITOR_KEYWORDS:
        if turkish_lower(kw) in text: score += 1
    if category in ("Afet ve acil durum", "Güvenlik ve asayiş"): score += 1
    if score >= 4: return "Kritik"
    if score >= 2: return "Önemli"
    if score >= 1: return "Takip edilmeli"
    return "Bilgilendirme"


# ========== AI ==========
def _ai_call_openai(api_key, model, messages, base_url=None):
    from openai import OpenAI
    client = OpenAI(api_key=api_key, base_url=base_url or None)
    r = client.chat.completions.create(
        model=model, messages=messages, temperature=0.1,
        response_format={"type": "json_object"})
    return r.choices[0].message.content


def _ai_call_anthropic(api_key, model, messages):
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    sys_prompt = next((m["content"] for m in messages if m["role"] == "system"), "")
    user_msgs = [m for m in messages if m["role"] != "system"]
    r = client.messages.create(
        model=model, system=sys_prompt, max_tokens=2000,
        messages=[{"role": m["role"], "content": m["content"]} for m in user_msgs])
    return r.content[0].text


def ai_classify_batch(provider, api_key, model, base_url, rows):
    payload = [{"id": r[0], "title": (r[1] or "")[:300],
                "summary": (r[2] or "")[:700],
                "category": r[3] or "", "district": r[4] or ""} for r in rows]
    messages = [
        {"role": "system", "content": AI_SYSTEM_PROMPT},
        {"role": "user", "content": "Haberler:\n" + json.dumps(payload, ensure_ascii=False)},
    ]
    raw = _ai_call_anthropic(api_key, model, messages) if provider == "anthropic" \
          else _ai_call_openai(api_key, model, messages, base_url=base_url)

    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(raw)
    except Exception:
        m = re.search(r"\[.*\]", raw, re.DOTALL)
        if not m: raise ValueError("AI JSON döndürmedi")
        data = json.loads(m.group(0))
    if isinstance(data, dict):
        data = data.get("items") or data.get("results") or []

    out = []
    for it in data:
        imp = it.get("importance", "Bilgilendirme")
        if imp not in IMPORTANCE_LEVELS: imp = "Bilgilendirme"
        out.append((it.get("id"), imp, (it.get("reason") or "")[:200]))
    return out


def ai_process_pending(provider, api_key, model, base_url=None,
                       batch_size=10, max_articles=100, progress_cb=None):
    conn = db()
    cur = conn.cursor()
    cur.execute(f"""SELECT article_id, title, summary, category, district
                    FROM articles
                    WHERE ai_importance IS NULL OR ai_importance = ''
                    ORDER BY published DESC LIMIT {PH}""", (max_articles,))
    rows = cur.fetchall()
    cur.close()
    if not rows:
        conn.close(); return 0, []

    processed, errors = 0, []
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i+batch_size]
        try:
            results = ai_classify_batch(provider, api_key, model, base_url, batch)
            cur = conn.cursor()
            now = datetime.now(timezone.utc).isoformat()
            for art_id, imp, reason in results:
                if not art_id: continue
                cur.execute(f"""UPDATE articles SET ai_importance={PH}, ai_reason={PH},
                                ai_model={PH}, ai_processed_at={PH} WHERE article_id={PH}""",
                            (imp, reason, model, now, art_id))
                processed += 1
            cur.close()
            if not USE_PG: conn.commit()
        except Exception as e:
            errors.append(f"Batch {i//batch_size+1}: {e}")
        if progress_cb:
            progress_cb((i+batch_size)/len(rows))
    conn.close()
    return processed, errors


# ========== TOPLAMA (İYİLEŞTİRİLMİŞ) ==========
def fetch_feed(url, label=None, timeout=30, retries=2):
    """RSS çek. Retry + gerçek tarayıcı UA + daha iyi hata mesajı."""
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/122.0 Safari/537.36 AnkaraMedyaTakip/" + APP_VERSION),
        "Accept": "application/rss+xml, application/xml, application/atom+xml, text/xml, */*",
        "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.8",
    }
    last_err = None
    for attempt in range(retries):
        try:
            r = requests.get(url, headers=headers, timeout=timeout,
                             allow_redirects=True)
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            if len(r.content) < 80:
                raise ValueError(f"Yanıt çok kısa ({len(r.content)} byte)")
            parsed = feedparser.parse(r.content)
            if not parsed.entries and not parsed.feed:
                raise ValueError("RSS ayrıştırılamadı (boş içerik)")
            items = []
            for e in parsed.entries:
                src = label or (e.get("source") or {}).get("title") or parsed.feed.get("title") or "Bilinmeyen"
                link = e.get("link", "")
                items.append({
                    "article_id": article_key(link, e.get("title", "")),
                    "title": clean_html(e.get("title", "Başlıksız")),
                    "source": src, "published": parse_date(e), "url": link,
                    "summary": clean_html(e.get("summary", "") or e.get("description", ""))[:2500],
                })
            return items, None
        except Exception as ex:
            last_err = ex
            if attempt < retries - 1:
                time.sleep(1.5)
    return [], f"{type(last_err).__name__}: {str(last_err)[:200]}"


def default_terms_list():
    return [(c, t.strip()) for c, ts in DEFAULT_TERMS.items() for t in ts if t.strip()]


def google_query(term):
    return GOOGLE_NEWS_RSS.format(query=quote(term))


def collect(active_terms, extra_feeds, require_match=True):
    """require_match=True ise Google News sonuçlarında kelime eşleşmeyenleri ATLA."""
    conn = db()
    new_count, errors, collected, targets = 0, [], [], []
    skipped_no_match = 0

    for cat, term in active_terms:
        targets.append((google_query(term), f"Google · {cat}", cat, term, "Haber",
                        True))  # is_google=True

    for line in (extra_feeds or "").splitlines():
        line = line.strip()
        if not line: continue
        if "|" in line:
            lbl, u = [p.strip() for p in line.split("|", 1)]
        else:
            lbl, u = "Ek Kaynak", line
        if u.startswith("http"):
            targets.append((u, lbl, "Sosyal ve açık kaynak", "", detect_channel_type(u, lbl),
                            False))  # is_google=False

    all_terms = [t for _, t in active_terms]

    for url, label, cat, term, ch, is_google in targets:
        items, err = fetch_feed(url, label)
        if err:
            errors.append(f"{label}: {err}")
            continue
        for it in items:
            raw = f"{it['title']} {it['summary']}"
            hay = turkish_lower(raw)
            matched = [t for t in all_terms if turkish_lower(t) in hay]

            # Google News için: eşleşme yoksa atla (yanlış pozitifleri önle)
            if require_match and is_google and not matched:
                skipped_no_match += 1
                continue

            dist, neigh = extract_locations(raw)
            it.update({
                "channel_type": ch,
                "matched_terms": ", ".join(dict.fromkeys(matched)),
                "category": cat, "district": dist, "neighborhoods": neigh,
                "importance": classify_importance_rule(it["title"], it["summary"], cat),
                "collected_at": datetime.now(timezone.utc).isoformat(),
            })
            collected.append(it)

    sql = _insert_sql()
    cur = conn.cursor()
    for it in collected:
        cur.execute(sql, (it["article_id"], it["title"], it["source"], it["channel_type"],
            it["published"], it["url"], it["summary"], it["matched_terms"],
            it["category"], it["district"], it["neighborhoods"],
            it["importance"], it["collected_at"]))
        new_count += cur.rowcount
    cur.close()
    if not USE_PG: conn.commit()
    conn.close()
    return new_count, errors, skipped_no_match


def load_articles():
    conn = db()
    df = pd.read_sql_query("SELECT * FROM articles ORDER BY published DESC", conn)
    conn.close()
    if df.empty: return df
    df["published_dt"] = pd.to_datetime(df["published"], errors="coerce", utc=True)
    for col, default in [("district","Belirtilmemiş"),("neighborhoods",""),
                         ("importance","Bilgilendirme"),("channel_type","Haber"),
                         ("matched_terms",""),("ai_importance",""),("ai_reason","")]:
        if col in df.columns: df[col] = df[col].fillna(default)
        else: df[col] = default
    df["final_importance"] = df.apply(
        lambda r: r["ai_importance"] if r["ai_importance"] in IMPORTANCE_LEVELS else r["importance"], axis=1)
    df["final_reason"] = df.apply(
        lambda r: r["ai_reason"] if r["ai_importance"] in IMPORTANCE_LEVELS else "", axis=1)
    return df


# ========== OLAY BİRLEŞTİRME ==========
def normalize_title_tokens(title):
    t = re.sub(r"[-|–—]+\s*[^-|–—]+$", "", title or "")
    t = re.sub(r"[^\w\sçğıöşüÇĞİÖŞÜ]", " ", turkish_lower(t))
    stop = {"ankara","da","de","ta","te","ve","ile","icin","için","bir","bu","son",
            "dakika","yeni","aciklama","açıklama","haberi","haberleri","duyuruldu",
            "yapildi","yapıldı","olan","olarak","daha","gibi","kadar"}
    toks = [w for w in t.split() if len(w) > 2 and w not in stop]
    return set(toks), " ".join(toks)


def titles_similar(t1, t2):
    s1, n1 = normalize_title_tokens(t1)
    s2, n2 = normalize_title_tokens(t2)
    if not s1 or not s2: return False
    overlap = len(s1 & s2) / max(1, min(len(s1), len(s2)))
    ratio = SequenceMatcher(None, n1, n2).ratio()
    return overlap >= 0.45 or ratio >= 0.50


def cluster_events(df, window_hours=12):
    if df.empty: return []
    sdf = df.sort_values("published_dt", ascending=True).reset_index(drop=True)
    clusters = []
    buckets = {}
    for _, row in sdf.iterrows():
        key = (row["category"] or "Diğer", row["district"] or "Belirtilmemiş")
        buckets.setdefault(key, []).append(row)

    for (cat, dist), rows in buckets.items():
        local_clusters = []
        for row in rows:
            dt, title = row["published_dt"], row["title"] or ""
            found = None
            for cl in local_clusters:
                if pd.notna(dt) and pd.notna(cl["last_dt"]):
                    if abs((dt - cl["last_dt"]).total_seconds()) > window_hours*3600:
                        continue
                if titles_similar(title, cl["anchor_title"]):
                    found = cl; break

            entry = {"source": row["source"], "channel_type": row["channel_type"],
                "url": row["url"], "published": row["published"], "title": row["title"],
                "summary": row["summary"], "importance": row["final_importance"],
                "reason": row["final_reason"]}

            if found is None:
                neigh = [x.strip() for x in (row["neighborhoods"] or "").split(",") if x.strip()]
                cl = {"event_id": f"EVT-{len(clusters)+len(local_clusters)+1:04d}",
                    "title": row["title"], "anchor_title": row["title"],
                    "category": cat, "district": dist, "neighborhoods": neigh,
                    "importance": row["final_importance"], "first_dt": dt, "last_dt": dt,
                    "latest_summary": row["summary"] or row["title"],
                    "latest_reason": row["final_reason"], "articles": [entry]}
                local_clusters.append(cl)
            else:
                found["articles"].append(entry)
                if pd.notna(dt):
                    if pd.isna(found["first_dt"]) or dt < found["first_dt"]:
                        found["first_dt"] = dt
                    if pd.isna(found["last_dt"]) or dt >= found["last_dt"]:
                        found["last_dt"] = dt
                        found["title"] = row["title"]
                        found["latest_summary"] = row["summary"] or row["title"]
                        if row["final_reason"]: found["latest_reason"] = row["final_reason"]
                if IMPORTANCE_RANK.get(row["final_importance"],9) < IMPORTANCE_RANK.get(found["importance"],9):
                    found["importance"] = row["final_importance"]
                ex = {turkish_lower(x) for x in found["neighborhoods"]}
                for n in [x.strip() for x in (row["neighborhoods"] or "").split(",") if x.strip()]:
                    if turkish_lower(n) not in ex:
                        found["neighborhoods"].append(n); ex.add(turkish_lower(n))
        clusters.extend(local_clusters)

    for cl in clusters:
        uniq = {a["source"] for a in cl["articles"] if a.get("source")}
        cl["source_count"] = len(uniq)
        cl["article_count"] = len(cl["articles"])
        cl["sources_list"] = sorted(uniq)
        cl["channels"] = sorted({a["channel_type"] for a in cl["articles"]})
    clusters.sort(key=lambda c: (IMPORTANCE_RANK.get(c["importance"],9),
        -(c["last_dt"].timestamp() if pd.notna(c["last_dt"]) else 0)))
    return clusters


# ========== PDF ==========
def find_unicode_font():
    for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
              "C:\\Windows\\Fonts\\arial.ttf"]:
        if os.path.exists(p): return p
    return None


def build_executive_pdf(events, period_label, ai_used=False):
    pdf = FPDF(); pdf.set_auto_page_break(auto=True, margin=14); pdf.add_page()
    W = pdf.w - pdf.l_margin - pdf.r_margin
    fp = find_unicode_font()
    if fp:
        pdf.add_font("TR", "", fp); font = "TR"
        safe = lambda s: str(s or "")
    else:
        font = "Helvetica"
        tr = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
        safe = lambda s: str(s or "").translate(tr)

    def wr(txt, n=160):
        c = re.sub(r"\s+", " ", str(txt or "")).strip()
        c = re.sub(r"(\S{35})", r"\1 ", c)
        return safe(c[:n])

    pdf.set_font(font, size=16); pdf.set_x(pdf.l_margin)
    pdf.cell(W, 10, wr(f"ANKARA YONETICI GUNDEM RAPORU ({APP_VERSION})", 90), ln=True)
    pdf.set_font(font, size=9); pdf.set_x(pdf.l_margin)
    now_str = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m.%Y %H:%M")
    pdf.cell(W, 6, wr(f"Olusturulma: {now_str} | Donem: {period_label} | Olay: {len(events)}"
                     f" | AI: {'AKTIF' if ai_used else 'KURAL TABANLI'}", 140), ln=True)
    pdf.ln(2)

    pdf.set_font(font, size=10); pdf.cell(W, 6, "ONEM DAGILIMI", ln=True)
    pdf.set_font(font, size=9)
    for lvl in IMPORTANCE_LEVELS:
        n = sum(1 for e in events if e["importance"] == lvl)
        pdf.cell(W, 5, wr(f"  {lvl}: {n} olay"), ln=True)
    pdf.ln(3)

    for lvl in IMPORTANCE_LEVELS:
        grp = [e for e in events if e["importance"] == lvl]
        if not grp: continue
        pdf.set_font(font, size=12); pdf.set_x(pdf.l_margin)
        pdf.cell(W, 8, wr(f"{lvl.upper()} ({len(grp)} olay)", 80), ln=True)
        pdf.ln(1)
        for i, ev in enumerate(grp[:15], start=1):
            loc = ev["district"]
            if ev["neighborhoods"]: loc += f" ({', '.join(ev['neighborhoods'][:3])})"
            first = ev["first_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["first_dt"]) else "-"
            last  = ev["last_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["last_dt"]) else "-"

            pdf.set_font(font, size=10); pdf.set_x(pdf.l_margin)
            pdf.multi_cell(W, 5.5, wr(f"{i}. {ev['title']}", 130))
            pdf.set_font(font, size=8.5); pdf.set_x(pdf.l_margin)
            pdf.multi_cell(W, 5, wr(f"Konu: {ev['category']} | Bolge: {loc} | Ilk: {first} - Son: {last} | "
                                    f"Kaynak: {ev['source_count']} ({', '.join(ev['channels'])})", 200))
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(W, 5, wr(f"Gelisme: {ev['latest_summary']}", 260))
            if ev.get("latest_reason"):
                pdf.set_x(pdf.l_margin)
                pdf.multi_cell(W, 5, wr(f"Degerlendirme: {ev['latest_reason']}", 160))
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(W, 5, wr(f"Kaynaklar: {', '.join(ev['sources_list'][:8])}", 220))
            pdf.ln(2.5)
        pdf.ln(2)

    out = pdf.output()
    return bytes(out) if isinstance(out, (bytes, bytearray)) else str(out).encode("latin-1","replace")


# ========== ANA ==========
def main():
    st.title("📰 Ankara Medya ve Gündem Takip")
    st.caption(f"{APP_VERSION} · AI önem analizi · olay birleştirme · sosyal medya · PDF rapor")
    if USE_PG:
        st.success("🟢 Kalıcı veritabanı: Supabase (PostgreSQL) bağlı")
    else:
        st.info("🟡 Yerel SQLite kullanılıyor — kalıcılık için Secrets'a `SUPABASE_DB_URL` ekleyin.")

    base_terms = default_terms_list()
    base_map = {turkish_lower(t): (c, t) for c, t in base_terms}

    with st.sidebar:
        st.header("Kontrol paneli")
        auto = st.toggle("Otomatik yenileme", value=False)
        interval = st.selectbox("Aralık", [5,10,15,30,60], index=1, func:=None or (lambda x: f"{x} dk")) if False else \
                   st.selectbox("Aralık", [5,10,15,30,60], index=1, format_func=lambda x: f"{x} dk")
        if auto:
            try:
                from streamlit_autorefresh import st_autorefresh
                st_autorefresh(interval=interval*60*1000, key="ar")
            except Exception:
                st.warning("streamlit-autorefresh yüklü değil.")

        st.divider()
        st.subheader("Anahtar kelimeler")
        terms_text = st.text_area("Her satıra bir ifade",
                                  value="\n".join(t for _, t in base_terms), height=180)
        require_match = st.checkbox("Anahtar kelime eşleşmeyenleri ele (Google)",
            value=True,
            help="Google News sonuçlarında aktif kelime geçmiyorsa kaydetmez. Önerilir.")

        st.divider()
        st.subheader("Sosyal / açık kaynak RSS")
        st.caption("Format: `Etiket | URL`")
        extra_feeds = st.text_area("Ek RSS URL",
            placeholder=("X · Emniyet | https://rsshub.app/twitter/user/ankaramed\n"
                         "YouTube | https://www.youtube.com/feeds/videos.xml?channel_id=XXX\n"
                         "Telegram · AFAD | https://rsshub.app/telegram/channel/AFAD"),
            height=110)
        with st.expander("💡 RSSHub çalışmıyorsa"):
            st.markdown("""
**Alternatif mirror'lar** (URL'de `rsshub.app` yerine deneyin):
- `https://rsshub.rssforever.com`
- `https://rsshub.pseudoyu.com`
- `https://rsshub.ktachibana.party`

**YouTube kanal ID'si bulmak:** Kanal sayfası → sağ tık → "Sayfa kaynağını görüntüle" → `channel_id` arayın.

**X (Twitter):** Resmî API ücretlidir, RSSHub köprüsü gerekir.
""")

        test_button = st.button("🧪 Kaynakları test et", use_container_width=True,
            help="Tüm RSS kaynaklarını dener, hangisi çalışıyor / hangisi hata veriyor gösterir")

        st.divider()
        st.subheader("🤖 Yapay Zekâ")
        ai_provider = st.selectbox("Sağlayıcı",
            ["Yok (kural tabanlı)", "OpenAI", "Anthropic (Claude)", "Google Gemini", "Ollama (yerel)"])
        defaults = {"OpenAI":"gpt-4o-mini","Anthropic (Claude)":"claude-3-5-haiku-latest",
                    "Google Gemini":"gemini-1.5-flash","Ollama (yerel)":"llama3.1"}
        ai_model = st.text_input("Model", value=defaults.get(ai_provider,"")) \
                   if ai_provider != "Yok (kural tabanlı)" else ""
        base_url = "https://generativelanguage.googleapis.com/v1beta/openai/" if ai_provider=="Google Gemini" \
                   else ("http://localhost:11434/v1" if ai_provider=="Ollama (yerel)" else "")

        secret_map = {"OpenAI":"OPENAI_API_KEY","Anthropic (Claude)":"ANTHROPIC_API_KEY",
                      "Google Gemini":"GEMINI_API_KEY"}
        ai_key = ""
        if ai_provider in secret_map:
            ai_key = _secret(secret_map[ai_provider], "")
            if ai_key:
                st.success(f"✅ {ai_provider} anahtarı Secrets'tan yüklendi")
            else:
                ai_key = st.text_input("API anahtarı", type="password",
                    help=f"Streamlit Secrets'a `{secret_map[ai_provider]}` ekleyin")
        ai_enabled = ai_provider != "Yok (kural tabanlı)" and (ai_key or ai_provider == "Ollama (yerel)")

        st.divider()
        window_hours = st.slider("Olay birleştirme penceresi (saat)", 3, 48, 12, 3)

        scan_button = st.button("🔎 Şimdi tara", type="primary", use_container_width=True)
        ai_button = st.button("🤖 AI ile analiz et", use_container_width=True, disabled=not ai_enabled)

    active_terms, seen = [], set()
    for line in terms_text.splitlines():
        t = line.strip()
        if not t: continue
        cf = turkish_lower(t)
        if cf in seen: continue
        seen.add(cf)
        active_terms.append(base_map.get(cf, ("Özel anahtar kelime", t)))

    # ---- TEST BUTONU ----
    if test_button:
        st.subheader("🧪 Kaynak test sonuçları")
        st.caption("Bu işlem hiçbir şey kaydetmez, sadece kaynakları dener.")
        with st.spinner("Kaynaklar test ediliyor..."):
            results = []
            # Google News örnek
            if active_terms:
                _, t0 = active_terms[0]
                items, err = fetch_feed(google_query(t0), "Test Google")
                results.append(("Google Haberler", t0, len(items), err))
            # Ek RSS kaynaklar
            for line in (extra_feeds or "").splitlines():
                line = line.strip()
                if not line: continue
                if "|" in line:
                    lbl, u = [p.strip() for p in line.split("|",1)]
                else:
                    lbl, u = "Ek", line
                if not u.startswith("http"): continue
                items, err = fetch_feed(u, lbl)
                results.append((lbl, u, len(items), err))
        if not results:
            st.warning("Test edilecek kaynak yok. Anahtar kelime veya RSS URL girin.")
        else:
            for lbl, u, n, err in results:
                short_u = u if len(u) < 90 else u[:87] + "..."
                if err:
                    st.error(f"❌ **{lbl}** — `{err}`\n\nURL: `{short_u}`")
                elif n == 0:
                    st.warning(f"⚠️ **{lbl}** — Bağlantı başarılı ama içerik yok.\n\nURL: `{short_u}`")
                else:
                    st.success(f"✅ **{lbl}** — {n} öğe alındı.\n\nURL: `{short_u}`")
        st.divider()

    # ---- TARAMA ----
    if scan_button:
        with st.spinner("Kaynaklar taranıyor..."):
            cnt, errs, skipped = collect(active_terms, extra_feeds, require_match=require_match)
        msg = f"{cnt} yeni içerik kaydedildi."
        if skipped > 0:
            msg += f" ({skipped} alakasız Google sonucu elendi.)"
        st.success(msg)
        if errs:
            with st.expander(f"⚠️ {len(errs)} kaynak hatası — tıklayın"):
                for e in errs[:50]: st.write("• " + e)

    # ---- AI ----
    if ai_button:
        prov_map = {"OpenAI":"openai","Anthropic (Claude)":"anthropic",
                    "Google Gemini":"openai","Ollama (yerel)":"openai"}
        prog = st.progress(0.0, text="AI analiz ediliyor...")
        with st.spinner("AI haberleri sınıflandırıyor..."):
            done, errs = ai_process_pending(prov_map[ai_provider], ai_key, ai_model,
                base_url or None, progress_cb=lambda p: prog.progress(min(p,1.0)))
        prog.empty()
        st.success(f"{done} haber AI ile sınıflandırıldı.")
        if errs:
            with st.expander(f"{len(errs)} hata"):
                for e in errs[:20]: st.write("• " + e)

    df = load_articles()
    if df.empty:
        st.info("Henüz kayıt yok. Sol menüden **🔎 Şimdi tara**'ya basın."); return

    now = datetime.now(timezone.utc)
    recent = df[df["published_dt"] >= now - timedelta(days=1)]
    ai_count = int((df["ai_importance"].fillna("") != "").sum())

    c1,c2,c3,c4,c5 = st.columns(5)
    c1.metric("Ham kayıt", f"{len(df):,}")
    c2.metric("Son 24s", f"{len(recent):,}")
    c3.metric("Kritik", f"{int((df['final_importance']=='Kritik').sum()):,}")
    c4.metric("Kaynak", f"{df['source'].nunique():,}")
    c5.metric("AI analizli", f"{ai_count:,}")

    st.divider()
    f1,f2,f3,f4 = st.columns([2,1,1,1])
    search = f1.text_input("Ara", placeholder="Keçiören, kesinti, operasyon...")
    category = f2.selectbox("Konu", ["Tümü"] + sorted(df["category"].dropna().unique()))
    dist_f = f3.selectbox("İlçe", ["Tümü"] + sorted(df["district"].dropna().unique()))
    period = f4.selectbox("Zaman", ["Tümü","Son 24 saat","Son 7 gün","Son 30 gün"])

    oc1, oc2 = st.columns([1, 2])
    only_matched_view = oc1.checkbox("Sadece anahtar kelime eşleşenler", value=False,
        help="Toplanmış tüm haberler içinden yalnızca aktif kelimelerin geçtiği olanları göster")
    imp_filter = oc2.multiselect("Önem", IMPORTANCE_LEVELS, default=IMPORTANCE_LEVELS)
    social_only = st.checkbox("Sadece sosyal medya", value=False)

    view = df.copy()
    if only_matched_view and active_terms:
        active_words = [turkish_lower(t) for _, t in active_terms]
        def _m(row):
            blob = turkish_lower(f"{row.get('title','')} {row.get('summary','')} {row.get('matched_terms','')}")
            return any(w in blob for w in active_words)
        view = view[view.apply(_m, axis=1)]
    if search:
        m = (view["title"].fillna("").str.contains(search, case=False, regex=False) |
             view["summary"].fillna("").str.contains(search, case=False, regex=False) |
             view["district"].fillna("").str.contains(search, case=False, regex=False) |
             view["neighborhoods"].fillna("").str.contains(search, case=False, regex=False))
        view = view[m]
    if category != "Tümü": view = view[view["category"]==category]
    if dist_f != "Tümü": view = view[view["district"]==dist_f]
    if period != "Tümü":
        d = {"Son 24 saat":1,"Son 7 gün":7,"Son 30 gün":30}[period]
        view = view[view["published_dt"] >= now - timedelta(days=d)]
    if imp_filter: view = view[view["final_importance"].isin(imp_filter)]
    if social_only: view = view[~view["channel_type"].isin(["Haber"])]

    events = cluster_events(view, window_hours)
    st.subheader(f"🧩 Birleştirilmiş olaylar · {len(events)} olay / {len(view)} içerik")

    if events:
        d1, d2 = st.columns(2)
        with d1:
            csv = view.drop(columns=["published_dt"], errors="ignore").to_csv(index=False).encode("utf-8-sig")
            st.download_button("⬇️ CSV indir", csv, "ankara_haberler.csv", "text/csv", use_container_width=True)
        with d2:
            if st.button("📄 Yönetici PDF raporu oluştur", use_container_width=True):
                try:
                    st.session_state["pdf_report_bytes"] = build_executive_pdf(
                        events, period, ai_used=ai_count>0)
                except Exception as e:
                    st.error(f"PDF hatası: {e}")
            if "pdf_report_bytes" in st.session_state:
                st.download_button("⬇️ PDF indir", st.session_state["pdf_report_bytes"],
                    f"ankara_gundem_{datetime.now():%Y%m%d_%H%M}.pdf", "application/pdf",
                    use_container_width=True)

        badge = {"Kritik":"🔴","Önemli":"🟠","Takip edilmeli":"🟡","Bilgilendirme":"🔵"}
        for ev in events[:120]:
            loc = ev["district"] + (f" · {', '.join(ev['neighborhoods'])}" if ev["neighborhoods"] else "")
            first = ev["first_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["first_dt"]) else "—"
            last = ev["last_dt"].strftime("%d.%m %H:%M") if pd.notna(ev["last_dt"]) else "—"
            with st.container(border=True):
                tl, tr = st.columns([4,1])
                with tl:
                    st.markdown(f"### {ev['title']}")
                    src_badge = f"**{ev['source_count']} kaynak**" if ev['source_count']<5 \
                                else f"🔥 **{ev['source_count']} kaynak**"
                    st.caption(f"{badge.get(ev['importance'],'')} **{ev['importance']}** · "
                               f"{ev['category']} · {loc} · {src_badge} ({ev['article_count']} kayıt)")
                with tr:
                    st.caption(f"İlk: {first}\nSon: {last}")
                st.write(f"**Özet:** {ev['latest_summary'][:500]}{'…' if len(ev['latest_summary'])>500 else ''}")
                if ev.get("latest_reason"):
                    st.info(f"**AI değerlendirmesi:** {ev['latest_reason']}")
                with st.expander(f"Kaynaklar ve bağlantılar ({ev['article_count']})"):
                    st.markdown(f"**Kanallar:** {', '.join(ev['channels'])}")
                    for art in sorted(ev["articles"], key=lambda x: x["published"], reverse=True):
                        st.markdown(f"- **[{art['source']}]** ({art['channel_type']} · {art['published']}) — {art['title']}")
                        if art["url"]: st.markdown(f"  ↳ [Bağlantı]({art['url']})")
    else:
        st.warning("Filtreyle eşleşen olay yok.")

    st.divider()
    st.caption("⚠️ AI çıktıları daima birincil/resmî kaynaklardan teyit edilmelidir.")


if __name__ == "__main__":
    main()
