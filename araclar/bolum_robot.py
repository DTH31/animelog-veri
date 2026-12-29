# -*- coding: utf-8 -*-
"""Animelog bölüm robotu (yalnızca GitHub'da çalışır; .github/workflows/bolumler.yml çağırır).

  python3 araclar/bolum_robot.py     veri/bolum-v1.json (siteye giden), rapor/bolum-rapor.md ve rapor/bolum-durum.json yazar

Süren, ara veren ya da bölümü boş mangalar ile toplamı bilinmeyen anime sezonları izlenir. Katalog dosyalarına (manga-v1.json,
anime-db-v3.json) hiç yazılmaz; site bu küçük dosyayı kataloğun üstüne uygular, dosya gelmezse eskisi gibi çalışır.

Kurallar
- Yayınlanan son bölüm (yay) ile toplam bölüm (bol) ayrı alandır; yayınlanan sayı hiçbir zaman toplam yazılmaz.
- "Bitti" için iki kaynak ya da şartları tutan MangaUpdates (tek_engel) ve art arda iki tarama gerekir. AniList ile MyAnimeList biten seride aylarca
  geride kalabildiği için MangaUpdates tek başına da yeter: eşleşme yazar ve yılla doğrulanmış, son bölüm toplama ulaşmış, son bölüm 30 günden eski olmalı.
- Toplam: iki kaynağın aynı sayısı, yoksa MangaUpdates'in genel sayısı (ana hikâye). İkisi de yoksa seri toplamsız "bitti" olur.
  Ana hikâyesi biten seri, yan hikâyesi sürse de "bitti"dir (yan:1). İptal edilen seri "yarım kaldı"dır (dur:B + yarim:1).
- bol küçülmez, yay küçülmez, bitmiş seri kendiliğinden "sürüyor" olmaz (yalnızca DUZELT ile), katalogda olmayan kimlik girmez.
- MangaUpdates'in "completed" alanı çevirinin bittiğini anlatır, serinin bittiği anlamına gelmez; durum "status" yazısından okunur. Sayı önce bu yazıdaki
  "652 Chapters (Ongoing)" bölümünden, yoksa çevrilen son bölümden (latest_chapter) okunur.
- MangaUpdates, lisanslanan seride çeviriyi izlemeyi bırakabilir ya da yalnızca son sezonun numarasını verir. Yazıda sayı yoksa ve kalan sayı
  cilt sayısına, yaşa ya da sezona göre fazla küçükse "şüpheli" olur ve hiçbir yerde gösterilmez.
- Detective Conan AniList numarasıyla izlenir (kullanıcı kararı, 25 Ara 2026).
- MangaUpdates istekleri aralıklı gider ve bulunan eşleşme saklanır (kullanım koşulu: aralıklı istek, önbellek, kaynak gösterme)."""
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
from datetime import datetime, timedelta, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from difflib import SequenceMatcher
from haber_robot import KOK, TR, VERI, oku, siteden, tarih, yaz  # noqa: E402
from takvim_robot import HIZLI, MAL, al, istek, sayi  # noqa: E402

RAPOR = os.environ.get("ANIMELOG_RAPOR") or os.path.join(KOK, "rapor")
DURUM, ESKI_ONIZLE, METIN = (os.path.join(RAPOR, "bolum-" + a) for a in ("durum.json", "onizleme.json", "rapor.md"))
SITEYE = os.path.join(VERI, "bolum-v1.json")
MU = os.environ.get("ANIMELOG_MU_API") or "https://api.mangaupdates.com/v1/"
MU_ARA = 1.2                            # MangaUpdates istekleri arası bekleme (saniye)
SURE = int(os.environ.get("ANIMELOG_SURE") or 80) * 60      # bir turda MangaUpdates'e ayrılan en uzun süre; kalan seri sonraki tura kalır
TURLER = {"manga": {"manga", "doujinshi", "oel"}, "manhwa": {"manhwa"}, "manhua": {"manhua"}}
UZUN = {21: 1180, 235: 1224}             # sitede toplamı bilerek boş tutulan seriler; 25 Ara 2026'da AniList'teki son bölüm (sitedeki YAYV)
UZUN_T = "2026-12-25T00:00:00Z"
# elle düzeltme: {"AniList kimliği": değer}
#   120 = yayınlanan doğru sayı · 0 = sayı gösterilmesin · "bitti" ya da ("bitti", 214) · "yarim" ya da ("yarim", 60) = yarım kaldı
#   "ac" = yanlışlıkla bitti görünen seriyi yeniden "sürüyor" yapar (katalogda bitti yazsa da)
DUZELT = {"109728": 0}
#   109728 The Ice Guy and the Cool Girl: kaynaktaki 81, serinin internet sürümünün sayısı
OKU = 2                                 # sayı okuma kuralının sürümü: değişince önceki turun yayınlanan sayısı temel alınmaz
EN_AZ = int(os.environ.get("ANIMELOG_ENAZ") or 400)     # siteye giden dosyada bundan az manga varsa dosya yazılmaz
TEK_GUN = 30                            # MangaUpdates tek başına yeterli olacaksa son bölümün üstünden geçmesi gereken gün
EN_COK_BITEN = 60                       # bir taramada bundan çok seri birden bitiyorsa dosya yazılmaz (kaynak bozulmuş olabilir)
KURAL = 3                               # eşleştirme kuralının sürümü: değişince eşleşmeyenler yeniden aranır
AY = "Oca Şub Mar Nis May Haz Tem Ağu Eyl Eki Kas Ara".split()


class KaynakHatasi(Exception):
    pass


# ---------- kaynaklar ----------
_mu_son, _mu_hata = [0.0], {}          # hata sayacı arama ve seri bilgisi için ayrı tutulur


def mu(yol, veri=None):
    """MangaUpdates isteği. Seri yoksa None; art arda 5 hatada KaynakHatasi."""
    tur = "ara" if veri is not None else "seri"
    for i in range(3):
        if not HIZLI:
            time.sleep(max(0, _mu_son[0] + MU_ARA - time.time()))
        _mu_son[0] = time.time()
        try:
            d = istek(MU + yol, json.dumps(veri).encode() if veri is not None else None, {"Content-Type": "application/json"} if veri is not None else None)
            if not isinstance(d, dict):
                raise ValueError("biçim")
            _mu_hata[tur] = 0
            return d
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _mu_hata[tur] = 0
                return None
            ad = f"HTTP {e.code}"
            bekle = 60 if e.code in (412, 429) else 8
        except (OSError, ValueError) as e:
            ad, bekle = type(e).__name__, 8
        if not HIZLI and i < 2:
            time.sleep(bekle)
    _mu_hata[tur] = _mu_hata.get(tur, 0) + 1
    if _mu_hata[tur] >= 5:
        raise KaynakHatasi(f"MangaUpdates yanıt vermiyor ({ad})")
    return False


def al_manga(ids):                       # version:2 olmadan AniList "arada" olan seriyi de RELEASING diye verir
    q = ("query($i:[Int]){Page(page:1,perPage:50){media(id_in:$i,type:MANGA){id idMal status(version:2) chapters volumes "
         "startDate{year} title{romaji english native} synonyms}}}")
    r = {}
    for i in range(0, len(ids), 50):
        for x in al(q, i=ids[i:i + 50]).get("media") or []:
            r[x["id"]] = x
    return r


