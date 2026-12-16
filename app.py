import streamlit as st
import feedparser
import sqlite3
import pandas as pd
import requests
import re
import hashlib
from datetime import datetime, date, timedelta
from urllib.parse import quote_plus
from difflib import SequenceMatcher
from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase import pdfmetrics

st.set_page_config(page_title="Ankara Medya Takip", page_icon="📰", layout="wide")

DB = "medya_takip.db"
DEFAULT_KEYWORDS = [
    "Ankara Valiliği", "Ankara Valisi", "Yakup Canbolat", "Ankara",
    "Ankara Emniyet Müdürlüğü", "Ankara İl Jandarma Komutanlığı",
    "Ankara Büyükşehir Belediyesi", "Ankara İl Sağlık Müdürlüğü",
    "Ankara'da", "Ankara’da"
]
DEFAULT_RSS = [
    ("Anadolu Ajansı", "https://www.aa.com.tr/tr/rss/default?cat=guncel"),
    ("TRT Haber", "https://www.trthaber.com/sondakika.rss"),
    ("NTV", "https://www.ntv.com.tr/son-dakika.rss"),
    ("CNN Türk", "https://www.cnnturk.com/feed/rss/all/news"),
    ("Google News - Ankara", "https://news.google.com/rss/search?q=Ankara&hl=tr&gl=TR&ceid=TR:tr"),
]

def db():
    con = sqlite3.connect(DB, check_same_thread=False)
    con.execute("""CREATE TABLE IF NOT EXISTS articles(
        id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT UNIQUE,
        title TEXT, summary TEXT, url TEXT, source TEXT, published TEXT,
        collected TEXT, keyword TEXT, category TEXT, event_id TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS settings(
        key TEXT PRIMARY KEY, value TEXT)""")
    con.commit()
    return con

def get_setting(key, default):
    con=db()
    row=con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    con.close()
    return row[0] if row else default

def set_setting(key, value):
    con=db()
    con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))
    con.commit(); con.close()

def clean(s):
    s = re.sub(r"<[^>]+>", " ", str(s or ""))
    s = re.sub(r"\s+", " ", s)
    return s.strip()

def norm(s):
    s = clean(s).lower()
    s = s.replace("ı","i").replace("ğ","g").replace("ü","u").replace("ş","s").replace("ö","o").replace("ç","c")
    return re.sub(r"[^a-z0-9 ]", " ", s)

def fingerprint(title, url):
    return hashlib.sha256((norm(title) + "|" + (url or "").split("?")[0]).encode()).hexdigest()

def categorize(text):
    t=norm(text)
    groups={
        "Güvenlik": ["polis","emniyet","jandarma","asayis","uyusturucu","teror","trafik","operasyon"],
        "Afet ve acil durum": ["yangin","deprem","sel","afet","kaza","acil"],
        "Eğitim": ["universite","okul","egitim","ogrenci","ogretmen","sinav"],
        "Sağlık": ["hastane","saglik","doktor","ambulans","saglik mudurlugu"],
        "Belediye ve altyapı": ["belediye","ulasim","metro","su kesintisi","altyapi","yol"],
        "Valilik ve kamu": ["valilik","vali","kaymakam","bakanlik","kamu","protokol"]
    }
    for cat, words in groups.items():
        if any(w in t for w in words): return cat
    return "Diğer"

def fetch_feed(url, source, keyword=""):
    try:
        r=requests.get(url, timeout=18, headers={"User-Agent":"Mozilla/5.0 (compatible; AnkaraMedyaTakip/0.3)"})
        r.raise_for_status()
        feed=feedparser.parse(r.content)
        out=[]
        for e in feed.entries[:100]:
            title=clean(e.get("title",""))
            link=e.get("link","")
            summary=clean(e.get("summary","") or e.get("description",""))
            published=e.get("published","") or e.get("updated","")
            if title and link:
                out.append({"title":title,"summary":summary,"url":link,"source":source,
                            "published":published,"keyword":keyword,"category":categorize(title+" "+summary)})
        return out, None
    except Exception as ex:
        return [], str(ex)

def google_url(keyword):
    return "https://news.google.com/rss/search?q="+quote_plus(keyword)+"&hl=tr&gl=TR&ceid=TR:tr"

def similarity(a,b):
    a,b=norm(a),norm(b)
    if not a or not b: return 0
    wa=set(a.split()); wb=set(b.split())
    jac=len(wa&wb)/max(1,len(wa|wb))
    seq=SequenceMatcher(None,a,b).ratio()
    return max(jac, seq*0.82)

