# -*- coding: utf-8 -*-
"""Animelog bölüm robotu (yalnızca GitHub'da çalışır; .github/workflows/bolumler.yml çağırır).

  python3 araclar/bolum_robot.py     veri/bolum-v1.json (siteye giden), rapor/bolum-rapor.md ve rapor/bolum-durum.json yazar

Süren, ara veren ya da bölümü boş mangalar ile toplamı bilinmeyen anime sezonları izlenir. Katalog dosyalarına (manga-v1.json,
anime-db-v3.json) hiç yazılmaz; site bu küçük dosyayı kataloğun üstüne uygular, dosya gelmezse eskisi gibi çalışır.

Kurallar
- Yayınlanan son bölüm (yay) ile toplam bölüm (bol) ayrı alandır; yayınlanan sayı hiçbir zaman toplam yazılmaz.
- "Bitti" için iki kaynak, toplam için iki kaynağın aynı sayısı ve art arda iki tarama gerekir. Çelişki "elle bakılacak" olur, eski değer kalır.
- bol küçülmez, yay küçülmez, bitmiş seri yeniden "sürüyor" olmaz, katalogda olmayan kimlik girmez.
- MangaUpdates'in "completed" alanı çevirinin bittiğini anlatır, kullanılmaz; "status" yazısı kullanılır. Sayı önce bu yazıdaki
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
DUZELT = {"109728": 0}                             # elle düzeltme: {"AniList kimliği": doğru sayı}; 0 yazılırsa o seride sayı gösterilmez
#   109728 The Ice Guy and the Cool Girl: kaynaktaki 81, serinin internet sürümünün sayısı
OKU = 2                                 # sayı okuma kuralının sürümü: değişince önceki turun yayınlanan sayısı temel alınmaz
EN_AZ = int(os.environ.get("ANIMELOG_ENAZ") or 400)     # siteye giden dosyada bundan az manga varsa dosya yazılmaz
KURAL = 2                               # eşleştirme kuralının sürümü: değişince eşleşmeyenler yeniden aranır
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


def al_anime(ids):
    q = "query($i:[Int]){Page(page:1,perPage:50){media(idMal_in:$i,type:ANIME){idMal status(version:2) episodes nextAiringEpisode{episode airingAt}}}}"
    r = {}
    for i in range(0, len(ids), 50):
        for x in al(q, i=ids[i:i + 50]).get("media") or []:
            r[sayi(x.get("idMal"))] = x
    return r


def mal(tur, mid):
    """MAL'ın durumu ve toplamı: (bitti mi, bölüm, cilt). Okunamazsa None."""
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if not k or not mid:
        return None
    try:
        d = istek(f"{MAL}{tur}/{int(mid)}?fields=status," + ("num_chapters,num_volumes" if tur == "manga" else "num_episodes"), bas={"X-MAL-CLIENT-ID": k})
        time.sleep(0 if HIZLI else 0.6)
        return str(d.get("status") or "").startswith("finished"), sayi(d.get("num_chapters") or d.get("num_episodes")), sayi(d.get("num_volumes"))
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


def eslestir(r, x):
    """Katalogdaki seri MangaUpdates'te hangisi? {"mu": no} · {"yok": 1} · None (şimdi sorulamadı).
    Ad birebir aynı ve tür uyumlu olmalı; ayrıca yıl en çok 1 fark etmeli ya da en az 3 ad ortak olmalı. Birden çok aday kalırsa eşleşme yok sayılır."""
    t, adlar = (x or {}).get("title") or {}, adlari(r, x)
    yil = sayi(((x or {}).get("startDate") or {}).get("year")) or sayi(r.get("yil"))
    sorulan, aday = set(), {}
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
        if len(yakin) == 1:
            return {"mu": yakin[0]}
        if yakin:
            return {"yok": 1, "n": "aynı adda birden çok seri"}
    for i in list(aday)[:3]:                                   # yıl tutmuyor: ortak ad sayısına bak
        d = mu(f"series/{i}")
        if d is False:
            return None
        ortak = {norm(a.get("title")) for a in (d or {}).get("associated") or [] if isinstance(a, dict)} | {norm((d or {}).get("title"))}
        if len(ortak & adlar) >= 3:
            return {"mu": i}
    return {"yok": 1, "n": "yılı ya da adı tutmuyor" if aday else "bulunamadı"}