def al_durum(ids):
    """Katalogda bitmiş görünen serilerin AniList'teki durumu (yalnızca rapor için)."""
    r = {}
    for i in range(0, len(ids), 50):
        for x in al("query($i:[Int]){Page(page:1,perPage:50){media(id_in:$i,type:MANGA){id status(version:2)}}}", i=ids[i:i + 50]).get("media") or []:
            r[x["id"]] = x.get("status")
    return r


def al_anime(ids):
    q = "query($i:[Int]){Page(page:1,perPage:50){media(idMal_in:$i,type:ANIME){idMal status(version:2) episodes nextAiringEpisode{episode airingAt}}}}"
    r = {}
    for i in range(0, len(ids), 50):
        for x in al(q, i=ids[i:i + 50]).get("media") or []:
            r[sayi(x.get("idMal"))] = x
    return r


def mal(tur, mid):
    """MAL'ın durumu ve toplamı: (bitti mi, bölüm, cilt, yarım mı kaldı). Okunamazsa None."""
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if not k or not mid:
        return None
    try:
        d = istek(f"{MAL}{tur}/{int(mid)}?fields=status," + ("num_chapters,num_volumes" if tur == "manga" else "num_episodes"), bas={"X-MAL-CLIENT-ID": k})
        time.sleep(0 if HIZLI else 0.6)
        ds = str(d.get("status") or "")
        return ds.startswith("finished") or ds == "discontinued", sayi(d.get("num_chapters") or d.get("num_episodes")), sayi(d.get("num_volumes")), ds == "discontinued"
    except Exception as e:
        print(f"  ! MyAnimeList {tur} {mid} okunamadı ({type(e).__name__})")
        return None


# ---------- MangaUpdates eşleştirme ----------
def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).lower()
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not unicodedata.combining(c)))


def adlari(r, x):
    t = (x or {}).get("title") or {}
    L = [r.get("ad"), r.get("al"), t.get("romaji"), t.get("english"), t.get("native")] + list((x or {}).get("synonyms") or [])
    return {norm(a) for a in L if len(norm(a)) >= 2}


def kisi(a):
    """Kişi adı -> karşılaştırılacak yazılışlar (ad soyad, soyad ad). "ARAKAWA Hiromu", "Hiromu Arakawa" ve uzun ünlü farkı aynı sayılır."""
    k = [norm(p) for p in re.sub(r"\([^()]*\)", " ", str(a or "")).replace("-", "").split()]
    return {re.sub(r"(?<=o)[ou]|(?<=u)u", "", "".join(z)) for z in (k, k[::-1], k[1:] + k[:1], k[-1:] + k[:-1])} - {""}


def ayni_kisi(a, b):
    return any(x == y or min(len(x), len(y)) >= 4 and SequenceMatcher(None, x, y).ratio() >= 0.8 for x in kisi(a) for y in kisi(b))


def yazar_tut(kd, d):
    """Kadro uyuyor mu? 1 evet, -1 hayır, 0 bilinmiyor. Aynı romanın iki ayrı uyarlamasında yazar ortak olduğu için önce çizere bakılır."""
    c, hep = list((kd or {}).get("c") or []), list((kd or {}).get("y") or []) + list((kd or {}).get("c") or [])
    mu_ = [(str(a.get("name") or ""), str(a.get("type") or "")) for a in d.get("authors") or [] if isinstance(a, dict)]
    mc, mh = [n for n, t in mu_ if t == "Artist"], [n for n, _ in mu_]
    if not hep or not mh:
        return 0
    var = lambda A, B: any(ayni_kisi(a, b) for a in A for b in B)
    return 1 if (var(c, mh) or var(hep, mc) if c and mc else var(hep, mh)) else -1


def dogrula(r, x, d, kd):
    """MangaUpdates kaydı gerçekten bu seri mi? (kadro: 1/0/-1, yıl farkı ya da None)"""
    yy = sayi(str(d.get("year") or "")[:4])
    Y = [y for y in (sayi(((x or {}).get("startDate") or {}).get("year")), sayi(r.get("yil"))) if y]
    return yazar_tut(kd, d), min(abs(yy - y) for y in Y) if yy and Y else None


GUVENLI = lambda e: bool(e) and e.get("yz") == 1 and e.get("yf") is not None and e["yf"] <= 1


def eslestir(r, x, kd=None, eski=None):
    """Katalogdaki seri MangaUpdates'te hangisi? {"mu": no, "yz": kadro, "yf": yıl farkı} · {"yok": 1} · None (şimdi sorulamadı).
    Ad birebir aynı ve tür uyumlu olmalı. Kadrosu ve yılı tutan kayıt seçilir; aynı adlı eski / yeni uyarlamalar "Alternate Version" bağından da aranır.
    Böyle kayıt yoksa yılı en çok 1 fark eden tek aday, o da yoksa en az 3 adı ortak olan aday alınır. eski: denetlenen eldeki eşleşme."""
    t, adlar = (x or {}).get("title") or {}, adlari(r, x)
    yil = sayi(((x or {}).get("startDate") or {}).get("year")) or sayi(r.get("yil"))
    sorulan, aday, D = set(), {}, {}

    def ayrinti(i):
        if i not in D:
            d = mu(f"series/{i}")
            if d is False:
                raise InterruptedError
            yz, yf = dogrula(r, x, d, kd) if d else (-1, None)
            D[i] = {"d": d or {}, "e": {"mu": i, "yz": yz, "yf": yf}}
        return D[i]

    def secim():
        g = [z["e"] for z in D.values() if GUVENLI(z["e"])]
        g = [e for e in g if e["yf"] == 0] or g
        return g[0] if len(g) == 1 else {"yok": 1, "n": "aynı adda birden çok seri"} if g else None

    try:
        for ad in (t.get("romaji"), r.get("ad"), t.get("native"), t.get("english")):
            if not ad or norm(ad) in sorulan or len(sorulan) >= 3:
                continue
            sorulan.add(norm(ad))
            d = mu("series/search", {"search": ad[:180], "perpage": 15})
            if d is False:
                return None
            for h in (d or {}).get("results") or []:
                k = h.get("record") or {}
                if not sayi(k.get("series_id")) or str(k.get("type") or "").lower() not in TURLER[r["fmt"]]:
                    continue
                basliklar = [str(h.get("hit_title") or ""), str(k.get("title") or "")]
                tam = {norm(b) for b in basliklar} & adlar
                # MangaUpdates aynı adlı serileri "Wind Breaker (NII Satoru)" diye ayırır: yalnızca yıl da tutarsa kabul edilir
                yy = sayi(str(k.get("year") or "")[:4])
                if not tam and not ({norm(re.sub(r"\s*\([^()]*\)\s*$", "", b)) for b in basliklar} & adlar and yy and yil and abs(yy - yil) <= 1):
                    continue
                aday[k["series_id"]] = yy
            yakin = [i for i, y in aday.items() if y and yil and abs(y - yil) <= 1]
            for i in yakin[:4]:
                ayrinti(i)
            s = secim()
            if s:
                return s
        for i in list(aday)[:4] + ([eski] if eski else []):
            ayrinti(i)
        for i in list(D):                                      # aynı eserin öbür uyarlamaları
            for b in (D[i]["d"].get("related_series") or [])[:12]:
                if isinstance(b, dict) and "alternate" in str(b.get("relation_type") or "").lower() and sayi(b.get("related_series_id")) and len(D) < 9:
                    z = ayrinti(b["related_series_id"])
                    if str(z["d"].get("type") or "").lower() not in TURLER[r["fmt"]]:
                        z["e"]["yz"] = -1
        s = secim()
        if s:
            return s
        yakin = [i for i, y in aday.items() if y and yil and abs(y - yil) <= 1]
        if len(yakin) == 1:
            return ayrinti(yakin[0])["e"]
        if yakin:
            return {"yok": 1, "n": "aynı adda birden çok seri"}
        for i in list(aday)[:3]:                               # yıl tutmuyor: ortak ad sayısına bak
            z = ayrinti(i)
            ortak = {norm(a.get("title")) for a in z["d"].get("associated") or [] if isinstance(a, dict)} | {norm(z["d"].get("title"))}
            if len(ortak & adlar) >= 3 and z["e"]["yz"] >= 0:
                return z["e"]
    except InterruptedError:
        return None
    return {"yok": 1, "n": "yılı, yazarı ya da adı tutmuyor" if aday else "bulunamadı"}