def assign_events(rows):
    # Heuristic grouping: same-day, similar titles. Human review is recommended.
    groups=[]
    for row in rows:
        chosen=None
        for g in groups:
            try:
                d1=pd.to_datetime(row["published"], errors="coerce")
                d2=pd.to_datetime(g[0]["published"], errors="coerce")
                same_day=(pd.isna(d1) or pd.isna(d2) or d1.date()==d2.date())
            except Exception: same_day=True
            if same_day and similarity(row["title"],g[0]["title"]) >= 0.48:
                chosen=g; break
        if chosen is None: groups.append([row])
        else: chosen.append(row)
    return groups

def collect(keywords, sources):
    allrows=[]; errors=[]
    for kw in keywords:
        rows,err=fetch_feed(google_url(kw),"Google News",kw)
        allrows.extend(rows)
        if err: errors.append(f"Google News / {kw}: {err}")
    for name,url in sources:
        rows,err=fetch_feed(url,name,"")
        allrows.extend(rows)
        if err: errors.append(f"{name}: {err}")
    # deduplicate exact URL/title before storing
    unique={}
    for x in allrows:
        fp=fingerprint(x["title"],x["url"])
        unique[fp]=x
    allrows=list(unique.values())
    groups=assign_events(allrows)
    con=db(); now=datetime.now().isoformat(timespec="seconds"); inserted=0
    for group in groups:
        event_key=hashlib.sha1("|".join(sorted(fingerprint(x["title"],"") for x in group)).encode()).hexdigest()[:16]
        for x in group:
            fp=fingerprint(x["title"],x["url"])
            try:
                con.execute("""INSERT INTO articles(fingerprint,title,summary,url,source,published,collected,keyword,category,event_id)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (fp,x["title"],x["summary"],x["url"],x["source"],x["published"],now,x["keyword"],x["category"],event_key))
                inserted+=1
            except sqlite3.IntegrityError: pass
    con.commit(); con.close()
    return len(allrows),inserted,errors

def load_data(start=None,end=None):
    con=db()
    q="SELECT * FROM articles WHERE 1=1"; args=[]
    if start: q+=" AND date(collected)>=date(?)"; args.append(str(start))
    if end: q+=" AND date(collected)<=date(?)"; args.append(str(end))
    q+=" ORDER BY collected DESC"
    df=pd.read_sql_query(q,con,params=args); con.close()
    return df

def make_pdf(df, start, end):
    buf=BytesIO()
    doc=SimpleDocTemplate(buf,pagesize=A4,rightMargin=34,leftMargin=34,topMargin=36,bottomMargin=36)
    styles=getSampleStyleSheet()
    styles.add(ParagraphStyle(name="TRTitle",parent=styles["Title"],fontName="Helvetica-Bold",fontSize=16,leading=20,alignment=TA_CENTER))
    styles.add(ParagraphStyle(name="SmallTR",parent=styles["BodyText"],fontSize=8,leading=11))
    story=[Paragraph("ANKARA MEDYA VE GÜNDEM TAKİP RAPORU",styles["TRTitle"]),Spacer(1,8),
           Paragraph(f"Rapor dönemi: {start} – {end}",styles["Normal"]),
           Paragraph(f"Oluşturulma: {datetime.now().strftime('%d.%m.%Y %H:%M')}",styles["Normal"]),Spacer(1,12)]
    if df.empty:
        story.append(Paragraph("Seçilen tarih aralığında kayıt bulunamadı.",styles["Normal"]))
    else:
        story.append(Paragraph(f"Toplam içerik: {len(df)} | Olay grubu: {df['event_id'].nunique()}",styles["Normal"]))
        story.append(Spacer(1,8))
        for i,(event,grp) in enumerate(df.groupby("event_id",sort=False),1):
            first=grp.iloc[0]
            story.append(Paragraph(f"<b>{i}. {clean(first['title'])}</b>",styles["BodyText"]))
            story.append(Paragraph(f"Kategori: {first['category']} | Kaynak sayısı: {grp['source'].nunique()} | İçerik sayısı: {len(grp)}",styles["SmallTR"]))
            for _,r in grp.head(8).iterrows():
                story.append(Paragraph(f"• {clean(r['source'])}: {clean(r['title'])} — {clean(r['url'])}",styles["SmallTR"]))
            story.append(Spacer(1,7))
    doc.build(story)
    return buf.getvalue()

st.title("📰 Ankara Medya ve Gündem Takip")
st.caption("RSS ve erişime açık haber akışları üzerinden çalışan başlangıç sürümü. Kapsam, kaynakların sunduğu erişimle sınırlıdır.")

with st.sidebar:
    st.header("Takip ayarları")
    kw_text=st.text_area("Anahtar kelimeler (her satıra bir kelime)", value=get_setting("keywords","\n".join(DEFAULT_KEYWORDS)), height=220)
    keywords=[x.strip() for x in kw_text.splitlines() if x.strip()]
    if st.button("Anahtar kelimeleri kaydet",use_container_width=True):
        set_setting("keywords","\n".join(keywords)); st.success("Kaydedildi.")
    st.divider()
    source_text=st.text_area("RSS kaynakları (Her satıra: Kaynak adı | RSS adresi)",value=get_setting("sources","\n".join([f"{n} | {u}" for n,u in DEFAULT_RSS])),height=220)
    sources=[]
    for line in source_text.splitlines():
        if "|" in line:
            n,u=line.split("|",1)
            if n.strip() and u.strip(): sources.append((n.strip(),u.strip()))
    if st.button("Kaynakları kaydet",use_container_width=True):
        set_setting("sources","\n".join([f"{n} | {u}" for n,u in sources])); st.success("Kaydedildi.")
    st.caption("RSS adresi olmayan her site otomatik olarak taranamaz. Kaynak eklerken sitenin resmi RSS adresini kullan.")

c1,c2,c3=st.columns([1,1,2])
with c1:
    if st.button("🔄 Şimdi tara",type="primary",use_container_width=True):
        with st.spinner("Kaynaklar taranıyor..."):
            total,new,errs=collect(keywords,sources)
        st.session_state["last_scan"]=(total,new,errs,datetime.now().strftime("%d.%m.%Y %H:%M"))
with c2:
    if st.button("Verileri yenile",use_container_width=True):
        st.rerun()
with c3:
    st.info("Bu sürüm otomatik arka plan servisi değildir. Düzenli tarama için sonraki aşamada zamanlayıcı ve kalıcı veritabanı kurulmalıdır.")

if "last_scan" in st.session_state:
    total,new,errs,when=st.session_state["last_scan"]
    st.success(f"{when}: {total} benzersiz içerik bulundu; {new} yeni kayıt eklendi.")
    if errs:
        with st.expander("Kaynak erişim uyarıları"):
            for e in errs: st.write("• "+e)

today=date.today()
with st.expander("Rapor tarih aralığı",expanded=True):
    a,b=st.columns(2)
    start=a.date_input("Başlangıç",value=today-timedelta(days=7))
    end=b.date_input("Bitiş",value=today)
df=load_data(start,end)
events=df["event_id"].nunique() if not df.empty else 0
m1,m2,m3=st.columns(3)
m1.metric("Toplanan içerik",len(df))
m2.metric("Birleştirilmiş olay grubu",events)
m3.metric("Kaynak sayısı",df["source"].nunique() if not df.empty else 0)

tab1,tab2,tab3=st.tabs(["Olay grupları","Haber akışı","Rapor ve dışa aktarım"])
with tab1:
    if df.empty: st.info("Henüz kayıt yok. Soldan anahtar kelime ve kaynakları kontrol edip 'Şimdi tara' düğmesine bas.")
    else:
        for eid,g in df.groupby("event_id",sort=False):
            first=g.iloc[0]
            with st.expander(f"{first['title']}  ·  {len(g)} içerik / {g['source'].nunique()} kaynak"):
                st.write(f"**Kategori:** {first['category']}  | **İlk kayıt:** {first['collected']}")
                for _,r in g.iterrows():
                    st.markdown(f"- [{r['source']}]({r['url']}) — {r['title']}")
                    if r["summary"]: st.caption(r["summary"][:500])
        st.warning("Olay birleştirme benzer başlık ve tarihe dayalı otomatik tahmindir. Farklı olayları yanlışlıkla birleştirebilir veya aynı olayı ayrı bırakabilir; önemli kayıtları kontrol edin.")
with tab2:
    if df.empty: st.info("Gösterilecek haber yok.")
    else:
        filt=st.multiselect("Kategori filtresi",sorted(df["category"].dropna().unique()))
        view=df[df["category"].isin(filt)] if filt else df
        for _,r in view.iterrows():
            st.markdown(f"**[{r['title']}]({r['url']})**")
            st.caption(f"{r['source']} · {r['published']} · {r['category']} · {r['keyword']}")
            if r["summary"]: st.write(r["summary"][:700])
            st.divider()
with tab3:
    if df.empty: st.info("Seçilen dönemde raporlanacak kayıt bulunamadı.")
    else:
        pdf=make_pdf(df,start,end)
        st.download_button("📄 PDF raporunu indir",data=pdf,file_name=f"ankara_medya_raporu_{start}_{end}.pdf",mime="application/pdf",type="primary")
        st.download_button("📊 CSV verisini indir",data=df.to_csv(index=False).encode("utf-8-sig"),file_name=f"ankara_medya_verileri_{start}_{end}.csv",mime="text/csv")
        st.dataframe(df[["title","source","published","category","keyword","event_id"]],use_container_width=True,hide_index=True)

st.divider()
st.caption("Ankara Medya Takip v0.3 · Bu yazılım açık kaynak haber akışlarını toplar; basılı yayınların tamamını, kapalı sosyal medya içeriklerini veya tüm interneti taradığı iddiasında değildir.")
