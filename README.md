# Ankara Medya ve Gündem Takip — İlk Sürüm

Bu proje, Ankara gündemine ilişkin haberleri anahtar kelimeler üzerinden toplayan başlangıç web panelidir.

## Neler yapar?
- Google Haberler RSS araması üzerinden varsayılan ve özel anahtar kelimelerle haber keşfeder.
- Kullanıcının eklediği herkese açık RSS adreslerini tarar.
- Haberleri SQLite veritabanında saklar ve URL/başlık üzerinden tekilleştirir.
- Metin araması, kategori ve zaman filtresi sunar.
- Sonuçları CSV olarak dışa aktarır.
- Panel açıkken otomatik yenileme seçeneği sunar.

## Kurulum
Python 3.10 veya üzeri önerilir.

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
streamlit run app.py
```

Tarayıcıda genellikle `http://localhost:8501` açılır.

## Sürekli çalışma hakkında
Bu sürümde otomatik yenileme, tarayıcı paneli açık ve oturum aktifken çalışır. Bilgisayar kapanırsa tarama durur.
Gerçek 7/24 çalışma için uygulama bir sunucuya (VPS veya kurumun uygun gördüğü altyapı) dağıtılmalı ve
tarama işi web arayüzünden bağımsız bir zamanlayıcı/işçi servisine taşınmalıdır.

## Sosyal medya sınırı
X, Instagram, Facebook ve YouTube içeriklerinin tamamına sınırsız erişim mümkün değildir.
Sonraki aşamada resmî API erişimleri, izinler, ücretler ve platform kullanım şartları değerlendirilerek
yalnızca erişime izin verilen içerikler entegre edilmelidir. Bu sürüm sosyal medya taraması yaptığını iddia etmez.

## Güvenlik ve kurumsal kullanım
Bu prototipte kullanıcı girişi, rol bazlı yetki, denetim kaydı ve kurumsal yedekleme yoktur.
Kurum içi veya hassas kullanım öncesinde kimlik doğrulama, HTTPS, erişim kontrolü, loglama ve güvenlik incelemesi eklenmelidir.

## Önemli
Bu sistem haberleri keşfeder; doğruluk teyidi veya resmî ihbar/kriz yönetimi sistemi değildir.
Kritik gelişmeler birincil/resmî kaynaklardan ayrıca doğrulanmalıdır.