SEZON = re.compile(r"\b(?:S\d+|Seasons?\s*\d+|Part\s*\d+|V\d+|Vol(?:ume)?\.?\s*\d+)\s*(?:\([^)]*\)\s*)?[:\-–]", re.I)
BOLUM = re.compile(r"([^()\n|]*?)(\d[\d,]*)(?:\.\d+)?\s*c?\s*\+?\s*chapters?\b([^()\n]*)\(([^)]*)\)", re.I)
BASKA = re.compile(r"novel|web\s?comic|full colou?r|new version|spin", re.I)     # aynı serinin başka sürümünün sayısı


def mu_yazi(yazi):
    """Durum yazısı -> (bölüm ya da None, cilt, durum B/S/A/"", sezonlu mu). Yalnızca sezon ayrıntılarından önceki genel satır okunur:
    "652 Chapters (Ongoing) 20 Volumes S1: 78 Chapters…" -> 652"""
    t = re.sub(r"<br\s*/?>", "\n", str(yazi or ""), flags=re.I)
    t = re.sub(r"[ \t]+", " ", re.sub(r"[*_\\~]+", " ", t))
    m = SEZON.search(t)
    bas, bol = t[:m.start()] if m else t, None
    for p in BOLUM.finditer(bas):
        if not BASKA.search(p.group(1) + p.group(3)) and not re.search(r"epilogue|prologue\s*:|extra|side stor", p.group(1), re.I) and re.search(r"ongoing|hiatus|complete", p.group(4), re.I):
            bol = sayi(p.group(2).replace(",", ""))
            break
    cilt = max([int(a) for a in re.findall(r"(\d+)\s+(?:physical\s+)?(?:volumes?|vols?\.?)\b", bas, re.I)] or [0])
    z = [a.lower() for a in re.findall(r"\(([^)]*)\)", bas if re.search(r"\([^)]*(ongoing|hiatus|complete|discontinued)", bas, re.I) else t)]
    dur = "S" if any("ongoing" in a for a in z) else "A" if any("hiatus" in a for a in z) else \
        "" if any(re.search(r"dropped|discontinued|axed|cancel", a) for a in z) else "B" if any(a.strip().startswith("complete") for a in z) else ""
    return bol, cilt, dur, bool(m or re.search(r"\bS\d+\b|\bseasons?\b|\bpart\s*\d", t, re.I))


def mu_oku(d, r, yil):
    """MangaUpdates serisi -> {yay, top: bittiyse toplam adayı, dur: B/S/A/"", n: sayının neden şüpheli olduğu,
    y: yaşına göre az (kısa ama bitmiş seride toplamı engellemez), ham: durum yazısı}"""
    yazi, son = str(d.get("status") or ""), sayi(d.get("latest_chapter"))
    b, cilt, dur, sezonlu = mu_yazi(yazi)
    yas = yil - (sayi(str(d.get("year") or "")[:4]) or sayi(r.get("yil")) or yil)
    webtoon, n, y = r.get("fmt") in ("manhwa", "manhua"), "", ""
    # yazı elle güncellendiği için birkaç bölüm geride kalabilir: çeviri biraz ilerideyse o alınır; çok ilerideyse numaralama farklıdır, yazı alınır
    yay = (son if son and b <= son <= b * 1.3 + 5 else b) if b else son
    if yay and b:
        if cilt and not webtoon and yay < cilt * 2:
            n = f"{cilt} cilde göre az: {yay} bölüm"
        elif dur == "B" and webtoon and yas >= 3 and yay < yas * 20:                      # bitmiş eski sürümün sayısı olabilir
            y = f"{yas} yıllık seriye göre az: {yay} bölüm"
    elif yay:
        if sezonlu:
            n = f"sezonlu numara: son bölüm {yay}"
        elif cilt and not webtoon and yay < cilt * 4:
            n = f"{cilt} cilde göre az: son bölüm {yay}"
        elif yas >= 3 and r.get("dur") != "HIATUS" and (webtoon or not cilt) and yay < yas * (20 if webtoon else 6):
            y = f"{yas} yıllık seriye göre az: son bölüm {yay}"
    return {"yay": yay, "top": b or son, "dur": dur, "n": n, "y": y, "ham": re.sub(r"\s+", " ", yazi)[:200]}


