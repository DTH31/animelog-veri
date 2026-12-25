# animelog-veri

Animelog sitesinin (animel0g.web.app) haber, anime ve manga takvimi, bölüm sayıları verisi. Site bu depodaki `veri` klasörünü GitHub Pages adresinden okur.

| Görev (Actions) | Ne zaman | Ne yapar |
|---|---|---|
| Haber ve takvimi yenile | Her gün 08.17 ve 20.17 (Türkiye), istenirse elle | Haberleri çeker ve Türkçeye çevirir; anime takvimini ve yaklaşan serileri çeker; hepsini denetler, veri adresine koyar |
| Bölüm sayıları | Salı ve Cuma 04.23 (Türkiye), istenirse elle | Manga ve anime bölüm sayılarını tarar, denetler, veri adresine koyar (`veri/bolum-v1.json`); ayrıntısı `rapor/bolum-rapor.md` |
| Manga takvimi | Her gün 11.23 (Türkiye), istenirse elle | Son çıkan bölümleri toplar, haftalık manga takvimini yeniler (`veri/manga-takvim-v1.json`); ayrıntısı `rapor/manga-takvim.md` |
| Geri al | Yalnızca elle | Haberleri, takvimleri, yaklaşan listesini ya da bölüm sayılarını bir önceki sağlam sürüme döndürür |
| Veri adresini yenile | Yalnızca elle | `veri` klasörünü yeniden yayınlar |
| Kaynak denetimi | Yalnızca elle | Bütün kaynaklar açılıyor mu diye bakar |

Denetimden geçmeyen dosya yayınlanmaz; site eldeki son sağlam veriyi göstermeye devam eder. Bir bölüm art arda 2 tur alınamazsa e-posta gelir ve Issues'ta "Haber robotu sorunu" açılır; düzelince kendiliğinden kapanır.

Anahtarlar yalnızca Settings > Secrets and variables > Actions altındadır. Bu depoya anahtar dosyası, kullanıcı verisi ya da sitenin sayfası konmaz.

`araclar/haber_cek.py` ve `araclar/manga_katalog_cek.py`, bilgisayardaki `Animelog-site\araclar` kopyalarıyla aynıdır; birlikte güncellenir.

Bölüm bilgisi kaynakları: AniList, MyAnimeList ve MangaUpdates (mangaupdates.com). Manga takvimi: MangaUpdates ve MangaDex (mangadex.org).
