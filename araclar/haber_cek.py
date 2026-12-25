# -*- coding: utf-8 -*-
"""Animelog Haberler: son 7 günün anime fragmanları ve manga haberleri (haberler-v1.json)

API anahtarı gerekmez; yalnızca Python'un kendi kütüphaneleri kullanılır.

  * Anime: aşağıdaki KANALLAR listesindeki resmi YouTube kanallarının herkese açık akışları
    (https://www.youtube.com/feeds/videos.xml?channel_id=...). Yalnızca son 7 günün fragman,
    teaser, PV ve duyuru videoları alınır; Shorts, klip, bölüm, röportaj, açılış/kapanış ve
    müzik videoları elenir.
  * Manga: Anime News Network RSS akışı (MANGA_RSS listesi). Yalnızca son 7 günün manga, manhwa
    ve manhua haberleri. Haberler manga-v1.json ile eşleşirse kapak, puan, yıl ve türler bağlanır;
    eşleşmezse AniList'te tek kısa arama yapılır.
  * Türkçe: klasörde gemini_key.txt ya da groq_key.txt (veya GEMINI_API_KEY / GROQ_API_KEY)
    varsa yeni haberlerin başlığı ve kısa özeti, manga_katalog_cek.py'deki aynı istek
    işleviyle Türkçeye çevrilir. Anahtar yoksa ya da çeviri hata verirse betik durmaz;
    başlıklar basit kurallarla Türkçeleştirilir, özetler özgün dilde kalır.
  * 7 gün kuralı: her çalışmada 168 saatten eski bütün haberler dosyadan silinir; en fazla
    18 anime + 18 manga haberi, yeniden eskiye sıralı ve güvenle (geçici dosya + yeniden adlandırma) yazılır.
  * Claude sürümü YouTube ve AniList resimlerini gösteremediği için her habere küçük bir
    önizleme resmi gömülür ("th"). Siteye (public) giden kopyada bu resimler bulunmaz.
  * Yer: Animelog-site\\araclar içindeyken kataloglar ve eski haberler public klasöründen okunur, sonuç yedek
    alınarak yine oraya yazılır. Çeviri anahtarları web-guncelle klasöründeki yerinden okunur, kopyalanmaz.
  * Güvenlik freni: bir bölümün bütün kaynakları hata ya da boş yanıt verirse o bölümün eski haberleri aynen
    kalır. İki bölüm de alınamazsa hiçbir dosyaya yazılmaz.
    Bu dosya bilgisayarda ve GitHub robotunda (haber_robot.py) aynı kopyadır. Robotta ANIMELOG_ROBOT çalışma klasörünü gösterir;
    kataloglar oradan okunur, sonuç ve haber-durum.json oraya yazılır. YOUTUBE_API_KEY varsa fragmanlar önce resmî YouTube API'sinden,
    olmazsa aynı kanalların RSS akışından alınır. ANN yanıt vermezse manga haberleri MyAnimeList Haber akışından gelir.
  * Aynı serinin 3 gün içindeki videolarından yalnızca biri (en yeni tam fragman) kalır. Tarihi geçen haberin fiili ("başlıyor" / "başladı") her turda düzeltilir.
  * Çevrilemeyen haber özgün metniyle ve "bek" işaretiyle yazılır; sonraki çalışmada önce bunlar çevrilir.
    Çıkış kodu: 0 sorunsuz, 2 hiçbir şey yazılmadı, 3 bir bölüm eski hâliyle kaldı, 1 beklenmeyen hata.

Kullanım (Windows'ta Haberleri-guncelle.bat aynısını yapar):
  py -3 haber_cek.py            haberleri çeker, haberler-v1.json dosyasını günceller
  py -3 haber_cek.py --test     çeker ve ekrana özetler; hiçbir dosyaya yazmaz
  Ek seçenekler: --ceviri-yok (Türkçe çeviriyi atla), --gorselsiz (önizleme resmi gömme)
"""
import base64
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- kaynaklar (buradan değiştirilebilir)
# Resmi anime kanalları. "id" boşsa betik kanalın @adresinden kimliği kendisi bulur ve
# haber-kanallar.json dosyasına kaydeder (bir dahakine sormaz). Kimliği biliyorsan "id"
# alanına UC ile başlayan 24 karakterlik kimliği yazabilirsin; o zaman @adrese hiç bakılmaz.
# NOT: Bu @adresler Animelog hazırlanırken internetten doğrulanamadı. Betik her kanal için
# bulduğu kanal adını ekrana yazar; yanlış görünen satırı düzelt ya da sil.
KANALLAR = [
    {"ad": "Crunchyroll",        "handle": "@Crunchyroll",     "id": ""},
    {"ad": "Netflix Anime",      "handle": "@NetflixAnime",    "id": ""},
    {"ad": "Aniplex USA",        "handle": "@AniplexUSA",      "id": ""},
    {"ad": "KADOKAWAanime",      "handle": "@KADOKAWAanime",   "id": ""},
    {"ad": "TOHO animation",     "handle": "@TOHOanimation",   "id": ""},
    {"ad": "Muse Asia",          "handle": "@MuseAsia",        "id": ""},
    {"ad": "Ani-One Asia",       "handle": "@AniOneAsia",      "id": ""},
    {"ad": "VIZ",                "handle": "@VIZMedia",        "id": ""},
    {"ad": "Toei Animation",     "handle": "@ToeiAnimationOfficial", "id": "UCQYYekTKCb1y12sas08T6gQ"},
]
# Açık manga haber akışları (RSS 2.0). İstersen satır ekleyebilirsin.
MANGA_RSS = [
    {"ad": "ANN", "url": "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=us"},
]
# yalnızca yukarıdaki akışların hiçbiri veri vermezse kullanılır
MANGA_YEDEK = [
    {"ad": "MAL", "url": "https://myanimelist.net/rss/news.xml"},
]
GUN = 7                    # haberlerin saklandığı gün sayısı (168 saat)
EN_FAZLA = 18              # her bölümde en fazla haber
ZAMAN = 20                 # bir isteğin süre sınırı (saniye)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Animelog-haberler/1.0"

YT_FEED = os.environ.get("ANIMELOG_YT_FEED") or "https://www.youtube.com/feeds/videos.xml?channel_id={id}"
YT_SAYFA = os.environ.get("ANIMELOG_YT_SAYFA") or "https://www.youtube.com/{yol}"
YT_IMG = os.environ.get("ANIMELOG_YT_IMG") or "https://i.ytimg.com/vi/{id}/mqdefault.jpg"
ANILIST = os.environ.get("ANIMELOG_ANILIST_URL") or "https://graphql.anilist.co"
YT_API = os.environ.get("ANIMELOG_YT_API") or "https://www.googleapis.com/youtube/v3/"
if os.environ.get("ANIMELOG_ANN_RSS"):
    MANGA_RSS = [{"ad": "ANN", "url": os.environ["ANIMELOG_ANN_RSS"]}]
if os.environ.get("ANIMELOG_MAL_RSS"):
    MANGA_YEDEK = [{"ad": "MAL", "url": os.environ["ANIMELOG_MAL_RSS"]}]

BETIK = os.path.dirname(os.path.abspath(__file__))
ROBOT = os.environ.get("ANIMELOG_ROBOT") or ""       # GitHub robotunun çalışma klasörü; bilgisayarda boş
HERE = os.path.abspath(ROBOT) if ROBOT else BETIK
OUT = os.path.join(HERE, "haberler-v1.json")
KANAL_ONBELLEK = os.path.join(HERE, "haber-kanallar.json")
MANGA_KAT = os.path.join(HERE, "manga-v1.json")
ANIME_KAT = os.path.join(HERE, "anime-db-v3.json")
GUN_MS = GUN * 86400000

# ---------------------------------------------------------------- tek çatı: Animelog-site\\araclar
# manga_katalog_cek.py aynı klasördedir; çeviri, yedek ve gizlilik denetimi oradan kullanılır.
# Betik başka bir klasördeyse (eski web-guncelle düzeni) her şey eskisi gibi kendi klasöründe kalır.
_MK = [None, ""]                     # [modül, yüklenemediyse nedeni]
SITE = False                         # araclar düzeninde mi çalışıyor
WEB_OUT = ""                         # public içindeki kopya


def mk_yukle():
    if _MK[0] is None and not _MK[1]:
        try:
            sys.path.insert(0, BETIK)
            sys.dont_write_bytecode = True
            import manga_katalog_cek as mk
            _MK[0] = mk
        except Exception as e:
            _MK[1] = str(e) or type(e).__name__
    return _MK[0]


def yerlestir():
    """araclar düzeninde yolları public'e göre kurar. False: klasör yanlış yerde, devam edilmez."""
    global SITE, WEB_OUT, MANGA_KAT, ANIME_KAT
    if ROBOT:
        return True
    mk = mk_yukle()
    if not mk:
        return True
    if not mk.konum_denetimi():
        return False
    if not mk.SITE:
        return True
    mk.klasorleri_bul()                              # anahtarlar web-guncelle'deki yerinden okunur
    SITE, WEB_OUT = True, os.path.join(mk.PUB, "haberler-v1.json")
    MANGA_KAT = mk.kaynak_yol("manga-v1.json")
    p = os.path.join(mk.PUB, "anime-db-v3.json")
    ANIME_KAT = p if os.path.isfile(p) else ANIME_KAT
    return True


