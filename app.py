import streamlit as st

st.set_page_config(page_title="Ankara Medya Takip", page_icon="📰", layout="wide")

st.title("Ankara Medya ve Gündem Takip")
st.write("Uygulama bağlantısı aktif.")

with st.sidebar:
    st.header("Kontrol Paneli")
    kelime = st.text_input("Anahtar kelime ara", placeholder="Örn. Keçiören, elektrik...")
    buton = st.button("Tara")

if buton:
    st.success(f"Tarama tetiklendi. Aranan kelime: {kelime or 'Tümü'}")