def surumler(d, r):
    """Aynı eserin MangaUpdates'teki öbür uyarlamaları (tür uyumlu olanlar)."""
    for b in (d.get("related_series") or [])[:12]:
        i = sayi(b.get("related_series_id")) if isinstance(b, dict) and "alternate" in str(b.get("relation_type") or "").lower() else None
        z = mu(f"series/{i}") if i else None
        if z and str(z.get("type") or "").lower() in TURLER[r["fmt"]]:
            yield i, z


SEZON = re.compile(r"\b(?:S\d+|Seasons?\s*\d+|Part\s*\d+|V\d+|Vol(?:ume)?\.?\s*\d+)\s*(?:\([^)]*\)\s*)?[:\-–]", re.I)
HARF = r"(?:\.\d+)?(?:[a-e]\b)?\s*c?\s*\+?\s*chapters?\b"      # "52.5 Chapters", "94b Chapters", "10+ Chapters"
BOLUM = re.compile(r"([^()\n|]*?)(\d[\d,]*)" + HARF + r"((?:(?!\d" + HARF + r")[^()\n])*)\(([^)]*)\)", re.I)
YALIN = re.compile(r"^\s*(\d[\d,]*)\s*(?:\+(?:(?!vol)[^()\n])*)?\(([^)]*)\)", re.I)              # "1224 + 1 Extra (Complete)"
DURUMSUZ = re.compile(r"([^()\n|]*?)(\d[\d,]*)" + HARF + r"([^()\n]*)(?:\(([^)]*)\))?", re.I)    # "154 Chapters + Prologue"
BASKA = re.compile(r"novel|web\s?comic|full colou?r|new version|spin", re.I)     # aynı serinin başka sürümünün sayısı
YAN = r"(?:side\s*stor|\bSS\s*\d*\b|spin-?\s?off|epilogue|extra|special|gaiden|after\s*stor)"
YAN_ONCE = re.compile(r"epilogue|prologue\s*:|extra|side stor", re.I)


def durumu(s):
    """Parantez içi -> B bitti, S sürüyor, A arada, Y yarım kaldı, "" belirsiz."""
    s = str(s or "").lower()
    yarim = re.search(r"cancel|discontinu|\baxed\b|\bdropped\b", s)
    if yarim and "?" in s:
        return ""
    return "Y" if "incomplete" in s else "S" if "ongoing" in s else "A" if "hiatus" in s else "Y" if yarim else "B" if re.match(r"\s*(?:complete|finished)", s) else ""


def mu_yazi(yazi):
    """Durum yazısı -> {bol, cilt, dur B/S/A/Y/"", sezonlu, yan: yan hikâyesi sürüyor mu, yanvar: ana hikâye dışında bölümü var mı}.
    Yalnızca sezon ayrıntılarından önceki genel satır okunur: "652 Chapters (Ongoing) 20 Volumes S1: 78 Chapters…" -> 652"""
    t = re.sub(r"<br\s*/?>", "\n", str(yazi or ""), flags=re.I)
    t = re.sub(r"[ \t]+", " ", re.sub(r"[*_\\~]+", " ", t))
    m = SEZON.search(t)
    bas, bol, dur = t[:m.start()] if m else t, None, None
    tam = lambda v: sayi(v.replace(",", ""))
    for p in BOLUM.finditer(bas):
        if not BASKA.search(p.group(1) + p.group(3) + p.group(4)) and not YAN_ONCE.search(p.group(1)) and re.search(r"ongoing|hiatus|complete|cancel|discontinu|axed|dropped", p.group(4), re.I):
            bol, dur = tam(p.group(2)), durumu(p.group(4))
            break
    if not bol:
        p = YALIN.search(bas)
        if p and durumu(p.group(2)):
            bol, dur = tam(p.group(1)), durumu(p.group(2))
    if not bol:
        for p in DURUMSUZ.finditer(bas):
            if not BASKA.search(p.group(1) + p.group(3) + (p.group(4) or "")) and not YAN_ONCE.search(p.group(1)):
                bol = tam(p.group(2))
                break
    cilt = max([int(a) for a in re.findall(r"(\d+)\s+(?:physical\s+)?(?:volumes?|vols?\.?)\b", bas, re.I)] or [0])
    if dur is None:                                            # bölümün yanında durum yok: ilk açık durum
        z = [durumu(a) for a in re.findall(r"\(([^)]*)\)", bas)]
        dur = next((a for a in z if a), None)
    if dur is None:                                            # yalnızca sezon satırları var: biten sezon, biten seri demek değildir
        z = [durumu(a) for a in re.findall(r"\(([^)]*)\)", t)]
        dur = "S" if "S" in z else "A" if "A" in z else "Y" if z and z[-1] == "Y" else ""
    if dur == "B":
        if re.search(r"cancel+ed after|\baxed\b", bas, re.I):
            dur = "Y"
        for p in re.finditer(r"([^()\n]*)\(([^)]*)\)", t):      # başka bir bölümü süren ya da yeni sezonu beklenen seri bitmiş sayılmaz
            if durumu(p.group(2)) in ("S", "A") and not re.search(YAN + r"|novel|print|physical|web\s?comic" + (r"|vol" if bol else ""), p.group(1), re.I):
                dur = ""
        if re.search(r"\b(?:S|Seasons?\s*|Part\s*)\d+\s*:\s*(?:TBA|delayed)", t, re.I):
            dur = ""
    return {"bol": bol, "cilt": cilt, "dur": dur, "sezonlu": bool(m or re.search(r"\bS\d+\b|\bseasons?\b|\bpart\s*\d", t, re.I)),
            "yan": bool(re.search(YAN + r"[^()\n]*\([^)]*ongoing", t, re.I)), "yanvar": bool(re.search(YAN, t, re.I))}