# ---------- karar ----------
def karar(r, x, ml, m, eski):
    """r katalog, x AniList, ml MAL (bitti, bölüm, cilt), m MangaUpdates, eski önceki turun kaydı.
    Döner: {"s": bitti|suruyor|ara|bekle|elle|supheli|bilgi-yok, "bol", "cilt", "yay", "n"}"""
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
    A, U = adur == "FINISHED", (m or {}).get("dur") == "B"
    M = bool(ml and ml[0])
    bitti_katalog = r["dur"] == "FINISHED"
    if bitti_katalog or A or M or U:
        if not bitti_katalog and A + M + U < 2:
            kim = "AniList" if A else "MyAnimeList" if M else "MangaUpdates"
            return {"s": "bekle", "yay": yay, "n": f"yalnızca {kim} “bitti” diyor" + (f"; {supheli}" if supheli else "")}
        S = [("AniList", sayi((x or {}).get("chapters")) if A else None), ("MyAnimeList", ml[1] if M else None), ("MangaUpdates", (m or {}).get("top") if U and not m.get("n") else None)]
        S = [(k, v) for k, v in S if v]
        ayni = sorted({v for _, v in S if sum(v == w for _, w in S) >= 2})
        yazi = ", ".join(f"{k} {v}" for k, v in S) or "hiçbir kaynak sayı vermiyor"
        if len(ayni) != 1:
            return {"s": "elle", "yay": yay, "n": "bitmiş, toplam doğrulanamadı: " + yazi}
        if ayni[0] < (r.get("bol") or 0):
            return {"s": "elle", "yay": yay, "n": f"toplam küçülüyor: sitede {r['bol']}, kaynaklarda {ayni[0]}"}
        ac = sayi((x or {}).get("volumes")) if A else None
        cilt = ac if ac and M and ac == ml[2] and ac >= (r.get("cilt") or 0) else None
        return {"s": "bitti", "bol": ayni[0], "cilt": cilt, "yay": None, "n": yazi}
    if adur == "CANCELLED":
        return {"s": "elle", "yay": yay, "n": "AniList “iptal edildi” diyor"}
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


def site_dosyasi(damga, L, X, K, anime, once):
    """Kararları siteye giden biçime çevirir ve önceki dosyanın üstüne ekler: sayı küçülmez, biten seri geri dönmez, okunamayan seride eski değer kalır."""
    kat, M, A = {str(r["id"]): r for r in L}, {}, {}
    for k, r in kat.items():
        o = K[k]
        if o["s"] == "bitti" and o["ust"] >= 2:
            M[k] = {"dur": "B", "bol": o["bol"], **({"cilt": o["cilt"]} if o.get("cilt") else {})}
        elif r["dur"] != "FINISHED":
            s = ara_mi(r, X.get(r["id"]), o.get("md"))
            yay = o.get("yay") if o["s"] in ("suruyor", "ara", "bekle", "elle") else None
            yay = None if r.get("bol") else yay                # katalogda toplam yazan seride yayınlanan sayı gösterilmez
            if yay or (s == "A") != (r["dur"] == "HIATUS"):
                M[k] = {"dur": s, **({"yay": yay} if yay else {})}
    for k, e in ((once or {}).get("manga") or {}).items():
        r, n = kat.get(k), M.get(k)
        if e.get("dur") == "B":                                # katalog da bitti deyip toplamı yazdıysa bu kayda gerek kalmaz
            if r and not (n and n["dur"] == "B" and n["bol"] >= e["bol"]):
                M[k] = e
        elif r and r["dur"] != "FINISHED" and e.get("yay") and not r.get("bol") and (not n or n["dur"] != "B"):
            M[k] = {**e, "dur": ara_mi(r, X.get(r["id"]), K[k].get("md")), "yay": max(e["yay"], (n or {}).get("yay") or 0)}
    for k, v in DUZELT.items():
        if k in M and M[k]["dur"] != "B":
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


