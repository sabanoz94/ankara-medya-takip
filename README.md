# Ankara Medya ve Gündem Takip v0.3

## Özellikler
- Anahtar kelime listesi
- Google News RSS sorguları ve eklenebilir RSS kaynakları
- Başlık/URL tekilleştirme
- Tarih ve başlık benzerliğiyle yaklaşık olay gruplama
- SQLite arşivi
- Tarih aralığına göre PDF ve CSV raporu

## Yerel çalıştırma
Python 3.10+ kurulu olmalı:
```bash
pip install -r requirements.txt
streamlit run app.py
```

## Streamlit Community Cloud
1. GitHub deposunda `app.py` ve `requirements.txt` dosyalarını bu pakettekilerle değiştirin.
2. Streamlit Community Cloud'da mevcut uygulamayı açın; ana dosya `app.py` olmalı.
3. Uygulama ayarlarından Reboot / Reboot app yapın.
4. Sol menüden anahtar kelime ve RSS kaynaklarını düzenleyin, kaydedin.
5. `Şimdi tara` ile toplama başlatın.

## Önemli sınırlamalar
- Bu sürüm arka planda 7/24 çalışmaz; tarama panelde düğmeye basıldığında yapılır.
- Streamlit Cloud üzerindeki yerel SQLite dosyası kalıcı veri deposu olarak garanti edilmez. Uzun süreli arşiv için sonraki sürümde Supabase/PostgreSQL bağlantısı kurulmalıdır.
- RSS sunmayan siteler otomatik eklenmez. Google News sonuçları tüm yayınların eksiksiz indeksi değildir.
- X, Instagram, Facebook yorumları gibi kapalı/kısıtlı içerikler bu sürümde taranmaz. Resmî API ve izin/ücret gereksinimleri ayrıca değerlendirilmelidir.
- Olay gruplama sezgiseldir; insan kontrolü gerektirir.
- PDF Türkçe karakter fontu kullanılan sunucunun varsayılan fontlarına bağlı olarak bazı ortamlarda farklı görünebilir. Gerekirse sonraki revizyonda Türkçe TTF fontu paketlenecektir.

## Güvenlik
API anahtarlarını, parolaları veya erişim tokenlarını GitHub'a yüklemeyin. Bu sürümde API anahtarı gerekmiyor.