def mu_oku(d, r, yil, guv=False):
    """MangaUpdates serisi -> {yay, top: bittiyse toplam adayı, b: yazıdaki sayı, son: çevrilen son bölüm, dur: B/S/A/Y/"", guv: eşleşme doğrulanmış mı, n: sayının neden şüpheli olduğu,
    y: yaşına göre az (kısa ama bitmiş seride toplamı engellemez), ham: durum yazısı}"""
    yazi, son = str(d.get("status") or ""), sayi(d.get("latest_chapter"))
    o = mu_yazi(yazi)
    b, cilt, dur, sezonlu = o["bol"], o["cilt"], o["dur"], o["sezonlu"]
    yas = yil - (sayi(str(d.get("year") or "")[:4]) or sayi(r.get("yil")) or yil)
    webtoon, n, y = r.get("fmt") in ("manhwa", "manhua"), "", ""
    # yazı elle güncellendiği için birkaç bölüm geride kalabilir: çeviri biraz ilerideyse o alınır; çok ilerideyse numaralama farklıdır, yazı alınır
    yay = (son if son and b <= son <= b * 1.3 + 5 else b) if b else son
    if yay and b:
        if cilt and not webtoon and yay < cilt * 2:
            n = f"{cilt} cilde göre az: {yay} bölüm"
        elif dur == "B" and not guv and webtoon and yas >= 3 and yay < yas * 20:                      # bitmiş eski sürümün sayısı olabilir
            y = f"{yas} yıllık seriye göre az: {yay} bölüm"
    elif yay:
        if sezonlu:
            n = f"sezonlu numara: son bölüm {yay}"
        elif cilt and not webtoon and yay < cilt * 4:
            n = f"{cilt} cilde göre az: son bölüm {yay}"
        elif yas >= 3 and r.get("dur") != "HIATUS" and (webtoon or not cilt) and yay < yas * (20 if webtoon else 6):
            y = f"{yas} yıllık seriye göre az: son bölüm {yay}"
    return {"yay": yay, "top": b or son, "b": b, "son": son, "tam": d.get("completed") is True, "dur": dur, "yan": o["yan"], "yanvar": o["yanvar"], "guv": guv, "n": n, "y": y, "ham": re.sub(r"\s+", " ", yazi)[:200]}


# ---------- karar ----------
def tek_engel(m, cik, bugun):
    """MangaUpdates tek başına yeterli mi? Yeterliyse "", değilse nedeni. cik: serinin son 42 gündeki çıkışları {bölüm: gün}; None = çıkış listesi okunamadı."""
    b, son = m.get("b"), m.get("son") or 0
    if not m.get("guv"):
        return "eşleşme yazar ve yılla doğrulanamadı"
    if m.get("n") or m.get("y"):
        return m.get("n") or m["y"]
    if not b:
        return "toplam bölüm yazmıyor"
    if m["dur"] == "B" and son < b and not m.get("tam") and not m.get("yan"):      # yan hikâyesi çevrilen serinin ana bölümleri zaten bitmiştir
        return f"çeviri {son or '-'}. bölümde, toplam {b}"
    if son > b + 3 and not m.get("yanvar"):
        return f"son bölüm {son}, toplam {b}: numaralar tutmuyor"
    if cik is None:
        return "son çıkış tarihleri okunamadı"
    if any(g > bugun - TEK_GUN and (b - 2 <= float(c) <= b or float(c) > b and not m.get("yanvar")) for c, g in cik.items()):
        return f"son bölüm {TEK_GUN} günden yeni"
    return ""