def fren(d, once, katalog):
    """Siteye giden dosya kuralları bozuyorsa nedenini döndürür; o zaman eski dosya kalır."""
    kat, eski = {r["id"]: r for r in katalog}, (once or {}).get("manga") or {}
    if len(d["manga"]) < max(EN_AZ, int(len(eski) * 0.8)):
        return f"seri sayısı az: {len(d['manga'])} (önceki {len(eski)})"
    for k, o in d["manga"].items():
        r, e = kat.get(int(k)), eski.get(k) or {}
        if not r:
            return f"katalogda olmayan kimlik: {k}"
        if o["dur"] == "B" and (not o.get("bol") or o["bol"] < max(r.get("bol") or 0, e.get("bol") or 0) or (o.get("cilt") or 99999) < (r.get("cilt") or 0)):
            return f"toplam kuralı bozuldu: {k}"
        if o["dur"] != "B" and (o.get("bol") or r["dur"] == "FINISHED" or e.get("dur") == "B"):
            return f"süren seriye toplam yazıldı ya da bitmiş seri sürüyor görünüyor: {k}"
        if k not in DUZELT and e.get("yay") and o["dur"] != "B" and (o.get("yay") or 0) < e["yay"]:
            return f"yayınlanan sayı küçüldü: {k}"
    for k, o in d["anime"].items():
        if (int(k) in UZUN) != bool(o.get("yay")) or int(k) in UZUN and (o.get("bol") or o["yay"] < UZUN[int(k)]):
            return f"anime kuralı bozuldu: {k}"
    return ""


# ---------- rapor ----------
SAY = lambda v: f"{v:,}".replace(",", ".") if v else "-"
KIS = lambda s, n=60: (s if len(s) <= n else s[:n - 1] + "…").replace("|", "/")
SITEDE = lambda r: {"FINISHED": "Bitti", "HIATUS": "Ara verdi"}.get(r["dur"], "Sürüyor") + (f", {SAY(r['bol'])} bölüm" if r.get("bol") else "")