def ilk_dosya(yol):
    """Çalışma dosyası henüz araclar'da yoksa eski klasördeki, o da yoksa public'teki kopyadan başlanır (dosyaya dokunulmaz)."""
    if not SITE or os.path.isfile(yol):
        return yol
    ad = os.path.basename(yol)
    return next((y for y in (os.path.join(_MK[0].ESKI, ad), os.path.join(_MK[0].PUB, ad)) if os.path.isfile(y)), yol)

# ---------------------------------------------------------------- yardımcılar
def simdi_ms():
    return int(time.time() * 1000)


def oku(yol, varsayilan):
    try:
        with open(yol, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return varsayilan


def yaz(yol, veri):
    """Atomik yazım: önce geçici dosya, sonra yeniden adlandırma (yarım dosya kalmaz)."""
    gecici = yol + ".tmp"
    with open(gecici, "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(gecici, yol)


_CEREZ = "CONSENT=YES+cb; SOCS=CAI"   # YouTube onay sayfasına düşmemek için


def getir(url, ikili=False, veri=None, basliklar=None):
    b = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"}
    if "youtube.com" in url:
        b["Cookie"] = _CEREZ
    b.update(basliklar or {})
    req = urllib.request.Request(url, data=veri, headers=b)
    with urllib.request.urlopen(req, timeout=ZAMAN) as r:
        x = r.read()
    return x if ikili else x.decode("utf-8", "replace")


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", s)).strip()


def etiket_temizle(t):
    t = re.sub(r"<br\s*/?>|</p>", "\n", str(t or ""), flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).replace("\xa0", " ").strip()


def kisa_ozet(t, cumle=2, uzun=240):
    t = re.sub(r"\s+", " ", t or "").strip()
    if not t:
        return ""
    # "2. Sezon", "12. Bölüm" ve "J. K." içindeki nokta cümle sonu değildir
    parca = re.split(r"(?<=[.!?…])(?<!\b\d\.)(?<!\b\d\d\.)(?<!\b[A-ZÇĞİÖŞÜ]\.)\s+(?=[A-ZÇĞİÖŞÜ0-9\"“'(])", t)
    o = " ".join(parca[:cumle]).strip()
    if len(o) > uzun:
        o = o[:uzun].rsplit(" ", 1)[0].rstrip(",;:-–") + "…"
    return o


def yarim_ozet(o):
    """Eski sürümün "… 2." diye yarım kestiği özet mi?"""
    return bool(re.search(r"(?:^|\s)\d{1,2}\.$", (o or "").strip()))


def kusurlu(x):
    """Önceki turlardan yarım ya da küçük harfle başlayan özet: yeniden çevrilir."""
    o = (x.get("ozet") or "").strip()
    return yarim_ozet(o) or o[:1].islower() or bool(AY.search(o))


AY = re.compile(r"\b(ocak|şubat|mart|nisan|mayıs|haziran|temmuz|ağustos|eylül|ekim|kasım|aralık)\b(?=['’]|\s+\d)")
KUCUK_KALIR = {"manga", "manhwa", "manhua", "webtoon", "anime", "film", "movie", "season", "episode", "part", "trailer", "teaser", "video", "official", "original", "final"}


def buyut(t):
    return ({"i": "İ", "ı": "I"}.get(t[:1]) or t[:1].upper()) + t[1:]


def yazim(t, kaynak=""):
    """Çevirideki büyük harf kusurlarını kurala göre düzeltir: cümle başı, ay adları, kaynakta cümle içinde büyük yazılmış özel adlar."""
    t = re.sub(r"\s+", " ", t or "").strip()
    ozel = {}
    for m in re.finditer(r"(?<=[A-Za-z0-9,'’\")] )([A-Z][a-zāēīōū]{2,})\b", kaynak or ""):
        if m.group(1).lower() not in KUCUK_KALIR:
            ozel[m.group(1).lower()] = m.group(1)
    for k, v in ozel.items():
        if not re.search(r"\b" + k + r"\b", kaynak):        # kaynakta küçük harflisi de geçiyorsa özel ad sayılmaz
            t = re.sub(r"(?<![\w'’-])" + k + r"(?![\w-])", v, t)
    t = AY.sub(lambda m: buyut(m.group(1)), t)
    t = re.sub(r"\bSeason (\d+)\b", r"\1. Sezon", t)
    t = re.sub(r"(?<!\b\d)(?<!\b\d\d)([.!?…]\s+)([a-zçğıöşü])", lambda m: m.group(1) + buyut(m.group(2)), t)
    return buyut(t)


def gomulu_resim(url, sinir=60000):
    """Küçük bir resmi data: adresine çevirir (Claude sürümü için). Olmazsa ''."""
    if not url:
        return ""
    try:
        x = getir(url, ikili=True)
    except Exception:
        return ""
    if not x or len(x) > sinir:
        return ""
    tur = "image/png" if x[:8] == b"\x89PNG\r\n\x1a\n" else "image/webp" if x[8:12] == b"WEBP" else \
        "image/jpeg" if x[:3] == b"\xff\xd8\xff" else ""
    if not tur:
        return ""
    return "data:" + tur + ";base64," + base64.b64encode(x).decode()


# ---------------------------------------------------------------- anime: YouTube kanalları
def kanal_kimligi(k, onbellek):
    kid = (k.get("id") or "").strip()
    if re.fullmatch(r"UC[\w-]{22}", kid):
        return kid
    h = (k.get("handle") or "").strip()
    if not h:
        return ""
    if h in onbellek and re.fullmatch(r"UC[\w-]{22}", onbellek[h]):
        return onbellek[h]
    yol = h if h.startswith("@") else "@" + h
    try:
        s = getir(YT_SAYFA.format(yol=urllib.parse.quote(yol)))
    except Exception as e:
        print(f"  ! {k['ad']}: kanal sayfası açılamadı ({e})")
        return ""
    for desen in (r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"',
                  r'feeds/videos\.xml\?channel_id=(UC[\w-]{22})',
                  r'<meta itemprop="(?:identifier|channelId)" content="(UC[\w-]{22})"',
                  r'"externalId":"(UC[\w-]{22})"'):
        m = re.search(desen, s)
        if m:
            onbellek[h] = m.group(1)
            return m.group(1)
    print(f"  ! {k['ad']}: {yol} sayfasında kanal kimliği bulunamadı (onay sayfası ya da yanlış @adres olabilir)")
    return ""


ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
        "m": "http://search.yahoo.com/mrss/"}
DAHIL = re.compile(r"\b(trailer|teaser|pv|cm|promo|promotional video|announcement|announce[sd]?|"
                   r"season\s*\d+|\d+(?:st|nd|rd|th) season|final season|movie|the movie|film|key visual)\b|"
                   r"予告|特報|ティザー|PV|劇場版|第\d+期", re.I)
HARIC = re.compile(r"#shorts|\bshorts?\b|\bclip\b|\bepisode\s*\d|\bep\.?\s*\d|\bfull episode|\binterview|"
                   r"\breaction|\breview|\bmusic video|\bMV\b|\bopening\b|\bending\b|\bnon-?credit|\bcreditless|"
                   r"\b(OP|ED|NCOP|NCED)\s*\d*\b|\bAMV\b|\blive\s*stream|\blivestream|\bbehind the scenes|"
                   r"\brecap\b|\bsneak peek|\bpanel\b|\bunboxing|\bwatch party|\bplaylist|\bdub cast|"
                   r"\bcast announcement|\bpremiere countdown|ノンクレジット|オープニング|エンディング|"
                   r"\bradio\b|ラジオ|\bmini[- ]?anime\b|ミニアニメ|\bepisode preview\b|\bnext episode\b|\bpreview\s*(?:of|for)?\s*ep|次回予告|WEB予告|ウェブ予告|"
                   r"第\s*[\d０-９]+\s*[話回]|#\s*\d+\s*(?:予告|preview)|\bsummary\b|\bdigest\b|総集編|ダイジェスト|振り返り|おさらい|"
                   r"\bbest (?:moments|scenes)\b|\bcompilation\b", re.I)
EN_UZUN = 600    # saniye; bundan uzun video fragman değildir (radyo programı, toplu gösterim, canlı yayın kaydı)


BUYUK_TR = re.compile(r"(?<=\S )(Mangası|Mangasını|Mangasının|Romanı|Sonraki|Bölümde|Bitiyor|Bitti|İçin|Duyuruldu|Yayımlandı|Yayınlandı|Başlıyor|Başladı|"
                      r"Geliyor|Çıkıyor|Çıktı|Çıkardı|Sona|Eriyor|Erdi|Oluyor|Uyarlanıyor|Fragmanı|Duyurusu|Tanıtımı|Yayında)\b")


def baslik_yazim(t):
    """Her Kelimesi Büyük yazılmış Türkçe başlık: seri ve kişi adlarında geçmeyen Türkçe sözcükler küçültülür."""
    return BUYUK_TR.sub(lambda m: {"İ": "i"}.get(m.group(1)[0], m.group(1)[0].lower()) + m.group(1)[1:], t or "")


# ---------------------------------------------------------------- tarih ile fiil uyumu
AYLAR = "ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık".split()
TARIH = re.compile(r"(?:\b(\d{1,2}) )?\b(" + "|".join(AYLAR) + r")(?: (20\d\d))?['’][dt][ae]\b", re.I)
GECMIS = {"başla": "başladı", "gel": "geldi", "çık": "çıktı", "yayınlan": "yayınlandı", "yayımlan": "yayımlandı", "buluş": "buluştu", "gir": "girdi",
          "uyarlan": "uyarlandı", "bit": "bitti", "er": "erdi", "dön": "döndü"}
SIMDI = {"başla": "başlıyor", "gel": "geliyor", "çık": "çıkıyor", "yayınlan": "yayınlanıyor", "yayımlan": "yayımlanıyor", "buluş": "buluşuyor", "gir": "giriyor",
         "uyarlan": "uyarlanıyor", "bit": "bitiyor", "er": "eriyor", "dön": "dönüyor"}
GELECEK = {"başla": "başlayacak", "gel": "gelecek", "çık": "çıkacak", "yayınlan": "yayınlanacak", "yayımlan": "yayımlanacak", "buluş": "buluşacak", "gir": "girecek",
           "uyarlan": "uyarlanacak", "bit": "bitecek", "er": "erecek", "dön": "dönecek"}
ZAMAN_FIIL = {f: (k, z) for z, T in (("g", GECMIS), ("s", SIMDI), ("s", GELECEK)) for k, f in T.items()}     # fiil -> (kök, g: geçmiş / s: sürüyor ya da gelecek)
CUMLE = re.compile(r"(?<=[.!?…])(?<!\b\d\.)(?<!\b\d\d\.)(?<!\b[A-ZÇĞİÖŞÜ]\.)\s+(?=[A-ZÇĞİÖŞÜ0-9\"“'(])")
TRS = timezone(timedelta(hours=3))


def zaman_duzelt(metin, ts, simdi):
    """"8 Ekim 2026'da başlıyor" geçmişte kaldıysa "başladı"; "29 Aralık'ta çıktı" henüz gelmediyse "çıkıyor" olur.
    Yalnızca tek tarihli ve bilinen bir fiille biten cümleye dokunulur; tarih, ad ve sayı değişmez. Her turda yeniden uygulanır."""
    bugun, haber = (datetime.fromtimestamp(t / 1000, TRS).date() for t in (simdi, ts))
    cumleler, gecti = CUMLE.split(metin or ""), False
    for i, c in enumerate(cumleler):
        f = re.search(r"([a-zçğıöşü]+)([.!…]*)$", c)
        if not f or f.group(1) not in ZAMAN_FIIL:
            continue
        kok, z = ZAMAN_FIIL[f.group(1)]
        yeni = f.group(1)
        T = list(TARIH.finditer(c))
        if len(T) == 1:
            m = T[0]
            if re.search(r"\w(?:[ae]n|[ıiuü]p|[dt][ıiuü]ğ[ıiuü])\b", c[m.end():f.start()]):      # tarih başka bir fiile ait: "8 Ekim'de başlayan ..."
                continue
            ay, g = AYLAR.index(m.group(2).lower().replace("i̇", "i")) + 1, int(m.group(1) or 0)
            try:
                def aralik(y):
                    return (date(y, ay, g),) * 2 if g else (date(y, ay, 1), date(y + ay // 12, ay % 12 + 1, 1) - timedelta(days=1))
                if m.group(3):
                    a, b = aralik(int(m.group(3)))
                else:                                          # yıl yazılmamış: gelecek zamanda haberden sonraki, geçmiş zamanda en çok 45 gün sonraki tarih
                    a, b = next(q for q in map(aralik, (haber.year, haber.year + 1, haber.year + 2)) if q[1] >= haber - timedelta(days=3))
                    if z == "g" and (a - haber).days > 45:
                        a, b = aralik(a.year - 1)
            except (ValueError, StopIteration):
                continue
            if b < bugun:
                yeni, gecti = GECMIS[kok], True
            elif a > bugun and z == "g":
                yeni = SIMDI[kok]
        elif not T and gecti and c.startswith("Yeni bölüm") and f.group(1) == GELECEK[kok]:
            yeni = SIMDI[kok]                                  # "... başladı. Yeni bölümler her perşembe yayınlanıyor."
        cumleler[i] = c[:f.start()] + yeni + f.group(2)
    return " ".join(cumleler)


# ---------------------------------------------------------------- aynı serinin tekrarı
TEKRAR_MS = 72 * 3600000


def ayni_seri(a, b):
    if a.get("sz") and b.get("sz") and a["sz"] != b["sz"]:
        return False
    for k in ("aid", "mid"):
        if a.get(k) and b.get(k):
            return a[k] == b[k]
    A, B = ((norm(x.get("sad")), norm(x.get("_ham") or x.get("baslik")), norm(x.get("baslik"))) for x in (a, b))
    if A[0] and B[0]:
        return A[0] == B[0]
    if any(p[0] and len(p[0]) >= 8 and any((q + " ").startswith(p[0] + " ") for q in o[1:]) for p, o in ((A, B), (B, A))):
        return True
    ham = [x.get("_ham") or "" for x in (a, b)]                # özgün başlık (çoğu Japonca): tırnak içindeki seri adı ya da ortak başlangıç
    p, q = (_sade(anime_adi_adayi(t)) for t in ham)
    if len(p) >= 6 and p == q or all(JP.search(t) for t in ham) and len(os.path.commonprefix([_sade(t) for t in ham])) >= 12:
        return True
    for p, q in ((A[1], B[1]), (A[2], B[2])):                  # ad bilinmiyor: başlıkların ortak başlangıcı
        n = 0
        for u, v in zip(p.split(), q.split()):
            if u != v:
                break
            n += 1
        if n >= 4 and len(" ".join(p.split()[:n])) >= 18:
            return True
    p, q = A[2].split(), " " + B[2] + " "                      # aynı uzun ad başlığın başka yerinde: "Gekijouban Kusuriya no ..." / "Kusuriya no ..."
    return any(len(t) >= 24 and " " + t + " " in q for t in (" ".join(p[i:i + 5]) for i in range(len(p) - 4)))


def tekrarsiz(liste):
    """Aynı serinin 3 gün içindeki videolarından yalnızca biri kalır: en yeni tam fragman (en az 1 dakika), yoksa en uzunu.
    Manga haberinde aynı serinin aynı türden haberi bir kez geçer."""
    out = []
    for x in sorted(liste, key=lambda z: (0, -z["ts"]) if sure_sn(z.get("sure")) >= 60 else (1, -sure_sn(z.get("sure")), -z["ts"])):
        if x.get("yt"):
            if any(abs(x["ts"] - y["ts"]) <= TEKRAR_MS and ayni_seri(x, y) for y in out):
                continue
        elif x.get("mid") and any(y.get("mid") == x["mid"] and y.get("kat") == x.get("kat") for y in out):
            continue
        out.append(x)
    return sorted(out, key=lambda z: -z["ts"])


def kategori(baslik):
    t = baslik
    if re.search(r"\b(movie|the movie|film)\b|劇場版", t, re.I):
        return "film", None
    m = re.search(r"\bseason\s*(\d+)|\b(\d+)(?:st|nd|rd|th) season|第(\d+)期", t, re.I)
    if m:
        return "yeni-sezon", int(next(g for g in m.groups() if g))
    if re.search(r"\bfinal season\b|\bpart\s*\d+\b|\bcour\b|\bnew season\b", t, re.I):
        return "yeni-sezon", None
    if re.search(r"\bannounce|\bannouncement|\btv anime\b|\banime adaptation\b|\bnew anime\b|\bproject\b", t, re.I):
        return "yeni-anime", None
    return "fragman", None


_TR_KURAL = [
    (r"\bOfficial Main Trailer\b", "Resmî Ana Fragman"), (r"\bMain Trailer\b", "Ana Fragman"),
    (r"\bOfficial Teaser Trailer\b", "Resmî Teaser Fragman"), (r"\bTeaser Trailer\b", "Teaser Fragman"),
    (r"\bOfficial Trailer\b", "Resmî Fragman"), (r"\bOfficial Teaser\b", "Resmî Teaser"),
    (r"\bNew Trailer\b", "Yeni Fragman"), (r"\bFinal Trailer\b", "Son Fragman"), (r"\bTrailer\b", "Fragman"),
    (r"\bAnnouncement\b", "Duyuru"), (r"\bThe Movie\b", "Film"), (r"\bFinal Season\b", "Final Sezonu"),
    (r"\bSeason\s*(\d+)\b", r"\1. Sezon"), (r"\b(\d+)(?:st|nd|rd|th) Season\b", r"\1. Sezon"),
    (r"\bPart\s*(\d+)\b", r"\1. Bölüm"), (r"\bComing Soon\b", "Yakında"), (r"\bNow Streaming\b", "Yayında"),
]


def baslik_temizle(t, kanal):
    t = html.unescape(t or "")
    t = re.sub(r"\s*[|｜]\s*(" + re.escape(kanal) + r"|Crunchyroll|Netflix(?: Anime)?|Aniplex(?: USA)?|Muse Asia|Ani-One(?: Asia)?)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*[\[(](?:english|eng|multi|indonesian|thai|chinese)[^\])]*(?:sub|dub|subtitles?)[^\])]*[\])]", "", t, flags=re.I)
    t = re.sub(r"\s*#\w+", "", t)
    t = re.sub(r"\s*[|｜]\s*", " – ", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–|｜")
    return t


def turkcelestir(t):
    for d, y in _TR_KURAL:
        t = re.sub(d, y, t, flags=re.I)
    return t


def aciklama_ozet(t):
    """YouTube açıklamasından ilk tanıtım cümleleri (bağlantı, etiket ve abone ol satırları atılır)."""
    satir = []
    for s in (t or "").splitlines():
        s = s.strip()
        if not s:
            if satir:
                break
            continue
        if re.search(r"https?://|www\.|subscribe|follow us|#\w|©|℗|official site|official website|"
                     r"watch (?:now|on)|stream (?:now|on)|^(?:cast|staff)\b|^[-–★☆▶►•]", s, re.I):
            if satir:
                break
            continue
        satir.append(s)
    return kisa_ozet(" ".join(satir))


def sure_bul(vid):
    try:
        s = getir(YT_SAYFA.format(yol="watch?v=" + urllib.parse.quote(vid)))
    except Exception:
        return ""
    m = re.search(r'"lengthSeconds":"(\d+)"', s) or re.search(r'itemprop="duration" content="PT(?:(\d+)M)?(\d+)S"', s)
    if not m:
        return ""
    if len(m.groups()) == 2:
        sn = int(m.group(1) or 0) * 60 + int(m.group(2))
    else:
        sn = int(m.group(1))
    return sure_yaz(sn)


def sure_sn(t):
    """'39:49' ya da '1:02:03' -> saniye; okunamıyorsa 0."""
    p = str(t or "").split(":")
    return sum(int(x) * 60 ** i for i, x in enumerate(reversed(p))) if p[0] and all(x.isdigit() for x in p) else 0


def sure_yaz(sn):
    if sn <= 0:
        return ""
    sa, kal = divmod(sn, 3600)
    dk, s_ = divmod(kal, 60)
    return f"{sa}:{dk:02d}:{s_:02d}" if sa else f"{dk}:{s_:02d}"


AD_ON = r"[^a-z0-9]*(?:(?:tv|anime|the|movie|film|official|new|gekijouban|eiga)[^a-z0-9]+)*"
AD_SON = (r"(?:$|(?!'s\b)[^a-z0-9\s]|\s+(?:$|[^a-z0-9\s]|\d|(?:season|part|cour|official|main|final|teaser|trailer|pv|cm|movie|the movie|tv|anime|new|opening|promo|"
          r"promotional|special|episode|ep|announcement|sezon|filmi|fragmani|fragman|resmi|ana|tanitim)\b))")


class AnimeEslestir:
    def __init__(self):
        self.ad = []        # (normalize ad, seri id)
        self.mal = {}       # parça (MAL kimliği) -> seri id
        rows = oku(ANIME_KAT, [])
        for r in rows if isinstance(rows, list) else []:
            try:
                sid = int(r[0])
            except (TypeError, ValueError, IndexError):
                continue
            adlar = {r[1], r[2] if len(r) > 2 else "", r[10] if len(r) > 10 else ""}
            for p in (r[9] if len(r) > 9 and isinstance(r[9], list) else []):
                if isinstance(p, list) and len(p) > 1:
                    adlar.add(p[1])
                    if isinstance(p[0], int):
                        self.mal.setdefault(p[0], sid)
            for a in adlar:
                n = norm(re.sub("[’‘`]", "'", str(a or "")))
                if len(n) >= 5 or (" " in n and len(n) >= 4):
                    self.ad.append((n, sid))
        self.ad.sort(key=lambda x: -len(x[0]))

    def malden(self, mid):
        """MAL kimliği katalogdaki hangi serinin parçası?"""
        return self.mal.get(mid)

    def bul(self, baslik):
        """Başlıkta geçen katalog serisi. Kısa adlar (Another, Kekkaishi) başka adların içinde de geçtiği için yalnızca başlığın başında ve
        ardından ayraç ya da "Season 2", "Trailer" gibi bir sözcük gelirse kabul edilir."""
        baslik = re.sub("[’‘`]", "'", str(baslik or ""))
        t, ham = " " + norm(baslik) + " ", unicodedata.normalize("NFKD", str(baslik or "")).encode("ascii", "ignore").decode().lower().replace("&", " and ")
        for n, sid in self.ad:
            if " " + n + " " not in t:
                continue
            k = n.split()
            if len(k) >= 3 or len(k) == 2 and len(n) >= 12 or re.match(AD_ON + r"[^a-z0-9]+".join(k) + AD_SON, ham):
                return sid
        return None


AES = 2                              # AniList'ten bulunan bağın kural sürümü (1: kısa adlar yanlış eşleşebiliyordu)
JP = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
ANIME_SORGU = """query($s:String){Page(perPage:5){media(search:$s,type:ANIME,isAdult:false){idMal title{romaji english native} synonyms}}}"""


def _sade(t):
    """Her dilde karşılaştırma: harf ve rakam dışındakiler atılır."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(t or "")).lower())


def anime_adi_adayi(baslik):
    """Başlıktan seri adı: Japonca başlıkta 『』 ya da 「」 içi, değilse ilk ayraca kadar olan bölüm."""
    m = re.search(r"『([^』]{2,80})』", baslik) or re.search(r"「([^」]{2,80})」", baslik)
    a = m.group(1) if m else re.split(r"\s[–|-]\s|：|【", baslik)[0]
    a = re.sub(r"第\s*[\d０-９]+\s*期.*$|\b(?:season|part)\s*\d+.*$|\b\d+(?:st|nd|rd|th) season.*$|\b(?:official|main|teaser|final|new)?\s*(?:trailer|teaser|pv)\b.*$", "", a, flags=re.I)
    return a.strip(" -–|「」『』")


def seri_adi_bul(x, temiz, es):
    """Katalogda adıyla bulunamayan ya da Japonca yazılmış seriyi AniList'te arar: resmî Latin harfli ad ("sad") ve katalog bağı.
    Ad yalnızca birebir aynıysa kabul edilir; çevirmene verilir ki seri adını kendisi okumaya çalışmasın."""
    a = anime_adi_adayi(temiz)
    if len(_sade(a)) < 3:
        return
    try:
        d = json.loads(getir(ANILIST, veri=json.dumps({"query": ANIME_SORGU, "variables": {"s": a}}).encode(),
                             basliklar={"Content-Type": "application/json", "Accept": "application/json"}))
        L = (((d.get("data") or {}).get("Page") or {}).get("media")) or []
    except Exception:
        return
    finally:
        time.sleep(0 if os.environ.get("ANIMELOG_ARASIZ") else 2.1)     # AniList: dakikada 30 istek
    for m in L:
        t = m.get("title") or {}
        if _sade(a) in {_sade(y) for y in [t.get("romaji"), t.get("english"), t.get("native")] + list(m.get("synonyms") or [])} - {""}:
            x["sad"] = (t.get("english") if not JP.search(temiz) else None) or t.get("romaji") or t.get("english") or ""
            sid = es.malden(m.get("idMal"))
            sid = sid or es.bul(t.get("romaji")) or es.bul(t.get("english"))
            if sid and not x.get("aid"):
                x["aid"], x["aes"] = sid, AES
            return


def yt_api(yol, **p):
    h = {"X-Goog-Api-Key": os.environ["YOUTUBE_API_KEY"].strip()}      # anahtar adreste değil başlıkta: hata metnine girmez
    return json.loads(getir(YT_API + yol + "?" + urllib.parse.urlencode(p), basliklar=h))


def kanal_api(kid):
    """Kanalın son 15 yüklemesi resmî API'den: ([{vid, ham, ac, yay, sn}], kanal adı)."""
    d = yt_api("playlistItems", part="snippet,contentDetails", playlistId="UU" + kid[2:], maxResults=15)
    L = [x for x in d.get("items") or [] if (x.get("contentDetails") or {}).get("videoId")]
    if not L:
        return [], ""
    v = yt_api("videos", part="contentDetails", id=",".join(x["contentDetails"]["videoId"] for x in L), maxResults=50)
    sure = {}
    for x in v.get("items") or []:
        m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", (x.get("contentDetails") or {}).get("duration") or "")
        if m:
            g, sa, dk, sn = (int(y or 0) for y in m.groups())
            sure[x["id"]] = g * 86400 + sa * 3600 + dk * 60 + sn
    out = []
    for x in L:
        s, c = x.get("snippet") or {}, x["contentDetails"]
        out.append({"vid": c["videoId"], "ham": html.unescape(s.get("title") or "").strip(), "ac": s.get("description") or "",
                    "yay": c.get("videoPublishedAt") or s.get("publishedAt") or "", "sn": sure.get(c["videoId"], 0), "link": None})
    return out, (L[0].get("snippet") or {}).get("channelTitle") or ""


def kanal_rss(kid):
    kok = ET.fromstring(getir(YT_FEED.format(id=kid)))
    out = []
    for g in kok.findall("a:entry", ATOM):
        link = ""
        for l in g.findall("a:link", ATOM):
            link = l.get("href") or link
        out.append({"vid": g.findtext("yt:videoId", "", ATOM).strip(), "ham": g.findtext("a:title", "", ATOM).strip(),
                    "ac": g.findtext("m:group/m:description", "", ATOM), "yay": g.findtext("a:published", "", ATOM), "sn": 0, "link": link})
    return out, kok.findtext("a:author/a:name", "", ATOM) or kok.findtext("a:title", "", ATOM)


def shorts_mu(vid):
    """Kısa dikey video mu? youtube.com/shorts/<id> yalnızca gerçek Shorts'ta yönlenmeden açılır. Anlaşılamazsa False."""
    class Yonlenme(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        r = urllib.request.Request(YT_SAYFA.format(yol="shorts/" + urllib.parse.quote(vid)), headers={"User-Agent": UA, "Cookie": _CEREZ}, method="HEAD")
        with urllib.request.build_opener(Yonlenme).open(r, timeout=ZAMAN) as y:
            return y.status == 200
    except Exception:
        return False


def kanal_videolari(k, kid):
    """(videolar, kanal adı). Önce resmî API, olmazsa RSS; ikisi de vermezse nedenini yazar ve [] döner."""
    neden = []
    yollar = ([("API", kanal_api)] if (os.environ.get("YOUTUBE_API_KEY") or "").strip() else []) + [("RSS", kanal_rss)]
    for ad, f in yollar:
        try:
            L, yazar = f(kid)
            if L:
                return L, yazar
            neden.append(f"{ad} boş geldi")
        except urllib.error.HTTPError as e:
            neden.append(f"{ad} HTTP {e.code}")
        except Exception as e:
            neden.append(f"{ad} okunamadı ({type(e).__name__})")
    print(f"  ! {k['ad']}: " + ", ".join(neden))
    return [], ""


ELENEN = set()      # bu çalışmada süzgece takılan videolar; eski listede varsa oradan da çıkar


def anime_haberleri(eski, simdi):
    onbellek = oku(ilk_dosya(KANAL_ONBELLEK), {})
    es = AnimeEslestir()
    eski_ids = {x.get("id"): x for x in eski}
    out, gorulen, calisan = [], set(), 0
    for k in KANALLAR:
        kid = kanal_kimligi(k, onbellek)
        if not kid:
            continue
        videolar, yazar = kanal_videolari(k, kid)
        if not videolar:                              # boş yanıt da hata sayılır
            continue
        calisan += 1
        n_al = 0
        for v in videolar:
            vid, ham = v["vid"], v["ham"]
            try:
                ts = int(datetime.fromisoformat(v["yay"].replace("Z", "+00:00")).timestamp() * 1000)
            except ValueError:
                continue
            if not vid or simdi - ts > GUN_MS or ts > simdi + 3600000:
                continue
            if "/shorts/" in (v["link"] or "") or not DAHIL.search(ham) or HARIC.search(ham) or v["sn"] > EN_UZUN or \
                    (v["link"] is None and 0 < v["sn"] <= 180 and "yt_" + vid not in eski_ids and shorts_mu(vid)):
                ELENEN.add("yt_" + vid)
                continue
            temiz = baslik_temizle(ham, yazar or k["ad"])
            imza = norm(re.sub(r"\b(sub|dub|english|subtitled|dubbed)\b", "", temiz, flags=re.I))
            if imza in gorulen:
                continue
            gorulen.add(imza)
            e = eski_ids.get("yt_" + vid) or {}
            if kusurlu(e):
                e = {**e, "tr": 0}                        # yarım kesilmiş özet yeniden çevrilir
            kat, sz = kategori(ham)
            x = {"id": "yt_" + vid, "yt": vid, "baslik": e.get("baslik") if e.get("tr") else turkcelestir(temiz),
                 "ozet": e.get("ozet") if e.get("tr") else aciklama_ozet(v["ac"]),
                 "kanal": k["ad"], "kat": kat, "ts": ts, "sure": sure_yaz(v["sn"]) or e.get("sure", ""), "aid": es.bul(temiz)}
            if e.get("sad"):
                x["sad"] = e["sad"]
            if not x["aid"] and e.get("aid") and e.get("aes") == AES:
                x["aid"], x["aes"] = e["aid"], AES        # daha önce AniList'ten bulunmuş eşleşme
            if (not x["aid"] or JP.search(temiz)) and (not e.get("sad") or e.get("aes", AES) != AES):      # eski kuralla bağlanan yeniden aranır
                seri_adi_bul(x, temiz, es)
            if sz:
                x["sz"] = sz
            if re.search(r"teaser|特報|ティザー", ham, re.I):
                x["teaser"] = 1
            if e.get("tr"):
                x["tr"] = 1
            if e.get("th"):
                x["th"] = e["th"]
            x["_ham"], x["_ham_ozet"] = temiz, aciklama_ozet(v["ac"])
            out.append(x)
            n_al += 1
        print(f"  {k['ad']:<16} → {yazar or '?'}: {n_al} fragman")
    if not KANAL_ONBELLEK_YAZMA[0]:
        try:
            yaz(KANAL_ONBELLEK, onbellek)
        except OSError:
            pass
    return out, calisan


KANAL_ONBELLEK_YAZMA = [False]

# ---------------------------------------------------------------- manga: RSS + manga-v1.json
MANGA_IPUCU = re.compile(r"\bmanga\b|\bmanhwa\b|\bmanhua\b|\bwebtoon\b|\bone-shot\b|\bserialization\b|\bchapter\b|\bvolume\b", re.I)
MANGA_HARIC = re.compile(r"\b(light novel|novel series|game|figure|live-action film|box office|stage play|"
                         r"blu-ray|anime film ranks|episode \d|crunchyroll adds|streams)\b", re.I)


def manga_kategori(t, d=""):
    UY = r"\b(gets|get|receives?|inspires?)\b[^.]{0,40}\banime\b|\banime adaptation\b|\banime announced\b|\bTV anime\b"
    if re.search(UY, t, re.I):
        return "uyarlama"
    if re.search(r"\b(ends?|ending|final chapter|final volume|concludes?|to end|wraps? up)\b", t, re.I):
        return "final"
    if re.search(r"\b(hiatus|on break|resumes?|returns?|revival|restarts?)\b", t, re.I):
        return "ara"
    if re.search(r"\b(award|wins?|nominees?|ranks?|ranking|million copies|copies in circulation|sales|best-?selling)\b", t, re.I):
        return "odul"
    if re.search(r"\b(launch(?:es)?|new manga|new series|debuts?|one-shot|starts?)\b", t, re.I):
        return "yeni-seri"
    return "uyarlama" if re.search(UY, d[:300], re.I) else "haber"      # açıklamadaki anime sözü ancak başlık başka bir şey söylemiyorsa


ES_SURUM = 4     # eşleştirme kuralları değişince artar; eski sürümle bağlanmış kapaklar yeniden aranır
FIIL = r"(?:launch(?:es|ed)?|starts?|debuts?|begins?|publish(?:es)?|draws?|pens?|adds?|licenses?|gets?|ends?|resumes?|returns?|reveals?|announces?|plans?|teases?|unveils?)"
GENEL = {"korean", "japanese", "chinese", "taiwanese", "american", "french", "digital", "global", "international", "english", "vertical", "popular",
         "weekly", "monthly", "original", "adult", "ai", "naver", "kakao", "lezhin", "tapas", "viz", "k", "shonen jump", "manga plus", "industry", "this", "these",
         "new", "light novel", "novel", "series", "one shot", "spinoff", "spin off", "sequel", "manga", "anime", "new series", "light"}
SAHIP_ARDI = re.compile(r"^ (?:s|creator|creators|author|authors|artist|artists|mangaka|writer|illustrator|team|staff)\b")


class MangaEslestir:
    def __init__(self):
        self.k = [x for x in oku(MANGA_KAT, []) if isinstance(x, dict) and x.get("id")]
        self.ad, self.tam = [], {}
        for x in self.k:
            for a in [x.get("ad"), x.get("al")] + list(x.get("syn") or x.get("synonyms") or []):
                n = norm(a)
                if not n:
                    continue
                if n not in self.tam or (x.get("pop") or 0) > (self.tam[n].get("pop") or 0):
                    self.tam[n] = x
                if len(n) >= 5 or (" " in n and len(n) >= 4):
                    self.ad.append((n, x))
        self.ad.sort(key=lambda z: (-len(z[0]), -(z[1].get("pop") or 0)))

    def bul(self, baslik, adaylar=()):
        # 1) başlıktan çıkarılan seri adı adayları birebir katalogda mı
        for a in adaylar:
            k = self.tam.get(norm(a))
            if k:
                return k
        # 2) başlığın içinde geçen katalog adı; "X's ...", "X Creator ..." gibi yazarı tanıtan kullanımlar sayılmaz
        t = " " + norm(baslik) + " "
        for n, x in self.ad:
            i = t.find(" " + n + " ")
            while i >= 0:
                ard = t[i + len(n) + 1:]
                kisa = " " not in n and len(n) < 8 and not re.match(r" (manga|manhwa|manhua|anime)\b", ard)
                if not SAHIP_ARDI.match(ard) and not kisa:
                    return x
                i = t.find(" " + n + " ", i + 1)
        return None


def aday_adlar(baslik):
    """Haber başlığından seri adı adayları (en olasıdan başlayarak).
    'Taiyo Matsumoto Launches New Mukashi no Hanashi Manga' -> 'Mukashi no Hanashi'
    'K Manga Adds Aging Villainess Seeks Precious Grandchild Manga' -> 'Aging Villainess Seeks Precious Grandchild'
    'Sakana Sakatsuki's Star Tripper Manga Gets Anime' -> 'Star Tripper'"""
    t = re.sub(r"\s+", " ", html.unescape(baslik or "")).strip()
    out = []

    def ekle(a):
        a = re.sub(r"^.*['’]s\s+", "", a) if re.search(r"['’]s\s", a) else a
        a = re.sub(r"^(?:.*?\b" + FIIL + r"\s+)", "", a, flags=re.I) if re.search(r"\b" + FIIL + r"\b", a, re.I) else a
        a = re.sub(r"^(?:the\s+)?(?:new|final|spinoff|spin-off|sequel|prequel|1st|2nd|3rd|\d+th)\s+", "", a, flags=re.I)
        a = re.sub(r"\s+" + FIIL + r"$", "", a.strip(), flags=re.I)
        a = re.sub(r"['’]s$", "", a.strip()).strip(" '\"“”‘’:,-–")
        if len(norm(a)) >= 3 and norm(a) not in GENEL and norm(a) not in (norm(x) for x in out):
            out.append(a)
    parcalar = [m.start() for m in re.finditer(r"\s(?:Manga|Manhwa|Manhua|Webtoon)\b", t, re.I)]
    for poz in ([parcalar[-1]] if parcalar else []) + parcalar[:1]:
        ekle(t[:poz])
    m = re.match(r"(.+?)\s+(?:Anime|Novel|Light Novel)\b", t)
    if m:
        ekle(m.group(1))
    for q in re.findall(r"[\"“]([^\"”]{3,80})[\"”]", t):
        ekle(q)
    return out[:4]


def aday_ad(baslik):
    a = aday_adlar(baslik)
    return a[0] if a else ""


ANILIST_SORGU = """query($s:String){Page(perPage:5){media(search:$s,type:MANGA,isAdult:false){id title{romaji english native} synonyms
startDate{year} averageScore genres format countryOfOrigin coverImage{large medium}}}}"""
# sitenin (index.html GN) ve manga_katalog_cek.py'nin tür harfleriyle aynı olmalı
TUR = {"Action": "a", "Adventure": "m", "Comedy": "k", "Drama": "d", "Fantasy": "f", "Romance": "r",
       "Sci-Fi": "b", "Slice of Life": "g", "Mystery": "z", "Horror": "h", "Psychological": "p",
       "Sports": "s", "Supernatural": "o", "Thriller": "t", "Mecha": "M", "Music": "u", "Ecchi": "e"}


def _benzer(a, b):
    if not a or not b:
        return False
    if a == b:
        return True
    k, u = sorted((a, b), key=len)
    # biri ötekinin içinde geçiyorsa bütün kelimelerle ve yeterince uzun olmalı ("korean" ⊂ "korean war" sayılmaz)
    if f" {k} " in f" {u} " and (len(k) >= 0.6 * len(u) or len(k.split()) >= 3):
        return True
    x, y = set(a.split()), set(b.split())
    return len(x & y) / max(1, len(x | y)) >= 0.6


def anilist_ara(ad):
    if not ad or len(norm(ad)) < 3:
        return None
    try:
        veri = json.dumps({"query": ANILIST_SORGU, "variables": {"s": ad}}).encode()
        d = json.loads(getir(ANILIST, veri=veri, basliklar={"Content-Type": "application/json", "Accept": "application/json"}))
        L = (((d.get("data") or {}).get("Page") or {}).get("media")) or []
        if not L and (d.get("data") or {}).get("Media"):
            L = [d["data"]["Media"]]
    except Exception:
        return None
    na = norm(ad)
    for m in L:
        t = m.get("title") or {}
        adlar = [norm(t.get("romaji")), norm(t.get("english")), norm(t.get("native"))] + [norm(s) for s in (m.get("synonyms") or [])]
        if not any(_benzer(na, a) for a in adlar):
            continue
        cv = m.get("coverImage") or {}
        ulke = {"KR": "manhwa", "CN": "manhua", "TW": "manhua"}.get(m.get("countryOfOrigin"), "manga")
        return {"id": m.get("id"), "ad": t.get("english") or t.get("romaji") or ad, "img": cv.get("large") or cv.get("medium") or "",
                "img_k": cv.get("medium") or "", "puan": round(m["averageScore"] / 10, 1) if m.get("averageScore") else None,
                "yil": (m.get("startDate") or {}).get("year"), "fmt": ulke,
                "tur": "".join(TUR[g] for g in (m.get("genres") or []) if g in TUR)}
    return None


def rss_an(p):
    """RSS tarihini an (ms) yapar. Saat dilimi yazmayan tarih, çalıştıran bilgisayarın saati değil UTC sayılır."""
    z = email.utils.parsedate_to_datetime(p)
    return int((z if z.tzinfo else z.replace(tzinfo=timezone.utc)).timestamp() * 1000)


def rss_oku(kaynak):
    kok = ET.fromstring(getir(kaynak["url"]))
    for it in kok.iter("item"):
        gorsel = ""
        for el in it:
            tag = el.tag.split("}")[-1]
            if tag in ("enclosure", "content", "thumbnail") and (el.get("url") or "").startswith("http") and \
                    (tag != "enclosure" or (el.get("type") or "image").startswith("image")):
                gorsel = el.get("url")
                break
        yield {"t": html.unescape(it.findtext("title") or "").strip(), "u": (it.findtext("link") or "").strip(),
               "d": it.findtext("description") or "", "p": it.findtext("pubDate") or "",
               "c": " ".join((c.text or "") for c in it.findall("category")), "g": (it.findtext("guid") or "").strip(), "img": gorsel}


# haber dışı yazılar: inceleme, röportaj, köşe yazısı, liste (yalnızca haberler ve basın bültenleri alınır)
YAZI_HARIC = re.compile(r"\breview\b|\binterview\b|\bcolumn\b|\bpreview guide\b|\bthe list\b|\bthis week in\b|\bforum\b|\bpodcast\b|"
                        r"\bnorth american? (?:anime|manga)\b.*\breleases\b|\bthe fall \d|\bthe winter \d|\bthe spring \d|\bthe summer \d|\bnovel \d+\b", re.I)


def haber_mi(url, baslik="", kategori=""):
    u = url or ""
    if "animenewsnetwork.com" in u and not re.search(r"/(?:news|press-release|interest)/", u):
        return False
    if YAZI_HARIC.search(baslik or "") or re.search(r"\breview|\binterview|\bcolumn|\bfeature", kategori or "", re.I):
        return False
    return True


def slug_baslik(url):
    m = re.search(r"/\d{4}-\d{2}-\d{2}/([^/]+)/", url or "")
    return m.group(1).replace("-", " ") if m else ""


def manga_bagla(x, ham, es, eski=None):
    """Haberi bir mangaya bağlar: katalog (aday adlar, sonra başlık içi), yoksa AniList araması (en çok 3 aday)."""
    eski = eski or {}
    adaylar = aday_adlar(ham)
    k = es.bul(ham, adaylar)
    if not k and eski.get("es") == ES_SURUM and eski.get("mid"):
        for key in ("mid", "img", "p", "y", "g", "fmt", "ad"):
            if eski.get(key) is not None:
                x[key] = eski[key]
        if eski.get("th"):
            x["th"] = eski["th"]
        x["es"] = ES_SURUM
        return
    if not k:
        for a in adaylar[:3]:
            k = anilist_ara(a)
            time.sleep(0.8)
            if k:
                break
    for key in ("mid", "ad", "p", "y", "g", "fmt"):
        x.pop(key, None)
    x["mid"], x["img"] = None, ""
    if k:
        x.update({"mid": k.get("id"), "ad": k.get("ad"), "img": (k.get("img") or "").replace("/cover/medium/", "/cover/large/"), "p": k.get("puan"),
                  "y": k.get("yil"), "g": k.get("tur") or "", "fmt": k.get("fmt") or "manga"})
        x["_img_k"] = k.get("img_k") or k.get("img") or ""
        if eski.get("es") == ES_SURUM and eski.get("mid") == x["mid"] and eski.get("th"):
            x["th"] = eski["th"]
    x["es"] = ES_SURUM


def manga_haberleri(eski, simdi):
    es = MangaEslestir()
    eski_ids = {x.get("id"): x for x in eski}
    out, calisan, gorulen = [], 0, set()
    for kaynak in MANGA_RSS + MANGA_YEDEK:
        if kaynak in MANGA_YEDEK:
            if calisan:
                break
            print(f"  Ana kaynak yanıt vermedi, yedek deneniyor: {kaynak['ad']}")
        n_al = 0
        try:
            ogeler = list(rss_oku(kaynak))
        except Exception as e:
            print(f"  ! {kaynak['ad']}: akış okunamadı ({e})")
            continue
        if not ogeler:                                # boş yanıt da hata sayılır
            print(f"  ! {kaynak['ad']}: akış boş geldi")
            continue
        calisan += 1
        for o in ogeler:
            try:
                ts = rss_an(o["p"])
            except (TypeError, ValueError):
                continue
            if simdi - ts > GUN_MS or ts > simdi + 3600000:
                continue
            ozet_ham = etiket_temizle(o["d"])
            ilgili = re.search(r"\bmanga\b|\bmanhwa\b|\bmanhua\b|\bwebtoon\b", o["c"], re.I) or MANGA_IPUCU.search(o["t"])
            if not ilgili or MANGA_HARIC.search(o["t"]) and not re.search(r"\bmanga\b", o["t"], re.I):
                continue
            if not haber_mi(o["u"], o["t"], o["c"]):
                continue
            m = re.search(r"/(\d{4}-\d{2}-\d{2}/[^/]+)/\.?(\d+)", o["u"]) or re.search(r"(\d+)\s*$", o["g"] or o["u"])
            hid = kaynak["ad"].lower() + "_" + (m.groups()[-1] if m else hashlib.md5(o["u"].encode()).hexdigest()[:10])
            if norm(o["t"]) in gorulen:                 # aynı haber ikinci kez girmez
                continue
            gorulen.add(norm(o["t"]))
            e = eski_ids.get(hid) or {}
            if kusurlu(e):
                e = {**e, "tr": 0}
            x = {"id": hid, "baslik": e.get("baslik") if e.get("tr") else o["t"],
                 "ozet": e.get("ozet") if e.get("tr") else kisa_ozet(ozet_ham), "kaynak": kaynak["ad"], "url": o["u"],
                 "kat": manga_kategori(o["t"], ozet_ham), "ts": ts, "mid": None, "img": ""}
            if e.get("tr"):
                x["tr"] = 1
            if o.get("img"):
                x["_gor"] = o["img"]
            if e.get("gor"):
                x["gor"] = e["gor"]
            manga_bagla(x, o["t"], es, e)
            if not x.get("mid") and e.get("th") and e.get("es") == ES_SURUM:
                x["th"] = e["th"]                       # haberin kendi görseli önceden gömülmüştü
            x["_ham"] = o["t"]
            x["_ham_ozet"] = kisa_ozet(ozet_ham)
            out.append(x)
            n_al += 1
        print(f"  {kaynak['ad']:<16} → {n_al} manga haberi (son {GUN} gün)")
        KAYNAK["manga"] = kaynak["ad"]
    return out, calisan


KAYNAK = {"manga": ""}


def eski_manga_duzelt(liste):
    """Akışta artık olmayan ama 7 günü dolmamış eski kayıtlar: haber dışı yazılar atılır, eski kurallarla bağlananlar yeniden bağlanır."""
    es, out = None, []
    for x in liste:
        if not haber_mi(x.get("url"), x.get("_ham") or slug_baslik(x.get("url"))):
            continue
        if x.get("es") != ES_SURUM:
            ham = x.get("_ham") or slug_baslik(x.get("url"))
            if ham:
                es = es or MangaEslestir()
                x.pop("th", None)
                manga_bagla(x, ham, es)
        out.append(x)
    return out


def ann_gorseli(url):
    """Haberin kendi sayfasındaki paylaşım görseli (og:image / twitter:image)."""
    if not url or not url.startswith("http"):
        return ""
    try:
        s = getir(url)
    except Exception:
        return ""
    for desen in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)', r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image',
                  r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)'):
        m = re.search(desen, s, re.I)
        if m:
            u = html.unescape(m.group(1)).strip()
            if u.startswith("//"):
                u = "https:" + u
            elif u.startswith("/"):
                p = urllib.parse.urlparse(url)
                u = f"{p.scheme}://{p.netloc}{u}"
            if u.startswith("http") and not re.search(r"logo|default|placeholder", u, re.I):
                return u
    return ""


# ---------------------------------------------------------------- Türkçe çeviri (isteğe bağlı)
HABER_SISTEM = """Sen anime ve manga haberlerini Türkçeye çeviren deneyimli bir editörsün.
Sana bir JSON nesnesi verilecek: her anahtar bir haber kimliği, değeri {"baslik": özgün başlık, "metin": özgün kısa açıklama, "seri_adi": varsa serinin resmî adı}.
Yanıt olarak YALNIZCA şu biçimde bir JSON nesnesi döndür: {"<kimlik>": "<Türkçe başlık>\\n\\n<Türkçe özet>", ...}
Girdideki her kimlik yanıtta aynen bulunmalı; kimlik ekleme ya da atlama.

Kurallar:
1. Başlık kısa, temiz ve doğal Türkçe bir cümle olsun (en fazla 90 karakter). Kanal adı, [ENG SUB], etiket ve emoji yazma.
   Seri adı dışındaki bütün kelimeler Türkçe olmalı; başlıktaki Türkçe kelimeleri küçük harfle yaz (ilk kelime ve özel adlar hariç).
   Seri adının Türkçe karşılığı yoksa adı aynen bırak, eki kesme işaretiyle ekle.
   Örnekler: "Frieren Season 2 | Official Trailer" -> "Frieren 2. Sezon – Resmî Fragman";
   "K Manga Adds Aging Villainess Seeks Precious Grandchild Manga" -> "K Manga, Aging Villainess Seeks Precious Grandchild mangasını ekledi".
2. Özet 1-2 akıcı, tam cümle olsun (en fazla 220 karakter). Normal Türkçe yazım kuralları geçerli: cümleler, kişi ve yer adları
   ile tarihteki ay adları büyük harfle başlar ("11 Ocak 2027'de", "Otogi Katsura"). Metin boşsa ya da yalnızca tanıtım/bağlantı içeriyorsa özeti boş bırak:
   o zaman yanıt yalnızca Türkçe başlıktan oluşur.
3. Seri, karakter, stüdyo, dergi ve kişi adlarını ASLA çevirme ya da bozma (Chainsaw Man, Frieren, MAPPA, Weekly Shonen Jump...).
   Türkçe eki kesme işaretiyle ekle: Frieren'in, MAPPA'nın. "seri_adi" verilmişse seri adını HARFİ HARFİNE öyle yaz.
   Verilmemişse ve ad Japonca yazılmışsa adı Latin harflerine kendin çevirme; olduğu gibi bırak.
4. Orijinalde olmayan bilgi ya da yorum ekleme.
5. "tarih" haberin yayımlandığı gündür. Metindeki bir tarih bundan önceyse geçmiş zaman ("8 Ekim 2026'da başladı"), sonraysa
   şimdiki ya da gelecek zaman ("11 Ocak 2027'de başlıyor") kullan. "tarih" değerini metne yazma."""


def cevirmen():
    mk = mk_yukle()
    if not mk:
        print(f"  Çeviri atlandı: manga_katalog_cek.py yüklenemedi ({_MK[1]}).")
        return None
    for p in ("gemini", "groq"):
        try:
            k, _ = mk.anahtar_al(p, sor=False)
        except Exception:
            k = None
        if k:
            mk._ANAHTAR[p] = k
    if not mk._ANAHTAR:
        print("  Çeviri atlandı: gemini_key.txt / groq_key.txt bulunamadı (başlıklar basit kurallarla Türkçeleştirildi).")
        return None
    mk.SISTEM = HABER_SISTEM

    def cevir(paket):
        try:
            sonuc, etiket = mk.cevir_istek(paket)
            print(f"    {len(sonuc)}/{len(paket)} haber çevrildi ({etiket})")
            return sonuc
        except Exception as e:
            print(f"    Çeviri şu an yapılamadı ({e}); özgün metinle devam ediliyor.")
            return None
    return cevir


def turkceye_cevir(haberler):
    for x in haberler:                            # önceki turda çevrilemeyip akıştan düşmüş haberler
        if not x.get("tr") and not x.get("_ham") and isinstance(x.get("bek"), list) and x["bek"]:
            x["_ham"], x["_ham_ozet"] = x["bek"][0], (x["bek"] + [""])[1]
    yeni = sorted((x for x in haberler if not x.get("tr") and x.get("_ham")), key=lambda x: not x.get("bek"))   # önce bekleyenler
    if not yeni:
        return
    cev = cevirmen()
    if not cev:
        return
    print(f"  {len(yeni)} yeni haber Türkçeye çevriliyor…")
    for i in range(0, len(yeni), 10):
        grup = yeni[i:i + 10]
        paket = {x["id"]: {"baslik": x["_ham"], "metin": (x.get("_ham_ozet") or "")[:600],
                          "tarih": datetime.fromtimestamp(x["ts"] / 1000, TRS).date().isoformat(), **({"seri_adi": x["sad"]} if x.get("sad") else {})} for x in grup}
        sonuc = cev(paket)
        if sonuc is None:
            return
        for x in grup:
            s = sonuc.get(x["id"])
            if not isinstance(s, str) or not s.strip():
                continue
            parca = re.split(r"\n\s*\n|\n", s.strip(), maxsplit=1)
            b = parca[0].strip().strip('"“”')
            if not b:
                continue
            kay = (x.get("_ham_ozet") or "") + " " + (x.get("sad") or "")
            x["baslik"] = yazim(b, kay)[:120]
            x["ozet"] = kisa_ozet(yazim(parca[1], kay), 2, 260) if len(parca) > 1 and parca[1].strip() else ""
            x["tr"] = 1


def bekleyenleri_isaretle(haberler):
    """Çevrilemeyen haber özgün metniyle birlikte işaretlenir; site "Çevirisi bekleniyor" yazar, sonraki tur yeniden dener."""
    n = 0
    for x in haberler:
        if x.get("tr"):
            x.pop("bek", None)
        elif x.get("_ham"):
            x["bek"] = [x["_ham"][:200], (x.get("_ham_ozet") or "")[:600]]
        n += bool(x.get("bek"))
    return n


# ---------------------------------------------------------------- birleştir, 7 gün temizliği, yaz
def birlestir(eski, yeni, simdi):
    d = {}
    for x in eski:
        if isinstance(x, dict) and x.get("id") and isinstance(x.get("ts"), (int, float)) and simdi - x["ts"] <= GUN_MS:
            d[x["id"]] = x
    for x in yeni:
        d[x["id"]] = x                           # aynı haber yeniden geldiyse güncel bilgi geçerli
    for k in ELENEN:
        d.pop(k, None)
    return tekrarsiz(d.values())[:EN_FAZLA]


def gorseller(anime, manga, gom):
    if not gom:
        for x in anime + manga:
            x.pop("th", None)
        for x in manga:                               # kapağı olmayan haberde haberin kendi görselinin adresi
            if not x.get("img") and not x.get("gor"):
                g = x.get("_gor") or ann_gorseli(x.get("url"))
                if g:
                    x["gor"] = g
        return
    for x in anime:
        if not x.get("th"):
            x["th"] = gomulu_resim(YT_IMG.format(id=x["yt"])) or \
                gomulu_resim(YT_IMG.format(id=x["yt"]).replace("mqdefault", "default"))
    for x in manga:
        if not x.get("th") and (x.get("_img_k") or x.get("img")):
            x["th"] = gomulu_resim(x.get("_img_k") or x.get("img"), 60000)      # katalog ya da AniList kapağı
        if not x.get("th") or not x.get("mid"):
            g = x.get("gor") or x.get("_gor") or ann_gorseli(x.get("url"))   # haberin kendi görseli
            if g:
                x["gor"] = g
                if not x.get("th"):
                    kucuk = re.sub(r"/thumbnails/[a-z]+\d+x\d+/", "/thumbnails/max300x400/", g)
                    x["th"] = (kucuk != g and gomulu_resim(kucuk, 110000)) or gomulu_resim(g, 110000)
        if not x.get("th"):
            print(f"  ! kapak bulunamadı: {x.get('baslik', '')[:70]}")
    for x in anime + manga:
        if not x.get("th"):
            x.pop("th", None)


# ---------------------------------------------------------------- güvenlik freni ve yazma
ZORUNLU = {"anime": ("id", "yt", "baslik", "ts"), "manga": ("id", "baslik", "url", "ts")}


def haber_freni(veri):
    """Yazmaya engel neden ("" ise sorun yok)."""
    if not isinstance(veri, dict) or veri.get("v") != 1:
        return "dosya beklenen biçimde değil"
    for b, alanlar in ZORUNLU.items():
        L = veri.get(b)
        if not isinstance(L, list):
            return f"{b} bölümü yok"
        if len({x.get("id") for x in L if isinstance(x, dict)}) != len(L):
            return f"{b} bölümünde yinelenen ya da bozuk kayıt var"
        for x in L:
            if any(not x.get(a) for a in alanlar) or isinstance(x["ts"], bool) or not isinstance(x["ts"], (int, float)):
                return f"{b} bölümünde eksik alanlı kayıt var"
    if not veri["anime"] and not veri["manga"]:
        return "iki bölüm de boş"
    return ""


def bolum_sec(ad, yeni, eski, calisan, toplam):
    """Bölümün yazılacak listesi ve eski hâliyle kaldıysa nedeni. Kaynak yanıt vermediyse ya da liste boşalıyorsa eskisi aynen kalır."""
    if not calisan:
        return eski, f"{ad}: {toplam} kaynaktan hiçbiri veri vermedi"
    if not yeni and eski:
        return eski, f"{ad}: kaynaklar açıldı ama son {GUN} güne ait haber çıkmadı"
    return yeni, ""


def web_kopyasi(veri):
    """public'e giden kopya: gömülü önizleme resimleri çıkarılır."""
    return {**veri, **{b: [{k: v for k, v in x.items() if k != "th"} for x in veri[b]] for b in ("anime", "manga")}}


def web_yaz(veri):
    """public\\haberler-v1.json: önce fren, sonra tarihli yedek, atomik yazım ve diskten geri okuyup denetim."""
    w = web_kopyasi(veri)
    neden = haber_freni(w)
    if neden:
        return neden
    _MK[0].yedekle(WEB_OUT)
    yaz(WEB_OUT, w)
    return "" if oku(WEB_OUT, None) == w else "yazılan dosya doğrulanamadı; yedek klasöründeki kopyayı kullan"


def temizle_ic(liste):
    for x in liste:
        for k in [k for k in x if k.startswith("_")]:
            x.pop(k)


def main():
    a = sys.argv[1:]
    test = "--test" in a
    if not yerlestir():
        return 1
    KANAL_ONBELLEK_YAZMA[0] = test
    simdi = simdi_ms()
    eski = oku(ilk_dosya(OUT), {})
    if not isinstance(eski, dict):
        eski = {}
    ea, em = ([x for x in (eski.get(b) or []) if isinstance(x, dict)] for b in ("anime", "manga"))
    ilk_a, ilk_m = json.loads(json.dumps(ea)), json.loads(json.dumps(em))      # fren için eski hâlin kopyası
    sil_a = sum(1 for x in ea if isinstance(x, dict) and simdi - (x.get("ts") or 0) > GUN_MS)
    sil_m = sum(1 for x in em if isinstance(x, dict) and simdi - (x.get("ts") or 0) > GUN_MS)
    print(f"Animelog Haberler · son {GUN} gün" + (" · TEST (dosyalara yazılmaz)" if test else ""))
    print("\nAnime fragmanları (YouTube resmi kanallar):")
    ya, ca = anime_haberleri(ea, simdi)
    print("\nManga haberleri:")
    ym, cm = manga_haberleri(em, simdi)
    if not ca and not cm:
        print("\n*** GÜVENLİK FRENİ: hiçbir haber kaynağı veri vermedi. Hiçbir dosyaya yazılmadı, eski haberler duruyor. ***")
        return 2
    yeni_ids = {x["id"] for x in ym}
    em = [x for x in em if not isinstance(x, dict) or x.get("id") in yeni_ids] + eski_manga_duzelt(
        [x for x in em if isinstance(x, dict) and x.get("id") not in yeni_ids and simdi - (x.get("ts") or 0) <= GUN_MS])
    anime, manga = birlestir(ea, ya, simdi), birlestir(em, ym, simdi)
    if "--ceviri-yok" not in a:
        print()
        turkceye_cevir(anime + manga)
    bekleyen = bekleyenleri_isaretle(anime + manga)
    if bekleyen:
        print(f"  {bekleyen} haberin çevirisi bekliyor; özgün diliyle yayınlanacak, sonraki çalışmada yeniden denenecek.")
    gorseller(anime, manga, "--gorselsiz" not in a and not test)
    temizle_ic(anime)
    temizle_ic(manga)
    anime, kal_a = bolum_sec("Anime haberleri", anime, ilk_a, ca, len(KANALLAR))
    manga, kal_m = bolum_sec("Manga haberleri", manga, ilk_m, cm, len(MANGA_RSS))
    for x in anime + manga:                       # tarih geçtikçe fiil de değişir; her turda bütün listeye uygulanır
        if x.get("tr"):
            x["baslik"] = baslik_yazim(zaman_duzelt(x.get("baslik"), x["ts"], simdi))
            x["ozet"] = zaman_duzelt(x.get("ozet"), x["ts"], simdi)
    veri = {"v": 1, "guncelleme": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "anime": anime, "manga": manga}
    for x in anime:                               # süreyi yalnızca dosyaya girecek, süresi bilinmeyen videolar için bul
        if not x.get("sure"):
            x["sure"] = sure_bul(x["yt"])
    if not kal_a:                                 # süresi sonradan öğrenilen uzun videolar (RSS süre vermez)
        anime = [x for x in anime if sure_sn(x.get("sure")) <= EN_UZUN] or anime
        veri["anime"] = anime
    gun = lambda ts: f"{(simdi - ts) / 3600000:.0f} sa önce" if simdi - ts < 86400000 else f"{(simdi - ts) // 86400000} gün önce"
    print(f"\nAnime: {len(anime)} fragman · Manga: {len(manga)} haber · silinen eski kayıt: {sil_a} anime, {sil_m} manga")
    for x in anime:
        print(f"  [A] {gun(x['ts']):>11} · {x['kat']:<10} · {x['kanal']:<14} · {x['baslik'][:70]}" + (f" (aid {x['aid']})" if x.get("aid") else ""))
    for x in manga:
        print(f"  [M] {gun(x['ts']):>11} · {x['kat']:<10} · {x['kaynak']:<5} · {x['baslik'][:70]}" + (f" (mid {x['mid']})" if x.get("mid") else ""))
    if test:
        print("\nTEST: hiçbir dosyaya yazılmadı.")
        return 0
    neden = haber_freni(veri)
    if neden:
        print(f"\n*** GÜVENLİK FRENİ: haberler YAZILMADI ({neden}). Eski haberler duruyor. ***")
        return 2
    yaz(OUT, veri)
    b = os.path.getsize(OUT)
    print(f"\nYazıldı: haberler-v1.json ({b / 1024:.0f} KB).")
    print("Claude sürümü: Manga > Keşfet > 'Kataloğu güncelle' ile ya da Haberler sekmesindeki 'Haber dosyasını yükle' ile seç (eskisinin yerine geçer).")
    kalan = [k for k in (kal_a, kal_m) if k]
    if ROBOT:
        yaz(os.path.join(HERE, "haber-durum.json"), {
            "anime": {"tamam": not kal_a, "neden": kal_a, "calisan": ca, "toplam": len(KANALLAR), "adet": len(anime)},
            "manga": {"tamam": not kal_m, "neden": kal_m, "kaynak": KAYNAK["manga"], "adet": len(manga)}, "ceviri_bekleyen": bekleyen})
    elif SITE:
        neden = web_yaz(veri)
        if neden:
            print(f"\n*** GÜVENLİK FRENİ: public\\haberler-v1.json YAZILMADI ({neden}). ***")
            return 2
        print(f"public\\haberler-v1.json güncellendi ({os.path.getsize(WEB_OUT) / 1024:.0f} KB). Siteyi yayınlamak için Yayinla.bat.")
        if not _MK[0].sizinti_denetimi():
            return 1
    else:
        print("Web sitesi: haberler-v1.json dosyasını Animelog-site\\public içine kopyala, sonra Yayinla.bat.")
    for k in kalan:
        print(f"UYARI: {k}. Bu bölümün eski haberleri olduğu gibi bırakıldı.")
    return 3 if kalan else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nDurduruldu.")
        sys.exit(1)
    except Exception as e:
        print(f"\nHata: {e}")
        sys.exit(1)