def karar(r, x, ml, m, eski, cik=None, bugun=0):
    """r katalog, x AniList, ml MAL (bitti, bölüm, cilt, yarım), m MangaUpdates, eski önceki turun kaydı.
    Döner: {"s": bitti|suruyor|ara|bekle|elle|supheli|bilgi-yok, "bol", "cilt", "yay", "yarim", "n"}"""
    adur, eski = (x or {}).get("status"), eski or {}
    yay, n = (m or {}).get("yay"), (m or {}).get("n") or (m or {}).get("y") or ""
    onceki = None if n else eski.get("yay")
    supheli, yay = n, None if n else yay
    if yay and onceki and yay < onceki:                        # yayınlanan sayı küçülmez
        yay = onceki
    sic = None
    if yay and onceki and yay - onceki > max(30, onceki // 4):  # ani sıçrama ancak ikinci taramada da aynı çıkarsa kabul edilir
        if not eski.get("sic") or yay < eski["sic"]:
            sic, yay, n = yay, onceki, f"yayınlanan sayı birden sıçradı ({onceki} → {yay}); sonraki taramada doğrulanacak"
    yay = yay or onceki
    A, U = adur in ("FINISHED", "CANCELLED"), (m or {}).get("dur") in ("B", "Y")
    M = bool(ml and ml[0])
    engel = tek_engel(m, cik, bugun) if U else "-"
    bitti_katalog = r["dur"] == "FINISHED"
    if bitti_katalog or A or M or U:
        if not bitti_katalog and A + M + U < 2 and engel:
            kim = "AniList" if A else "MyAnimeList" if M else "MangaUpdates"
            ne = "yarım kaldı" if adur == "CANCELLED" or M and ml[3] or U and m["dur"] == "Y" else "bitti"
            return {"s": "bekle", "yay": yay, "sic": sic, "n": f"yalnızca {kim} “{ne}” diyor" + (f"; {engel}" if U else "")}
        S = [("AniList", sayi((x or {}).get("chapters")) if A else None), ("MyAnimeList", ml[1] if M else None), ("MangaUpdates", (m or {}).get("top") if U and not m.get("n") else None)]
        S = [(k, v) for k, v in S if v]
        ayni = sorted({v for _, v in S if sum(v == w for _, w in S) >= 2})
        yazi = ", ".join(f"{k} {v}" for k, v in S) or "hiçbir kaynak sayı vermiyor"
        bol = ayni[0] if len(ayni) == 1 else m["b"] if U and not engel else None
        if not bol and bitti_katalog:
            return {"s": "elle", "yay": yay, "n": "bitmiş, toplam doğrulanamadı: " + yazi}
        if (bol or 0) < (r.get("bol") or 0):
            return {"s": "elle", "yay": yay, "n": f"toplam küçülüyor: sitede {r['bol']}, kaynaklarda {bol or '-'}"}
        ac = sayi((x or {}).get("volumes")) if A else None
        cilt = ac if ac and M and ac == ml[2] and ac >= (r.get("cilt") or 0) else None
        yarim = adur == "CANCELLED" or bool(M and ml[3]) or bool(U and m["dur"] == "Y" and m.get("guv"))
        return {"s": "bitti", "bol": bol, "cilt": cilt, "yay": None if bol else yay, "sic": sic, "yarim": 1 if yarim else None, "n": yazi + ("" if bol else " (toplam doğrulanamadı)")}
    if n:
        return {"s": "supheli", "n": n} if supheli else {"s": "elle", "yay": yay, "n": n, "sic": sic}
    if yay and r.get("bol") and yay > r["bol"]:
        return {"s": "elle", "yay": yay, "n": f"sitede toplam {r['bol']} yazıyor, yayınlanan {yay}"}
    if adur == "HIATUS":
        return {"s": "ara", "yay": yay, "n": ""}
    return {"s": "suruyor" if yay else "bilgi-yok", "yay": yay, "n": ""}


def anime_karar(p, x, ml, gecmis, simdi, once):
    """p: (MAL kimliği, ad), once: siteye en son giden (sayı, an). Toplam ancak AniList ve MAL aynı sayıyı verirse; yayınlanan sayı AniList'in gerçek yayınından."""
    mid, ad = p
    nx = (x or {}).get("nextAiringEpisode") or {}
    yay = (sayi(nx.get("episode")) or 1) - 1 or gecmis.get(mid)
    a, m = sayi((x or {}).get("episodes")), ml[1] if ml else None
    o = {"ad": ad, "yay": yay or None, "dur": {"RELEASING": "S", "FINISHED": "B", "NOT_YET_RELEASED": "N", "HIATUS": "A"}.get((x or {}).get("status"), "")}
    if mid in UZUN:
        site, t = once or (UZUN[mid], UZUN_T)
        hafta = max(0, (simdi - datetime.fromisoformat(t.replace("Z", "+00:00"))).days // 7)
        if a or m:
            return {**o, "s": "elle", "n": f"kaynaklar toplam veriyor (AniList {a or '-'}, MyAnimeList {m or '-'})"}
        if yay and (yay < site or yay - site > hafta + 3):
            return {**o, "s": "elle", "n": f"sitede {site}, AniList’te {yay}: beklenmeyen fark, sitedeki sayı kaldı"}
        return {**o, "s": "suruyor" if yay else "bilgi-yok", "n": f"sitede {site}"}
    if a and m and a == m:
        return {**o, "s": "toplam", "bol": a, "n": f"AniList {a}, MyAnimeList {m}"}
    if a and m:
        return {**o, "s": "elle", "n": f"toplam tutmuyor: AniList {a}, MyAnimeList {m}"}
    if a or m:
        return {**o, "s": "bekle", "n": f"toplamı yalnızca {'AniList' if a else 'MyAnimeList'} veriyor ({a or m})"}
    return {**o, "s": "suruyor" if yay else "bilgi-yok", "n": ""}


# ---------- siteye giden dosya ----------
def ara_mi(r, x, md):
    """Arada mı, sürüyor mu? AniList, katalog (MyAnimeList) ve MangaUpdates'ten en az ikisi aynı şeyi demeli; yoksa katalogdaki durum kalır."""
    oy = [{"HIATUS": "A", "RELEASING": "S"}.get((x or {}).get("status")), "A" if r["dur"] == "HIATUS" else "S", md if md in ("A", "S") else None]
    return "A" if oy.count("A") >= 2 else "S" if oy.count("S") >= 2 else oy[1]


def elle(v):
    """DUZELT değeri -> (tür, sayı): ("sayi", 120) · ("bitti", 214 ya da None) · ("yarim", …) · ("ac", None)"""
    return ("sayi", v) if isinstance(v, int) else (v, None) if isinstance(v, str) else (v[0], v[1])


def site_dosyasi(damga, L, X, K, anime, once, tum=(), degisen=()):
    """Kararları siteye giden biçime çevirir ve önceki dosyanın üstüne ekler: sayı küçülmez, biten seri geri dönmez, okunamayan seride eski değer kalır."""
    kat, M, A = {str(r["id"]): r for r in L}, {}, {}
    T = {str(r["id"]): r for r in tum}
    for k, r in kat.items():
        o = K[k]
        if o["s"] == "bitti" and o["ust"] >= 2:
            M[k] = {"dur": "B", **{a: o[a] for a in ("bol", "cilt", "yarim", "yan") if o.get(a)}}
        elif r["dur"] != "FINISHED":
            s = ara_mi(r, X.get(r["id"]), o.get("md"))
            yay = o.get("yay") if o["s"] in ("suruyor", "ara", "bekle", "elle", "bitti") else None
            yay = None if r.get("bol") else yay                # katalogda toplam yazan seride yayınlanan sayı gösterilmez
            if yay or (s == "A") != (r["dur"] == "HIATUS"):
                M[k] = {"dur": s, **({"yay": yay} if yay else {})}
    for k, e in ((once or {}).get("manga") or {}).items():
        r, n = kat.get(k), M.get(k)
        if e.get("dur") == "B":                                # katalog da bitti deyip toplamı yazdıysa bu kayda gerek kalmaz (yarım kaldı bilgisi dışında)
            if r:
                z = {**e, **(n if n and n["dur"] == "B" else {})}
                for a in ("bol", "cilt"):
                    if e.get(a) or z.get(a):
                        z[a] = max(e.get(a) or 0, z.get(a) or 0)
                if K[k].get("md"):                             # yan hikâyesi başlayan ya da biten seri
                    z.pop("yan", None)
                    z.update({"yan": 1} if K[k].get("yan") else {})
                M[k] = z
            elif e.get("yarim") and k in T and T[k]["dur"] == "FINISHED":
                M[k] = {"dur": "B", "yarim": 1, "bol": T[k]["bol"]}
        elif k in degisen:                                     # eski sayı yanlış eşleşen başka serinindi
            continue
        elif r and r["dur"] != "FINISHED" and e.get("yay") and not r.get("bol") and (not n or n["dur"] != "B"):
            M[k] = {**e, "dur": ara_mi(r, X.get(r["id"]), K[k].get("md")), "yay": max(e["yay"], (n or {}).get("yay") or 0)}
    for k, v in DUZELT.items():
        tur, v = elle(v)
        r = T.get(k) or kat.get(k)
        if tur in ("bitti", "yarim") and r:
            v = max(v or 0, r.get("bol") or 0, (M.get(k) or {}).get("bol") or 0)
            M[k] = {"dur": "B", **({"bol": v} if v else {}), **({"yarim": 1} if tur == "yarim" else {})}
        elif tur == "ac" and r:
            e = ((once or {}).get("manga") or {}).get(k) or {}
            v = max((K.get(k) or {}).get("yay") or 0, e.get("yay") or 0, e.get("bol") or 0, r.get("bol") or 0)
            M[k] = {"dur": "S", "ac": 1, **({"yay": v} if v else {})}
        elif tur == "sayi" and k in M and M[k]["dur"] != "B":
            M[k] = {**{a: b for a, b in M[k].items() if a != "yay"}, **({"yay": v} if v else {})}
    for k, o in anime.items():
        if int(k) in UZUN:
            if o["s"] == "suruyor":
                A[k] = {"yay": o["yay"], "t": damga}
        elif o["s"] == "toplam":
            A[k] = {"bol": o["bol"]}
    for k, e in ((once or {}).get("anime") or {}).items():
        n = A.get(k)
        if e.get("yay") and (not n or n["yay"] <= e["yay"]):   # an: sayının siteye ilk gittiği tarama
            A[k] = e
        elif e.get("bol") and not n:
            A[k] = e
    return {"v": 1, "t": damga, "kaynak": "AniList, MyAnimeList, MangaUpdates (mangaupdates.com)", "manga": M, "anime": A}


def fren(d, once, katalog, degisen=()):
    """Siteye giden dosya kuralları bozuyorsa nedenini döndürür; o zaman eski dosya kalır."""
    kat, eski = {r["id"]: r for r in katalog}, (once or {}).get("manga") or {}
    if len(d["manga"]) < max(EN_AZ, int(len(eski) * 0.8)):
        return f"seri sayısı az: {len(d['manga'])} (önceki {len(eski)})"
    biten = sum(o["dur"] == "B" and (eski.get(k) or {}).get("dur") != "B" for k, o in d["manga"].items())
    if biten > EN_COK_BITEN:
        return f"bir taramada {biten} seri birden bitmiş görünüyor"
    for k, o in d["manga"].items():
        r, e = kat.get(int(k)), eski.get(k) or {}
        if not r:
            return f"katalogda olmayan kimlik: {k}"
        if o.get("ac"):
            if k not in DUZELT:
                return f"elle düzeltme olmadan yeniden açılan seri: {k}"
            continue
        if o["dur"] == "B" and ((o.get("bol") or 0) < max(r.get("bol") or 0, e.get("bol") or 0) or (o.get("cilt") or 99999) < (r.get("cilt") or 0)):
            return f"toplam kuralı bozuldu: {k}"
        if o["dur"] != "B" and (o.get("bol") or r["dur"] == "FINISHED" or e.get("dur") == "B"):
            return f"süren seriye toplam yazıldı ya da bitmiş seri sürüyor görünüyor: {k}"
        if k not in DUZELT and k not in degisen and e.get("yay") and o["dur"] != "B" and (o.get("yay") or 0) < e["yay"]:
            return f"yayınlanan sayı küçüldü: {k}"
    for k, o in d["anime"].items():
        if (int(k) in UZUN) != bool(o.get("yay")) or int(k) in UZUN and (o.get("bol") or o["yay"] < UZUN[int(k)]):
            return f"anime kuralı bozuldu: {k}"
    return ""


# ---------- rapor ----------
SAY = lambda v: f"{v:,}".replace(",", ".") if v else "-"
KIS = lambda s, n=60: (s if len(s) <= n else s[:n - 1] + "…").replace("|", "/")
SITEDE = lambda r: {"FINISHED": "Bitti", "HIATUS": "Ara verdi"}.get(r["dur"], "Sürüyor") + (f", {SAY(r['bol'])} bölüm" if r.get("bol") else "")


def rapor(simdi, tur, L, K, anime, st, eksik, hatalar, giden, duzelen=(), acik=(), geri=()):
    g = lambda s: [r for r in L if (K.get(str(r["id"])) or {}).get("s") == s]
    z = simdi.astimezone(TR)
    hazir = [r for r in g("bitti") if K[str(r["id"])]["ust"] >= 2]
    ilk = [r for r in g("bitti") if K[str(r["id"])]["ust"] < 2]
    yayli = [r for r in L if (K.get(str(r["id"])) or {}).get("yay") and K[str(r["id"])]["s"] in ("suruyor", "ara", "bekle")]
    art = [r for r in yayli if K[str(r["id"])].get("onc") and K[str(r["id"])]["yay"] > K[str(r["id"])]["onc"]]
    es = st["esl"]
    yok = [r for r in L if "yok" in (es.get(str(r["id"])) or {})]
    m = ["# Bölüm sayıları raporu", "",
         f"**{z.day} {AY[z.month - 1]} {z.year} {z:%H:%M}** · {tur}. tarama · " + (f"**Siteye giden: {SAY(sum('yay' in o for o in giden['manga'].values()))} mangada yayınlanan bölüm, {SAY(sum(o['dur'] == 'B' for o in giden['manga'].values()))} mangada kesin toplam.**" if giden else "**Siteye yeni sayı gitmedi; sitede eldeki son sayılar duruyor.**"), ""]
    if hatalar:
        m += ["> ⚠️ " + " ".join(hatalar), ""]
    m += ["## Özet", "", "| | Seri |", "|---|---|",
          f"| Takip edilen manga | {SAY(len(L))} |", f"| MangaUpdates’te kesin eşleşen | {SAY(sum('mu' in (es.get(str(r['id'])) or {}) for r in L))} |",
          f"| Bunlardan yazarı ve yılı da tutan | {SAY(sum(GUVENLI(es.get(str(r['id']))) for r in L))} |",
          f"| Bu taramada düzeltilen yanlış eşleşme | {SAY(len(duzelen))} |", f"| Eşleşmeyen | {SAY(len(yok))} |", f"| Sırası gelmeyen (sonraki tarama) | {SAY(eksik)} |",
          f"| **Yayınlanan son bölümü bulunan** | **{SAY(len(yayli))}** |", f"| Önceki taramadan beri yeni bölümü çıkan | {SAY(len(art))} |",
          f"| Bittiği iki taramada doğrulanan | {SAY(len(hazir))} |", f"| Bitmiş görünen, ikinci taramayı bekleyen | {SAY(len(ilk))} |",
          f"| Tek kaynağın “bitti” dediği, şartı henüz tutmayan | {SAY(len(g('bekle')))} |", f"| Sayısı şüpheli (gösterilmeyecek) | {SAY(len(g('supheli')))} |", f"| Elle bakılacak | {SAY(len(g('elle')) + sum(a['s'] == 'elle' for a in anime.values()))} |", ""]

    def tablo(bas, R, bos, aciklama="", n=60):
        s = [f"## {bas}", ""] + ([aciklama, ""] if aciklama else [])
        if not R:
            return s + [bos, ""]
        s += ["| Seri | Katalogda | Robotun bulduğu | Dayanak |", "|---|---|---|---|"]
        for r in R[:n]:
            o = K[str(r["id"])]
            bul = ("Yarım kaldı" if o.get("yarim") else "Bitti") + (f", {SAY(o['bol'])} bölüm" if o.get("bol") else ", toplam belli değil") + (f", {o['cilt']} cilt" if o.get("cilt") else "") if o["s"] == "bitti" else \
                ("Sürüyor, sayı gösterilmeyecek" if o["s"] == "supheli" else "Karar verilmedi" if o["s"] == "elle" else "Ara verdi" if o["s"] == "ara" else "Sürüyor") + (f" · {SAY(o['yay'])}+ bölüm" if o.get("yay") and o["s"] != "bitti" else "")
            s.append(f"| {KIS(r['ad'])} | {SITEDE(r)} | {bul} | {KIS(o.get('n') or 'MangaUpdates', 110)} |")
        return s + ([f"\n…ve {SAY(len(R) - n)} seri daha."] if len(R) > n else []) + [""]
    m += tablo("Bitti: yazılmaya hazır", hazir, "Henüz yok. Bir serinin bitti sayılması için iki tarama gerekiyor.")
    m += tablo("Bitmiş görünüyor, ikinci taramayı bekliyor", ilk, "Yok.")
    m += tablo("Elle bakılacak", g("elle"), "Yok.", "Kaynaklar çelişiyor ya da sayı güvenilir değil. Sitedeki değer olduğu gibi kalır.", 80)
    m += tablo("Sayısı şüpheli (en popüler 60)", g("supheli"), "Yok.",
               "MangaUpdates bu serilerde genel bölüm sayısını yazmıyor, elindeki son çeviri numarası da cilde ya da yaşa göre çok küçük kalıyor. Bunlarda sitede yalnızca “Sürüyor” yazar.")
    m += tablo("Tek kaynak “bitti” diyor", g("bekle"), "Yok.", "MangaUpdates tek başına ancak şu şartlarla yeter: yazar ve yıl tutmalı, son bölüm toplama ulaşmış ve 30 günden eski olmalı. Tutmayan şart yanında yazar.", 60)
    m += tablo("Yanlış eşleşmesi düzeltilen seriler", list(duzelen), "Yok.")
    m += tablo("Yeniden başlamış olabilir", list(geri), "Yok.", "Sitede bitti görünüyor ama kaynaklar artık sürüyor diyor. Kendiliğinden değişmez; doğruysa DUZELT’e \"ac\" yazılır.")
    m += ["## Katalogda bitmiş, AniList’te sürüyor", "", "Yalnızca bilgi içindir; sitede hiçbir şey değişmez.", ""] + ([f"- {KIS(r['ad'])} ({SAY(r.get('bol'))} bölüm, AniList: {'arada' if s == 'HIATUS' else 'sürüyor'})" for r, s in acik[:60]] + ([f"- …ve {SAY(len(acik) - 60)} seri daha"] if len(acik) > 60 else []) or ["Yok."]) + [""]
    m += tablo("Yayınlanan son bölüm (en popüler 60)", yayli, "Henüz bulunmadı.",
               "Sayı, MangaUpdates’teki bölüm sayısıdır; en yeni bölüm birkaç sayı ileride olabilir. Bu yüzden sitede “1.202+” gibi artı işaretiyle yazılır ve toplam sayılmaz.")
    m += ["## Anime", "", "| Seri | Durum | Yayınlanan | Toplam | Not |", "|---|---|---|---|---|"]
    ad = {"suruyor": "Sürüyor", "toplam": "Toplam belli", "bekle": "Bekliyor", "elle": "**Elle bakılacak**", "bilgi-yok": "Bilgi yok"}
    for a in sorted(anime.values(), key=lambda a: ("elle", "toplam", "suruyor", "bekle", "bilgi-yok").index(a["s"])):
        m.append(f"| {KIS(a['ad'])} | {'Başlamadı' if a['dur'] == 'N' and a['s'] == 'bilgi-yok' else ad[a['s']]} | {SAY(a.get('yay'))} | {SAY(a.get('bol'))} | {KIS(a.get('n') or '', 110)} |")
    m += ["", "## Eşleşmeyen en popüler 40 manga", "", "Bunlarda sitede yalnızca “Sürüyor” yazar; sayı uydurulmaz.", ""]
    m += [f"- {KIS(r['ad'])} ({es[str(r['id'])].get('n', '')})" for r in yok[:40]] or ["Yok."]
    m += ["", "Kaynaklar: AniList, MyAnimeList, MangaUpdates (mangaupdates.com).", ""]
    return "\n".join(m)


def tara():
    basla = time.time()
    simdi = datetime.fromisoformat(os.environ["ANIMELOG_SIMDI"]) if os.environ.get("ANIMELOG_SIMDI") else datetime.now(timezone.utc)
    damga = simdi.strftime("%Y-%m-%dT%H:%M:%SZ")
    st = oku(DURUM) or {}
    if st.get("v") != 1:
        st = {"v": 1, "tur": 0, "esl": {}, "seri": {}}
    kat = siteden("manga-v1.json", list, 3000)
    ani, gun = siteden("anime-db-v3.json", list, 2000), siteden("guncel-v1.json", dict, 2) or {}
    if not kat or not ani:
        print("DUR: sitedeki katalog okunamadı; rapor değişmedi.")
        return 1
    L = sorted((r for r in kat if r.get("fmt") in TURLER and (r.get("dur") != "FINISHED" or not r.get("bol"))), key=lambda r: -(r.get("pop") or 0))
    hatalar = []
    try:
        X = al_manga([r["id"] for r in L])
    except RuntimeError as e:
        print(f"DUR: {e}; rapor değişmedi.")
        return 1
    if len(X) < len(L) * 0.8:
        print(f"DUR: AniList {len(L)} serinin yalnızca {len(X)} tanesini döndürdü; rapor değişmedi.")
        return 1
    kadro = (siteden("manga-detay-v1.json", dict, 2) or {}).get("d")          # yazar ve çizerler (AniList'ten, sitenin kendi dosyası)
    kadro = kadro if isinstance(kadro, dict) and len(kadro) > 1000 else None
    if not kadro:
        hatalar.append("Yazar listesi (manga-detay-v1.json) okunamadı: bu turda yeni eşleşme doğrulanmadı.")
    c = oku(os.path.join(RAPOR, "manga-cikis.json")) or {}     # manga takvimi robotunun topladığı son 42 günün çıkışları
    try:
        taze = simdi - datetime.fromisoformat(c["kaynak"]["MangaUpdates"]["son"].replace("Z", "+00:00")) < timedelta(days=6)
    except (KeyError, TypeError, ValueError, AttributeError):
        taze = False
    cikis, bugun = c.get("cikis") if taze and isinstance(c.get("cikis"), dict) else None, (simdi.astimezone(TR).date() - datetime(1970, 1, 1).date()).days
    # önceki turda sırası gelmeyenler ve bitmiş olabilecekler önce, sonra popülerlik sırası
    E, esk = st["esl"], st["seri"]
    if st.get("oku") != OKU:                                   # sayı artık başka yerden okunuyor: eski turun sayısı temel alınmaz (siteye gidenler korunur)
        esk = {k: {a: b for a, b in e.items() if a not in ("yay", "onc", "sic")} for k, e in esk.items()}
    sira = sorted(L, key=lambda r: (str(r["id"]) in E, (esk.get(str(r["id"])) or {}).get("s") not in ("bekle", "bitti")))
    mm, eksik, kes = {}, 0, False
    for i, r in enumerate(sira):
        k = str(r["id"])
        if kes or time.time() - basla > SURE:
            eksik += 1
            continue
        try:
            e = E.get(k)
            if not e or ("yok" in e and (e.get("k") != KURAL or (simdi - datetime.fromisoformat(e["t"].replace("Z", "+00:00"))).days >= 30)):
                e = eslestir(r, X.get(r["id"]), (kadro or {}).get(k))
                if e:
                    E[k] = e = {**e, "t": damga, **({"k": KURAL} if "yok" in e or kadro else {})}
            if e and "mu" in e:
                d = mu(f"series/{e['mu']}")
                if d and e.get("k") != KURAL and kadro:        # eski eşleşme bir kez yazar ve yılla denetlenir
                    yz, yf = dogrula(r, X.get(r["id"]), d, kadro.get(k))
                    y = {"mu": e["mu"], "yz": yz, "yf": yf}
                    if not GUVENLI(y):
                        z = eslestir(r, X.get(r["id"]), kadro.get(k), e["mu"])
                        if z is None:
                            y = None
                        elif GUVENLI(z) and z["mu"] != e["mu"]:
                            y, d = {**z, "deg": 1}, mu(f"series/{z['mu']}")
                    if y and d:
                        E[k] = e = {**y, "t": damga, "k": KURAL}
                if d:
                    mm[k] = mu_oku(d, r, simdi.year, GUVENLI(e))
                    if GUVENLI(e) and kadro and mm[k]["dur"] in ("B", "Y"):    # çizeri de aynı olan yeni bir sürüm başlamış olabilir
                        for i, z in surumler(d, r):
                            yz, yf = dogrula(r, X.get(r["id"]), z, kadro.get(k))
                            y, mz = {"mu": i, "yz": yz, "yf": yf}, mu_oku(z, r, simdi.year, True)
                            if GUVENLI(y) and mz["dur"] in ("S", "A"):
                                E[k], mm[k] = {**y, "t": damga, "k": KURAL, "deg": 1}, mz
                                break
                            if yz == 1:                        # hangisi olduğu belli değil: tek başına yeterli sayılmaz
                                mm[k]["guv"] = False
                elif d is None:                                # MangaUpdates'te birleştirilmiş ya da silinmiş
                    E.pop(k, None)
        except KaynakHatasi as h:
            hatalar.append(f"{h}. Eldeki son sayılar korundu, tarama yarım kaldı.")
            kes, eksik = True, eksik + 1
        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{len(sira)} manga ({int(time.time() - basla)} sn)")
    degisen = {k for k, e in E.items() if e.get("deg")}         # sayısı yanlış seriden gelmiş olanlar: önceki sayı temel alınmaz
    yeni = {}
    for r in L:
        k, x, e = str(r["id"]), X.get(r["id"]), esk.get(str(r["id"])) or {}
        if k in degisen and k in mm:
            e = {a: b for a, b in e.items() if a not in ("yay", "onc", "sic")}
        m = mm.get(k)
        sor = r["dur"] == "FINISHED" or (x or {}).get("status") == "FINISHED" or (x or {}).get("status") == "CANCELLED" or (m or {}).get("dur") in ("B", "Y")
        ml = mal("manga", r.get("mal") or (x or {}).get("idMal")) if sor else None
        o = {a: b for a, b in karar(r, x, ml, m, e, None if cikis is None else cikis.get(k) or {}, bugun).items() if b not in (None, "")}
        ayni = o["s"] == "bitti" and e.get("s") == "bitti" and (e.get("bol"), e.get("yarim")) == (o.get("bol"), o.get("yarim"))
        ara = simdi - datetime.fromisoformat(e["t"].replace("Z", "+00:00")) >= timedelta(hours=20) if ayni else False
        if m and m.get("ham"):
            o["mu"] = m["ham"]
        md = m.get("dur") if m else e.get("md")                # MangaUpdates'in durumu: arada mı sorusunda üçüncü oy
        if md:
            o["md"] = md
        if (m or {}).get("yan") and m["dur"] == "B" or not m and e.get("yan"):
            o["yan"] = 1
        o["ust"] = e.get("ust", 1) + (1 if ara else 0) if ayni else 1
        o["t"] = e["t"] if ayni and not ara else damga         # aynı gün iki kez çalıştırmak ikinci tarama sayılmaz
        if e.get("yay"):
            o["onc"] = e["yay"]
        yeni[k] = o
    # anime: toplamı bilinmeyen sezonlar ve One Piece / Detective Conan
    p = ((gun.get("bolumler") or {}).get("p")) or {}
    iz = {}
    for s in ani:
        for q in s[9] if len(s) > 9 and isinstance(s[9], list) else []:
            if q[2] in ("TV", "ONA") and (int(q[0]) in UZUN or not sayi(p.get(str(q[0]), q[3]))):
                iz[int(q[0])] = q[1]
    gecmis = {}
    for i, b, a in (oku(os.path.join(VERI, "takvim-v2.json")) or {}).get("y") or []:
        if a <= simdi.timestamp():
            gecmis[i] = max(b, gecmis.get(i, 0))
    once = oku(SITEYE)
    once = once if (once or {}).get("v") == 1 and isinstance(once.get("manga"), dict) and isinstance(once.get("anime"), dict) else None
    anime, og = {}, (once or {}).get("anime") or {}
    try:
        ax = al_anime(sorted(iz))
        for i, ad in iz.items():
            anime[str(i)] = anime_karar((i, ad), ax.get(i), mal("anime", i), gecmis, simdi, (og[str(i)]["yay"], og[str(i)]["t"]) if (og.get(str(i)) or {}).get("yay") else None)
    except RuntimeError as e:
        hatalar.append(f"Anime bölümü alınamadı ({e}).")
    acik, bitmis = [], {r["id"]: r for r in kat if r.get("dur") == "FINISHED" and r.get("bol") and r.get("fmt") in TURLER}
    try:                                                       # biten seriler de her tur AniList'le karşılaştırılır; yalnızca rapora yazılır
        ds = al_durum(sorted(bitmis))
        acik = sorted(((bitmis[i], s) for i, s in ds.items() if s in ("RELEASING", "HIATUS") and i in bitmis), key=lambda p: -(p[0].get("pop") or 0))
    except RuntimeError as e:
        print(f"  ! Biten seriler denetlenemedi ({e})")
    eb = {k for k, e in ((once or {}).get("manga") or {}).items() if e.get("dur") == "B"}
    geri = [r for r in L if str(r["id"]) in eb and yeni[str(r["id"])]["s"] in ("suruyor", "ara")]
    giden = site_dosyasi(damga, L, X, yeni, anime, once, kat, degisen)
    neden = fren(giden, once, kat, degisen)
    if neden:
        print(f"*** GÜVENLİK FRENİ: siteye giden dosya değişmedi ({neden}). ***")
        hatalar.append(f"Güvenlik freni: siteye yeni sayı gitmedi ({neden}).")
        giden = None
    duzelen = [r for r in L if str(r["id"]) in degisen]
    if giden:
        for k in degisen:
            E[k].pop("deg", None)
    st.update(oku=OKU, tur=st["tur"] + 1, t=damga, seri=yeni, esl={k: v for k, v in E.items() if k in yeni})
    metin = rapor(simdi, st["tur"], L, yeni, anime, st, eksik, hatalar, giden, duzelen, acik, geri)
    yaz(DURUM, st)
    if giden:
        yaz(SITEYE, giden)
    if os.path.exists(ESKI_ONIZLE):                            # rapor aşamasının önizlemesi artık veri/bolum-v1.json
        os.remove(ESKI_ONIZLE)
    with open(METIN + ".tmp", "w", encoding="utf-8") as f:
        f.write(metin)
    os.replace(METIN + ".tmp", METIN)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(metin)
    print(metin[:1800])
    print(f"\nSüre: {int(time.time() - basla)} sn")
    return 1 if hatalar else 0


if __name__ == "__main__":
    sys.exit(tara())