def rapor(simdi, tur, L, K, anime, st, eksik, hatalar, giden):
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
          f"| Eşleşmeyen | {SAY(len(yok))} |", f"| Sırası gelmeyen (sonraki tarama) | {SAY(eksik)} |",
          f"| **Yayınlanan son bölümü bulunan** | **{SAY(len(yayli))}** |", f"| Önceki taramadan beri yeni bölümü çıkan | {SAY(len(art))} |",
          f"| Bittiği iki taramada doğrulanan | {SAY(len(hazir))} |", f"| Bitmiş görünen, ikinci taramayı bekleyen | {SAY(len(ilk))} |",
          f"| Tek kaynağın “bitti” dediği | {SAY(len(g('bekle')))} |", f"| Sayısı şüpheli (gösterilmeyecek) | {SAY(len(g('supheli')))} |", f"| Elle bakılacak | {SAY(len(g('elle')) + sum(a['s'] == 'elle' for a in anime.values()))} |", ""]

    def tablo(bas, R, bos, aciklama="", n=60):
        s = [f"## {bas}", ""] + ([aciklama, ""] if aciklama else [])
        if not R:
            return s + [bos, ""]
        s += ["| Seri | Katalogda | Robotun bulduğu | Dayanak |", "|---|---|---|---|"]
        for r in R[:n]:
            o = K[str(r["id"])]
            bul = f"Bitti, {SAY(o['bol'])} bölüm" + (f", {o['cilt']} cilt" if o.get("cilt") else "") if o["s"] == "bitti" else \
                ("Sürüyor, sayı gösterilmeyecek" if o["s"] == "supheli" else "Karar verilmedi" if o["s"] == "elle" else "Ara verdi" if o["s"] == "ara" else "Sürüyor") + (f" · {SAY(o['yay'])}+ bölüm" if o.get("yay") else "")
            s.append(f"| {KIS(r['ad'])} | {SITEDE(r)} | {bul} | {KIS(o.get('n') or 'MangaUpdates', 110)} |")
        return s + ([f"\n…ve {SAY(len(R) - n)} seri daha."] if len(R) > n else []) + [""]
    m += tablo("Bitti: yazılmaya hazır", hazir, "Henüz yok. Bir serinin bitti sayılması için iki tarama gerekiyor.")
    m += tablo("Bitmiş görünüyor, ikinci taramayı bekliyor", ilk, "Yok.")
    m += tablo("Elle bakılacak", g("elle"), "Yok.", "Kaynaklar çelişiyor ya da sayı güvenilir değil. Sitedeki değer olduğu gibi kalır.", 80)
    m += tablo("Sayısı şüpheli (en popüler 60)", g("supheli"), "Yok.",
               "MangaUpdates bu serilerde genel bölüm sayısını yazmıyor, elindeki son çeviri numarası da cilde ya da yaşa göre çok küçük kalıyor. Bunlarda sitede yalnızca “Sürüyor” yazar.")
    m += tablo("Tek kaynak “bitti” diyor", g("bekle"), "Yok.", "İkinci kaynak doğrulayana kadar hiçbir şey değişmez.", 40)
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
    # önceki turda sırası gelmeyenler önce, sonra popülerlik sırası
    E, esk = st["esl"], st["seri"]
    if st.get("oku") != OKU:                                   # sayı artık başka yerden okunuyor: eski turun sayısı temel alınmaz (siteye gidenler korunur)
        esk = {k: {a: b for a, b in e.items() if a not in ("yay", "onc", "sic")} for k, e in esk.items()}
    sira = sorted(L, key=lambda r: (str(r["id"]) in E, 0))
    mm, eksik, kes = {}, 0, False
    for i, r in enumerate(sira):
        k = str(r["id"])
        if kes or time.time() - basla > SURE:
            eksik += 1
            continue
        try:
            e = E.get(k)
            if not e or ("yok" in e and (e.get("k") != KURAL or (simdi - datetime.fromisoformat(e["t"].replace("Z", "+00:00"))).days >= 30)):
                e = eslestir(r, X.get(r["id"]))
                if e:
                    E[k] = {**e, "t": damga, **({"k": KURAL} if "yok" in e else {})}
            if e and "mu" in e:
                d = mu(f"series/{e['mu']}")
                if d:
                    mm[k] = mu_oku(d, r, simdi.year)
                elif d is None:                                # MangaUpdates'te birleştirilmiş ya da silinmiş
                    E.pop(k, None)
        except KaynakHatasi as h:
            hatalar.append(f"{h}. Eldeki son sayılar korundu, tarama yarım kaldı.")
            kes, eksik = True, eksik + 1
        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{len(sira)} manga ({int(time.time() - basla)} sn)")
    yeni = {}
    for r in L:
        k, x, e = str(r["id"]), X.get(r["id"]), esk.get(str(r["id"])) or {}
        m = mm.get(k)
        sor = r["dur"] == "FINISHED" or (x or {}).get("status") == "FINISHED" or (m or {}).get("dur") == "B"
        ml = mal("manga", r.get("mal") or (x or {}).get("idMal")) if sor else None
        o = {a: b for a, b in karar(r, x, ml, m, e).items() if b not in (None, "")}
        ayni = o["s"] == "bitti" and e.get("s") == "bitti" and e.get("bol") == o["bol"]
        ara = simdi - datetime.fromisoformat(e["t"].replace("Z", "+00:00")) >= timedelta(hours=20) if ayni else False
        if m and m.get("ham"):
            o["mu"] = m["ham"]
        md = m.get("dur") if m else e.get("md")                # MangaUpdates'in durumu: arada mı sorusunda üçüncü oy
        if md:
            o["md"] = md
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
    giden = site_dosyasi(damga, L, X, yeni, anime, once)
    neden = fren(giden, once, kat)
    if neden:
        print(f"*** GÜVENLİK FRENİ: siteye giden dosya değişmedi ({neden}). ***")
        hatalar.append(f"Güvenlik freni: siteye yeni sayı gitmedi ({neden}).")
        giden = None
    st.update(oku=OKU, tur=st["tur"] + 1, t=damga, seri=yeni, esl={k: v for k, v in E.items() if k in yeni})
    metin = rapor(simdi, st["tur"], L, yeni, anime, st, eksik, hatalar, giden)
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
