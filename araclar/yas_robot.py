# -*- coding: utf-8 -*-
"""Animelog yaş robotu, DENEME sürümü (yalnızca GitHub'da çalışır; .github/workflows/yas-deneme.yml çağırır).

  python3 araclar/yas_robot.py     rapor/yas-rapor.md, rapor/yas-onizleme.json ve rapor/yas-durum.json yazar

Deneme sürümü veri/ klasörüne hiç yazmaz, siteye hiçbir şey gitmez. Kataloglar siteden yalnızca okunur.
Kaynaktan bir kez okunan bilgi yas-durum.json'da saklanır: yarıda kalırsa kaldığı yerden sürer, sonra yalnızca yeni seriler sorulur.

Kurallar (kullanıcı kararı, 25 Ara 2026)
- Anime: MyAnimeList "rating". g, pg = Genel · pg_13 = 13+ · r, r+ = 17+ · rx = 18+. r ya da r+ olup AniList'te Nudity (açık çıplaklık)
  etiketi SINIR ve üstündeyse 18+. Ana hikâyedeki TV / ONA / filmlerin en yükseği alınır; OVA ve özel bölümler sayılmaz.
- Manga: yetişkin işareti ya da güçlü Nudity = 18+ · güçlü Gore, MangaDex "erotica" ya da iki kaynaklı Ecchi = 17+ · çocuk serisi = Genel · kalan 13+.
  Animesinin R olması mangayı yükseltmez (Death Note mangası 13+). Shounen, Seinen gibi hedef kitle bilgisi yaş belirlemez.
- MangaDex yalnızca yükseltir, düşürmez: değerleri şiddeti göstermez. Eşleşme yalnızca AniList / MyAnimeList kimliğiyle yapılır, adla yapılmaz.
- Hiçbir kaynak "meme ucu görünüyor" bilgisini vermez; Nudity yüzdesi en yakın işarettir. Yanlış çıkan seri DUZELT listesine yazılır."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
from collections import Counter
from datetime import datetime, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from haber_robot import KOK, TR, oku, siteden, yaz  # noqa: E402
from takvim_robot import HIZLI, MAL, al, istek  # noqa: E402

RAPOR = os.environ.get("ANIMELOG_RAPOR") or os.path.join(KOK, "rapor")
DURUM, ONIZLE, METIN = (os.path.join(RAPOR, "yas-" + a) for a in ("durum.json", "onizleme.json", "rapor.md"))
MD = os.environ.get("ANIMELOG_MD_API") or "https://api.mangadex.org/manga"
MD_SURE = int(os.environ.get("ANIMELOG_SURE") or 80) * 60   # MangaDex'e ayrılan en uzun süre; kalan seri sonraki tura kalır
SINIR = 60                                                  # AniList etiket yüzdesi: bu ve üstü "güçlü" sayılır
DUZELT = {"anime": {}, "manga": {}}                         # elle düzeltme: {"kimlik": 0, 13, 17 ya da 18}
AD = {0: "Genel", 13: "13+", 17: "17+", 18: "18+", None: "etiket yok"}
MAL_YAS = {"g": 0, "pg": 0, "pg_13": 13, "r": 17, "r+": 17, "rx": 18}
MD_SIRA = {"": -1, "safe": 0, "suggestive": 1, "erotica": 2, "pornographic": 3}
HIKAYE = ("TV", "ONA", "Movie")
ORNEK_A = [16498, 1535, 22319, 33, 5114, 20, 19, 11061, 34599, 32281, 21]
ORNEK_M = [53390, 30021, 63327, 30002, 30001, 105778, 30642, 30564, 86551, 116534, 30104, 30013]


class Durdu(Exception):
    pass


# ---------- kaynaklar ----------
def cek(url, bas=None, ara=0.6):
    """GET. Kayıt yoksa None; dört denemede açılmazsa Durdu. Hata yazısında adres ve anahtar geçmez."""
    ad = ""
    for i in range(4):
        try:
            d = istek(url, bas=bas)
            if not isinstance(d, dict):
                raise ValueError("biçim")
            time.sleep(0 if HIZLI else ara)
            return d
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            ad = f"HTTP {e.code}"
            if e.code in (400, 401):
                break
            bekle = 60 if e.code in (403, 429) else 10
        except (OSError, ValueError) as e:
            ad, bekle = type(e).__name__, 10
        if i < 3:
            time.sleep(0 if HIZLI else bekle)
    raise Durdu(ad)


def mal_oku(tur, alan, istenen, kayit, cevir, kaydet):
    """MAL'dan alan okur: önce 500'lük popülerlik listesi, listede çıkmayanlar tek tek. Dönüş: sorun yazısı ya da ''."""
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if not k:
        return "MAL_CLIENT_ID tanımlı değil"
    bas, kalan = {"X-MAL-CLIENT-ID": k}, [i for i in istenen if str(i) not in kayit]
    if not kalan:
        return ""
    try:
        eksik = set(kalan)
        if len(kalan) > 60:
            for s in range(40):
                q = urllib.parse.urlencode({"ranking_type": "bypopularity", "limit": 500, "offset": s * 500, "nsfw": "true", "fields": alan})
                L = [(x or {}).get("node") or {} for x in (cek(f"{MAL}{tur}/ranking?{q}", bas, 1.0) or {}).get("data") or []]
                if not L or not any(alan in n for n in L):       # liste bu alanı vermiyorsa tek tek sorulur
                    break
                for n in L:
                    if n.get("id") in eksik and alan in n:
                        kayit[str(n["id"])] = cevir(n)
                        eksik.discard(n["id"])
                if not eksik or len(L) < 100:
                    break
        print(f"  MyAnimeList {tur}: listeden {len(kalan) - len(eksik)}, tek tek sorulacak {len(eksik)}", flush=True)
        kaydet()
        for i, n in enumerate([i for i in kalan if i in eksik], 1):
            kayit[str(n)] = cevir(cek(f"{MAL}{tur}/{n}?fields={alan}", bas) or {})
            if i % 200 == 0:
                print(f"  MyAnimeList {tur}: {i}/{len(eksik)}", flush=True)
                kaydet()
        return ""
    except Durdu as e:
        return f"MyAnimeList {tur} yarıda kaldı ({e})"


def yuzde(m, ad):
    return max([int(t.get("rank") or 0) for t in m.get("tags") or [] if t.get("name") == ad] or [0])


def al_oku(tur, istenen, kayit, kaydet):
    """AniList etiketleri. Anime MAL kimliğiyle, manga AniList kimliğiyle sorulur. Kayıt: [nudity, gore, ecchi, yetişkin, çocuk, animeleri]"""
    anime, kalan, n = tur == "ANIME", [i for i in istenen if str(i) not in kayit], 50 if tur == "ANIME" else 25
    q = ("query($i:[Int]){Page(page:1,perPage:50){media(%s:$i,type:%s){id idMal isAdult genres tags{name rank}%s}}}"
         % ("idMal_in" if anime else "id_in", tur, "" if anime else " relations{edges{relationType node{type idMal}}}"))
    try:
        for i in range(0, len(kalan), n):
            p, gelen = kalan[i:i + n], {}
            for m in al(q, i=p).get("media") or []:
                bag = [e["node"]["idMal"] for e in (m.get("relations") or {}).get("edges") or []
                       if e.get("relationType") == "ADAPTATION" and (e.get("node") or {}).get("type") == "ANIME" and e["node"].get("idMal")]
                v = [yuzde(m, "Nudity"), yuzde(m, "Gore"), int("Ecchi" in (m.get("genres") or [])), int(bool(m.get("isAdult"))), int(yuzde(m, "Kids") >= SINIR), bag]
                k = m.get("idMal") if anime else m.get("id")
                if k in gelen:                                   # aynı MAL kaydına bağlı iki AniList kaydı: güçlü olan
                    v = [max(a, b) for a, b in zip(v[:5], gelen[k][:5])] + [v[5]]
                gelen[k] = v
            for k in p:
                kayit[str(k)] = gelen.get(k, 0)                  # 0: AniList'te yok
            if i // n % 20 == 19:
                print(f"  AniList {tur}: {i + len(p)}/{len(kalan)}", flush=True)
                kaydet()
        return ""
    except RuntimeError as e:
        return f"AniList {tur} yarıda kaldı ({e})"


def md_oku(satirlar, kayit, kaydet):
    """MangaDex contentRating: adla aranır, yalnızca AniList ya da MAL kimliği aynı olan kayıt kabul edilir. '' = bulunamadı."""
    bas, kalan = time.time(), [r for r in satirlar if str(r["id"]) not in kayit]
    try:
        for i, r in enumerate(kalan, 1):
            if time.time() - bas > MD_SURE:
                return f"MangaDex süresi doldu, {len(kalan) - i + 1} seri sonraki tura kaldı"
            bul = ""
            for ad in dict.fromkeys(a for a in (r.get("al"), r.get("ad")) if a):
                q = [("title", ad), ("limit", 20)] + [("contentRating[]", c) for c in list(MD_SIRA)[1:]]
                for x in (cek(MD + "?" + urllib.parse.urlencode(q), ara=0.3) or {}).get("data") or []:
                    a = x.get("attributes") or {}
                    b, c = a.get("links") or {}, a.get("contentRating") or ""
                    if (str(b.get("al") or "") == str(r["id"]) or (r.get("mal") and str(b.get("mal") or "") == str(r["mal"]))) and MD_SIRA.get(c, -1) > MD_SIRA[bul]:
                        bul = c
                if bul:
                    break
            kayit[str(r["id"])] = bul
            if i % 200 == 0:
                print(f"  MangaDex: {i}/{len(kalan)}", flush=True)
                kaydet()
        return ""
    except Durdu as e:
        return f"MangaDex yarıda kaldı ({e})"


# ---------- kurallar ----------
def zincir(r, seri):
    """Ana hikâyenin TV / ONA / film halkaları. Zincir bilinmiyorsa yalnızca kartın kendi kaydı (yan hikâye karışmasın)."""
    z = ((seri.get("s") or {}).get(str(r[0])) or {}).get("z") or []
    L = [int(t[0]) for t in z if isinstance(t, list) and len(t) > 1 and t[1] in HIKAYE and str(t[0]).isdigit() and int(t[0]) > 0]
    return L or [r[0]]


def anime_yas(r, seri, st):
    """(yaş ya da None, dayanak)"""
    if str(r[0]) in DUZELT["anime"]:
        return DUZELT["anime"][str(r[0])], "elle düzeltme"
    en, neden = None, "MyAnimeList'te değer yok"
    for i in zincir(r, seri):
        d = st["mal"].get(str(i)) or ""
        y = MAL_YAS.get(d)
        if y is None:
            continue
        n, a = f"MAL {d}", st["aa"].get(str(i)) or [0] * 6
        if a[3] and y >= 17:
            y, n = 18, n + ", AniList yetişkin"
        elif y == 17 and a[0] >= SINIR:
            y, n = 18, n + f", çıplaklık %{a[0]}"
        if en is None or y > en:
            en, neden = y, n
    return en, neden


def manga_yas(r, st):
    k = str(r["id"])
    if k in DUZELT["manga"]:
        return DUZELT["manga"][k], "elle düzeltme"
    nu, go, ec, yet, co, bag = st["am"].get(k) or [0, 0, 0, 0, 0, []]
    mt, me, mk = (st["mm"].get(str(r.get("mal"))) if r.get("mal") else None) or [0, 0, 0]
    d = st["md"].get(k) or ""
    if yet or mt or d == "pornographic":
        return 18, "AniList yetişkin" if yet else "MAL Hentai/Erotica" if mt else "MangaDex pornographic"
    if nu >= SINIR:
        return 18, f"çıplaklık %{nu}" + (", MangaDex erotica" if d == "erotica" else "")
    if go >= SINIR:
        return 17, f"kan %{go}"
    if d == "erotica":
        return 17, f"MangaDex erotica, çıplaklık %{nu}"
    if (ec or me) and (d == "suggestive" or (ec and me)):
        return 17, "Ecchi, " + ("MangaDex suggestive" if d == "suggestive" else "iki kaynakta")
    a = [MAL_YAS[v] for v in (st["mal"].get(str(i)) for i in bag) if v in MAL_YAS]
    if not (ec or me or nu or go >= 20 or d == "suggestive" or "h" in (r.get("tur") or "")) and (co or mk or (a and max(a) == 0)):
        return 0, "çocuk serisi" if co or mk else "animesi MAL'da G/PG"
    return 13, "yükselten işaret yok"


def eski_yas(g):
    """Sitedeki bugünkü tahmin (ageOf)."""
    if "K" in g and ("h" in g or "2" in g):
        return "18+"
    return "16+" if set(g) & set("hKeHC") or ("2" in g and set(g) & set("tp")) else "7+" if "5" in g else "13+"


# ---------- rapor ----------
SAY = lambda v: f"{v:,}".replace(",", ".")
KIS = lambda s, n=60: (s if len(s) <= n else s[:n - 1] + "…").replace("|", "/")


def rapor(simdi, A, M, ya, ym, st, sorun):
    ada, adm = {r[0]: r[2] or r[1] for r in A}, {r["id"]: r["ad"] for r in M}
    ea = {r[0]: eski_yas(r[12] if len(r) > 12 else "") for r in A}
    sa, sm = Counter(v[0] for v in ya.values()), Counter(v[0] for v in ym.values())
    m = ["# Yaş derecelendirmesi: deneme raporu", "", f"**{simdi.astimezone(TR):%d.%m.%Y %H:%M}** · Siteye hiçbir şey gitmedi.", ""]
    m += ["> ⚠️ TARAMA EKSİK: " + "; ".join(sorun) + ". Görevi yeniden çalıştırınca kaldığı yerden sürer.", ""] if sorun else []
    m += ["| | Anime | Manga |", "|---|---|---|"] + [f"| {AD[k]} | {SAY(sa[k])} | {SAY(sm[k])} |" for k in (0, 13, 17, 18, None)]
    dex = Counter(st["md"].get(str(r["id"]), "sorulmadı") or "bulunamadı" for r in M)
    m += ["", "MangaDex: " + ", ".join(f"{k} {SAY(v)}" for k, v in dex.most_common()), ""]

    def tablo(bas, L, ad, y, n=60, eski=None, not_=""):
        s = [f"## {bas} ({SAY(len(L))})", ""] + ([not_, ""] if not_ else [])
        if not L:
            return s + ["Yok.", ""]
        s += ["| Seri | " + ("Bugün | " if eski else "") + "Yeni | Dayanak |", "|---|" + ("---|" if eski else "") + "---|---|"]
        s += [f"| {KIS(ad[i])} | " + (f"{eski[i]} | " if eski else "") + f"{AD[y[i][0]]} | {y[i][1]} |" for i in L[:n]]
        return s + ([f"\n…ve {SAY(len(L) - n)} seri daha."] if len(L) > n else []) + [""]
    nud = lambda i, s: (st[s].get(str(i)) or [0, 0])
    m += tablo("Anime: tanıdık seriler", [i for i in ORNEK_A if i in ya], ada, ya, 99, ea)
    m += tablo("Manga: tanıdık seriler", [i for i in ORNEK_M if i in ym], adm, ym, 99)
    m += tablo("Anime 18+", [i for i in ya if ya[i][0] == 18], ada, ya, 200, ea)
    m += tablo("Manga 18+", [i for i in ym if ym[i][0] == 18], adm, ym, 200)
    m += tablo("Anime: R ya da R+, çıplaklık %30-59 (17+ kaldı)", [i for i in ya if ya[i][0] == 17 and 30 <= nud(i, "aa")[0] < SINIR], ada, ya, 80, ea, "18+ olması gereken var mı?")
    m += tablo("Anime: MAL 13+ ya da Genel diyor, AniList güçlü çıplaklık ya da kan diyor", [i for i in ya if ya[i][0] in (0, 13) and max(nud(i, "aa")[:2]) >= SINIR], ada, ya, 80, ea)
    m += tablo("Manga: çıplaklık %30-59", [i for i in ym if 30 <= nud(i, "am")[0] < SINIR], adm, ym, 80)
    m += tablo("Manga: MangaDex erotica, 17+ kaldı", [i for i in ym if ym[i][1].startswith("MangaDex erotica")], adm, ym, 80)
    m += tablo("Manga: kan %40-59 (13+ kaldı)", [i for i in ym if ym[i][0] == 13 and 40 <= nud(i, "am")[1] < SINIR], adm, ym, 80)
    m += tablo("Manga 17+ (en popüler)", [i for i in ym if ym[i][0] == 17], adm, ym, 60)
    m += tablo("Manga Genel", [i for i in ym if ym[i][0] == 0], adm, ym, 80)
    m += tablo("Anime: etiketsiz", [i for i in ya if ya[i][0] is None], ada, ya, 60, ea)
    return "\n".join(m + ["Kaynaklar: MyAnimeList, AniList, MangaDex.", ""])


def tara():
    simdi = datetime.now(timezone.utc)
    A, M, seri = siteden("anime-db-v3.json", list, 2000), siteden("manga-v1.json", list, 3000), siteden("kapak/seri.json", dict, 2)
    if not A or not M or not seri or not isinstance(seri.get("s"), dict):
        print("DUR: sitedeki katalog okunamadı; rapor değişmedi.")
        return 1
    M.sort(key=lambda r: -(r.get("pop") or 0))
    st = oku(DURUM)
    st = st if isinstance(st, dict) and st.get("v") == 1 else {"v": 1}
    for k in ("mal", "aa", "am", "mm", "md"):
        st[k] = st[k] if isinstance(st.get(k), dict) else {}
    kaydet = lambda: yaz(DURUM, st)
    ids = list(dict.fromkeys(i for r in A for i in zincir(r, seri)))
    print(f"{len(A)} anime ({len(ids)} ana hikâye kaydı), {len(M)} manga", flush=True)
    tl = lambda n: {g.get("name") for g in n.get("genres") or []}
    sorun = [s for s in (
        al_oku("ANIME", ids, st["aa"], kaydet),
        al_oku("MANGA", [r["id"] for r in M if r["id"] < 900000000], st["am"], kaydet),
        mal_oku("anime", "rating", ids + sorted({i for v in st["am"].values() if v for i in v[5]} - set(ids)), st["mal"], lambda n: str(n.get("rating") or ""), kaydet),
        mal_oku("manga", "genres", [r["mal"] for r in M if r.get("mal")], st["mm"],
                lambda n: [int(bool(tl(n) & {"Hentai", "Erotica"})), int("Ecchi" in tl(n)), int("Kids" in tl(n))], kaydet),
        md_oku(M, st["md"], kaydet)) if s]
    kaydet()
    ya, ym = {r[0]: anime_yas(r, seri, st) for r in A}, {r["id"]: manga_yas(r, st) for r in M}
    yaz(ONIZLE, {"v": 1, "t": simdi.strftime("%Y-%m-%dT%H:%M:%SZ"), "tam": not sorun,
                 "a": {str(k): v[0] for k, v in ya.items() if v[0] is not None}, "m": {str(k): v[0] for k, v in ym.items()}})
    os.makedirs(RAPOR, exist_ok=True)
    with open(METIN, "w", encoding="utf-8") as f:
        f.write(rapor(simdi, A, M, ya, ym, st, sorun))
    print("\n".join("  ! " + s for s in sorun) or "Tarama tamam.")
    return 3 if sorun else 0


if __name__ == "__main__":
    sys.exit(tara())
