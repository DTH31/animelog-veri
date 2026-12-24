# -*- coding: utf-8 -*-
"""Animelog takvim robotu (yalnızca GitHub'da çalışır; .github/workflows/haberler.yml çağırır).

  python3 araclar/takvim_robot.py     veri/takvim-v2.json (haftalık takvim) ve veri/yaklasan-v1.json (yaklaşan seriler) yazar

Kaynak: AniList (gerçek yayın anı ve bölüm numarası). Resmî MyAnimeList API'si yalnızca AniList'in yayın saatini bilmediği,
katalogda bulunan serilerin gününü tamamlar; kapalıysa takvim onsuz çıkar.
Kurallar: Zaman UTC saniye olarak saklanır, Türkiye saatine site çevirir. Bölüm numarası hiçbir zaman hesaplanmaz.
Denetimden (fren) geçmeyen dosya yazılmaz, eskisi aynen kalır. Kataloglar siteden yalnızca okunur."""
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from haber_robot import DURUM, TR, VERI, oku, siteden, tarih, yaz  # noqa: E402

TAKVIM, YAKLASAN = os.path.join(VERI, "takvim-v2.json"), os.path.join(VERI, "yaklasan-v1.json")
ANILIST = os.environ.get("ANIMELOG_ANILIST_URL") or "https://graphql.anilist.co"
MAL = os.environ.get("ANIMELOG_MAL_API") or "https://api.myanimelist.net/v2/"
HIZLI = bool(os.environ.get("ANIMELOG_ARASIZ"))
GUN = 86400
GERI, ILERI = 28, 16                    # takvim dosyası kaç gün geriyi ve ileriyi taşır
BILINEN = 2500                          # katalogda olmayan seri ancak bu kadar AniList üyesi varsa girer
DIZI = ("TV", "TV_SHORT", "ONA")
BICIM = {"TV": "TV", "TV_SHORT": "TV", "ONA": "ONA", "MOVIE": "Film", "OVA": "OVA", "SPECIAL": "Özel"}
KAPAK = re.compile(r"https://[a-z0-9.-]*anilist\.co/[^\s\"'<>\\]{5,300}\Z", re.I)


# ---------- kaynaklar ----------
def istek(url, veri=None, bas=None):
    r = urllib.request.Request(url, data=veri, headers={"User-Agent": "Animelog-robot/1.0", "Accept": "application/json", **(bas or {})})
    with urllib.request.urlopen(r, timeout=40) as y:
        return json.loads(y.read().decode("utf-8"))


def al(sorgu, **v):
    """AniList isteği. Hız sınırında istenen süre kadar bekler; dakikada 30 isteği geçmez."""
    son = None
    for i in range(4):
        try:
            d = istek(ANILIST, json.dumps({"query": sorgu, "variables": v}).encode(), {"Content-Type": "application/json"})
            time.sleep(0 if HIZLI else 2.1)
            if not isinstance(d, dict) or not isinstance((d.get("data") or {}).get("Page"), dict) or d.get("errors"):
                raise ValueError("AniList boş ya da hatalı yanıt verdi")
            return d["data"]["Page"]
        except urllib.error.HTTPError as e:
            son = f"AniList HTTP {e.code}"
            try:
                bekle = min(90, max(5, int(e.headers.get("Retry-After") or 0)))
            except ValueError:
                bekle = 60
            if e.code in (400, 401, 403, 404):
                break
        except (OSError, ValueError) as e:
            son, bekle = f"AniList yanıt vermedi ({type(e).__name__})", 10
        if i < 3:
            print(f"  ! {son}; {bekle} sn sonra yeniden (deneme {i + 1}/4)")
            time.sleep(0 if HIZLI else bekle)
    raise RuntimeError(son)


def yayinlar(a, b):
    q = ("query($a:Int,$b:Int,$p:Int){Page(page:$p,perPage:50){pageInfo{hasNextPage}"
         "airingSchedules(airingAt_greater:$a,airingAt_lesser:$b,sort:TIME){airingAt episode mediaId}}}")
    L = []
    for p in range(1, 81):
        d = al(q, a=a, b=b, p=p)
        L += [x for x in d.get("airingSchedules") or [] if isinstance(x, dict)]
        if not (d.get("pageInfo") or {}).get("hasNextPage"):
            return L
    raise RuntimeError("AniList yayın listesi beklenenden uzun")


ALAN = ("id idMal title{romaji english} format episodes status isAdult countryOfOrigin popularity "
        "startDate{year month day} season seasonYear nextAiringEpisode{airingAt episode} coverImage{large} description(asHtml:false)")


def seriler(ids):
    q = "query($i:[Int]){Page(page:1,perPage:50){media(id_in:$i,type:ANIME){" + ALAN + "}}}"
    m, ids = {}, sorted(ids)
    for i in range(0, len(ids), 50):
        for x in al(q, i=ids[i:i + 50]).get("media") or []:
            m[x["id"]] = x
    return m


def duyurular():
    q = ("query($p:Int){Page(page:$p,perPage:50){pageInfo{hasNextPage}"
         "media(type:ANIME,status:NOT_YET_RELEASED,isAdult:false,sort:POPULARITY_DESC){" + ALAN + "}}}")
    L = []
    for p in range(1, 9):
        d = al(q, p=p)
        L += d.get("media") or []
        if not (d.get("pageInfo") or {}).get("hasNextPage"):
            break
    return L


def al_durum(ids):
    q = "query($i:[Int]){Page(page:1,perPage:50){media(idMal_in:$i,type:ANIME){idMal status nextAiringEpisode{airingAt}}}}"
    r = {}
    for i in range(0, len(ids), 50):
        for x in al(q, i=ids[i:i + 50]).get("media") or []:
            r[sayi(x.get("idMal"))] = "R" if x.get("status") == "RELEASING" and not x.get("nextAiringEpisode") else "-"
    return r


def mal_yayinda():
    """MyAnimeList'in "şu an yayında" listesi (yayın günü ve Japonya saatiyle). Anahtar başlıkta gider, hiçbir yere yazılmaz."""
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if not k:
        return None
    try:
        d = istek(MAL + "anime/ranking?ranking_type=airing&limit=500&fields=num_episodes,status,start_date,broadcast,media_type,num_list_users",
                  bas={"X-MAL-CLIENT-ID": k})
        L = [x["node"] for x in d.get("data") or [] if isinstance(x, dict) and isinstance(x.get("node"), dict)]
        return L or None
    except Exception as e:
        print(f"  ! MyAnimeList okunamadı ({type(e).__name__}); takvim yalnızca AniList ile çıkıyor.")
        return None


# ---------- yardımcılar ----------
def sayi(x):
    try:
        x = int(x)
        return x if x > 0 else None
    except (TypeError, ValueError):
        return None


def metin(x, n):
    return re.sub(r"\s+", " ", str(x or "")).strip()[:n]


def ozet(t, n=320):
    t = re.sub(r"~!.*?!~|<[^>]+>|\(Source:[^)]*\)|\[Written by[^\]]*\]", " ", str(t or ""), flags=re.S | re.I)
    t = re.sub(r"\s+", " ", html.unescape(t)).strip()
    if len(t) <= n:
        return t
    t = t[:n]
    i = max(t.rfind(x) for x in (". ", "! ", "? "))
    return t[:i + 1] if i > 120 else re.sub(r"\s\S*$", "", t) + "…"


def kapak(x):
    u = str(((x.get("coverImage") or {}).get("large")) or "")
    return u if KAPAK.match(u) and "/default." not in u else ""


def tarih3(d, tam=False):
    """AniList tarihi: 2027-01-10, gün yoksa 2027-01, ay yoksa 2027. tam=True: yalnızca gün belliyse."""
    d = d or {}
    y, a, g = sayi(d.get("year")), sayi(d.get("month")), sayi(d.get("day"))
    try:
        datetime(y or 1, a or 1, g or 1)
    except ValueError:                                            # 31 Kasım gibi olanaksız gün: yalnızca yıl kalır
        a = g = None
    if y and a and g:
        return f"{y}-{a:02d}-{g:02d}"
    return "" if tam or not y else f"{y}-{a:02d}" if a else str(y)


def katalog():
    """Sitedeki katalogda ya da bugünkü takvimde bulunan MAL kimlikleri ve takvimde gizli tutulanlar (çocuk serileri)."""
    ids, gizli, acik = set(), set(), set()
    for r in siteden("anime-db-v3.json", list, 2000) or []:
        try:
            ids |= {int(p[0]) for p in r[9]} | {int(r[0])}
        except (TypeError, ValueError, IndexError):
            continue
    for L in ((siteden("takvim-v1.json", dict, 2) or {}).get("d") or {}).values():
        for r in L if isinstance(L, list) else []:
            if isinstance(r, list) and len(r) > 3 and sayi(r[0]):
                (gizli if r[3] else acik).add(int(r[0]))
    for L in (((siteden("guncel-v1.json", dict, 2) or {}).get("bolumler") or {}).get("n") or {}).values():
        ids |= {int(r[0]) for r in L if isinstance(r, list) and r and sayi(r[0])} if isinstance(L, list) else set()
    return ids, gizli, acik


GUNLER = {g: i for i, g in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"), 1)}


def tr_gun(b):
    """MAL yayın günü (Japonya) -> (Türkiye günü 1-7, "SS:DD"). Saat bilinmiyorsa gün olduğu gibi kalır, saat uydurulmaz."""
    g = GUNLER.get(str((b or {}).get("day_of_the_week") or "").lower())
    if not g:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d\d)", str((b or {}).get("start_time") or ""))
    if not m:
        return g, ""
    dk = int(m.group(1)) * 60 + int(m.group(2)) - 360
    g += dk // 1440
    dk %= 1440
    return (g - 1) % 7 + 1, f"{dk // 60:02d}:{dk % 60:02d}"


# ---------- dosyalar ----------
def takvim_yap(simdi, kat, gizli, acik):
    pzt = (simdi.astimezone(TR)).replace(hour=0, minute=0, second=0, microsecond=0)
    pzt -= timedelta(days=pzt.weekday())
    bas, bit = int(pzt.timestamp()) - GERI * GUN, int(pzt.timestamp()) + (7 + ILERI) * GUN
    ham = yayinlar(bas - 1, bit)
    M = seriler({x["mediaId"] for x in ham if sayi(x.get("mediaId"))})
    s, y, var = {}, set(), {}
    for x in ham:
        m = M.get(x.get("mediaId"))
        at, ep = sayi(x.get("airingAt")), sayi(x.get("episode"))
        if not m or not at or not ep or not bas <= at < bit or m.get("isAdult") or m.get("format") not in DIZI:
            continue
        mid, pop = sayi(m.get("idMal")), int(m.get("popularity") or 0)
        bizde = mid in kat or mid in gizli or mid in acik
        if not mid or not (bizde or (pop >= BILINEN and m.get("countryOfOrigin") == "JP")):
            continue
        if var.setdefault(mid, m["id"]) != m["id"]:             # aynı MAL kaydına bağlı ikinci AniList kaydı
            continue
        y.add((mid, ep, at))
        if str(mid) not in s:
            t, n = m.get("title") or {}, m.get("nextAiringEpisode") or {}
            o = {"ad": metin(t.get("romaji") or t.get("english"), 160), "dur": {"RELEASING": "R", "FINISHED": "F", "HIATUS": "H", "CANCELLED": "F"}.get(m.get("status"), "N")}
            for k, v in (("en", metin(t.get("english"), 160)), ("top", sayi(m.get("episodes"))), ("bas", tarih3(m.get("startDate"), True)),
                         ("sn", [int(n["episode"]), int(n["airingAt"])] if sayi(n.get("episode")) and sayi(n.get("airingAt")) else None),
                         ("k", 1 if mid in gizli or (pop < BILINEN and mid not in acik and mid not in kat) else 0)):
                if v:
                    o[k] = v
            if mid not in kat:
                o.update({k: v for k, v in (("c", kapak(m)), ("oz", ozet(m.get("description")))) if v})
            s[str(mid)] = o
    # bir seri için bölüm no toplamı aşıyorsa kaynağın toplamı eskimiştir: toplam yazılmaz
    for mid, ep, _ in y:
        o = s[str(mid)]
        if o.get("top") and ep > o["top"]:
            o.pop("top")
    g, mal = [], mal_yayinda()
    aday = [sayi(x.get("id")) for x in mal or [] if tr_gun(x.get("broadcast")) and sayi(x.get("id")) in kat | acik | gizli and str(x["id"]) not in s]
    dur = al_durum(aday) if aday else {}
    for x in mal or []:
        if dur.get(sayi(x.get("id")), "R") != "R":             # AniList "bitti / ara verdi" diyor ya da sonraki yayını ileri bir tarihte
            continue
        mid, z = sayi(x.get("id")), tr_gun(x.get("broadcast"))
        if not mid or not z or str(mid) in s or x.get("status") != "currently_airing" or str(x.get("media_type")).lower() not in ("tv", "ona") \
                or not (mid in kat or mid in acik or mid in gizli):
            continue
        st = str(x.get("start_date") or "")
        o = {"ad": metin(x.get("title"), 160), "dur": "R"}
        for k, v in (("top", sayi(x.get("num_episodes"))), ("bas", st if re.fullmatch(r"\d{4}-\d\d-\d\d", st) else ""),
                     ("k", 1 if mid in gizli or (mid not in acik and int(x.get("num_list_users") or 0) < BILINEN) else 0)):
            if v:
                o[k] = v
        s[str(mid)] = o
        g.append([mid, z[0], z[1]])
    return {"v": 2, "t": simdi.strftime("%Y-%m-%dT%H:%M:%SZ"), "kaynak": "AniList" + (" + MyAnimeList" if mal else ""), "bas": bas, "bit": bit,
            "s": s, "y": [list(r) for r in sorted(y, key=lambda r: (r[2], r[0], r[1]))], "g": sorted(g)}


MEVSIM = {"WINTER": "K", "SPRING": "B", "SUMMER": "Y", "FALL": "S"}


def yaklasan_yap(simdi, kat):
    bugun, x, gor = simdi.astimezone(TR).strftime("%Y-%m-%d"), [], set()
    for m in duyurular():
        pop, bic = int(m.get("popularity") or 0), BICIM.get(m.get("format"))
        mid, t = sayi(m.get("idMal")) or 0, m.get("title") or {}
        if m.get("isAdult") or not bic or m["id"] in gor or not (mid in kat or (pop >= BILINEN and m.get("countryOfOrigin") == "JP")):
            continue
        at = sayi((m.get("nextAiringEpisode") or {}).get("airingAt")) or 0
        z = tarih3(m.get("startDate"))
        if at and (len(z) < 10 or abs(datetime.strptime(z, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() - at) < 3 * GUN):
            z = datetime.fromtimestamp(at, TR).strftime("%Y-%m-%d")       # yayın anı biliniyorsa Türkiye günü
        else:
            at = 0
        if len(z) == 4 and MEVSIM.get(m.get("season")) and sayi(m.get("seasonYear")) == int(z):
            z += "-" + MEVSIM[m["season"]]
        if not z and MEVSIM.get(m.get("season")) and sayi(m.get("seasonYear")):
            z = f"{m['seasonYear']}-{MEVSIM[m['season']]}"
        ad = metin(t.get("romaji") or t.get("english"), 160)
        if not z or not ad or int(z[:4]) > simdi.year + 3 or (len(z) == 10 and z < bugun) or z[:4] < bugun[:4]:
            continue
        gor.add(m["id"])
        o = {"id": mid, "al": m["id"], "ad": ad, "f": bic, "z": z, "p": pop}
        for k, v in (("en", metin(t.get("english"), 160)), ("ep", sayi(m.get("episodes"))), ("at", at)):
            if v:
                o[k] = v
        if mid not in kat:
            o.update({k: v for k, v in (("c", kapak(m)), ("oz", ozet(m.get("description"), 260))) if v})
        x.append(o)
    x.sort(key=lambda o: -o["p"])
    return {"v": 1, "t": simdi.strftime("%Y-%m-%dT%H:%M:%SZ"), "kaynak": "AniList", "x": x[:300]}


# ---------- fren ----------
def sinir(simdi):
    """Önceki sağlam dosyaya göre izin verilen en küçük oran: %60; sezon değişimine 10 gün kaladan 2 hafta sonrasına kadar %30."""
    t = simdi.astimezone(TR)
    for d in range(-14, 11):
        g = t + timedelta(days=d)
        if g.day == 1 and g.month in (1, 4, 7, 10):
            return 0.3
    return 0.6


def takvim_freni(d, eski=None, simdi=None):
    """Sağlamsa boş metin, değilse nedeni döner."""
    if not isinstance(d, dict) or d.get("v") != 2 or not isinstance(d.get("s"), dict) or not isinstance(d.get("y"), list) or not isinstance(d.get("g"), list):
        return "takvim dosyası bozuk"
    if any(not isinstance(d.get(k), int) for k in ("bas", "bit")) or not 7 * GUN < d["bit"] - d["bas"] < 90 * GUN or "T" not in str(d.get("t")):
        return "takvimin tarih aralığı bozuk"
    for r in d["y"]:
        if not isinstance(r, list) or len(r) != 3 or any(type(v) is not int or v <= 0 for v in r) or str(r[0]) not in d["s"] or not d["bas"] <= r[2] < d["bit"]:
            return "takvimde bozuk yayın satırı var"
        if (d["s"][str(r[0])].get("top") or 10 ** 6) < r[1]:
            return "takvimde toplamı aşan bölüm var"
    if any(not isinstance(o, dict) or not o.get("ad") or o.get("dur") not in ("R", "F", "H", "N") for o in d["s"].values()):
        return "takvimde adı ya da durumu olmayan seri var"
    if any(not isinstance(r, list) or len(r) != 3 or str(r[0]) not in d["s"] or r[1] not in range(1, 8) or not re.fullmatch(r"(\d\d:\d\d)?", str(r[2])) for r in d["g"]):
        return "takvimde bozuk gün satırı var"
    n = len({r[0] for r in d["y"]})
    if n < 15:
        return f"takvimde yalnızca {n} seri var"
    if len(json.dumps(d, ensure_ascii=False)) > 400000:
        return "takvim dosyası beklenenden çok büyük"
    if eski and not takvim_freni(eski):
        e = len({r[0] for r in eski["y"]})
        if n < e * sinir(simdi or datetime.now(timezone.utc)):
            return f"takvim birden küçüldü ({e} seriden {n} seriye)"
    return ""


def yaklasan_freni(d, eski=None, simdi=None):
    if not isinstance(d, dict) or d.get("v") != 1 or not isinstance(d.get("x"), list) or "T" not in str(d.get("t")):
        return "yaklaşan dosyası bozuk"
    for o in d["x"]:
        if not isinstance(o, dict) or not o.get("ad") or not o.get("f") or not re.fullmatch(r"\d{4}(-\d\d(-\d\d)?|-[KBYS])?", str(o.get("z"))) or type(o.get("al")) is not int:
            return "yaklaşan listesinde bozuk satır var"
    n = len(d["x"])
    if n < 15:
        return f"yaklaşan listesinde yalnızca {n} seri var"
    if len(json.dumps(d, ensure_ascii=False)) > 400000:
        return "yaklaşan dosyası beklenenden çok büyük"
    if eski and not yaklasan_freni(eski) and n < len(eski["x"]) * sinir(simdi or datetime.now(timezone.utc)):
        return f"yaklaşan listesi birden küçüldü ({len(eski['x'])} seriden {n} seriye)"
    return ""


def uret():
    simdi = datetime.now(timezone.utc)
    if os.environ.get("ANIMELOG_SIMDI"):                          # yalnızca denemede
        simdi = datetime.fromisoformat(os.environ["ANIMELOG_SIMDI"])
    damga = simdi.strftime("%Y-%m-%dT%H:%M:%SZ")
    d = oku(DURUM) or {}
    bol = d.get("bolumler") if isinstance(d.get("bolumler"), dict) else {}
    kat, gizli, acik = katalog()
    satir = []
    for k, ad, yol, yap, fren, say in (
            ("takvim", "Anime takvimi", TAKVIM, lambda: takvim_yap(simdi, kat, gizli, acik), takvim_freni, lambda v: len(v["s"])),
            ("yaklasan", "Yaklaşan listesi", YAKLASAN, lambda: yaklasan_yap(simdi, kat), yaklasan_freni, lambda v: len(v["x"]))):
        b = dict(bol.get(k) or {})
        b["son_deneme"] = damga
        try:
            if not kat:
                raise RuntimeError("sitedeki anime kataloğu okunamadı")
            v = yap()
            neden = fren(v, oku(yol), simdi)
        except Exception as e:
            v, neden = None, str(e) if isinstance(e, RuntimeError) else f"beklenmeyen hata ({type(e).__name__})"
        if neden:
            b.update(hata=int(b.get("hata") or 0) + 1, neden=neden[:200])
            print(f"\n*** GÜVENLİK FRENİ: {os.path.basename(yol)} değişmedi ({neden}). Eski dosya duruyor. ***")
        else:
            yaz(yol, v)
            b.update(son_basari=damga, hata=0, adet=say(v), neden="")
        bol[k] = b
        satir.append(f"| {'⚠️' if neden else '✅'} | {ad} | {b.get('adet', '-')} | {tarih(b.get('son_basari'))} | {b['neden'] or 'sorun yok'} |")
    d.update(v=1, t=damga, bolumler=bol, ust_uste=max((int(b.get("hata") or 0) for b in bol.values()), default=0))
    yaz(DURUM, d, indent=1)
    m = "\n".join(["", "## Animelog takvim robotu", "", "| Sonuç | Bölüm | Seri | Son başarılı tur | Not |", "|---|---|---|---|---|"] + satir)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(m + "\n")
    print(m)
    return 0                                                      # tek seferlik aksaklık görevi kırmızı yapmaz; karar "bildir" adımında


if __name__ == "__main__":
    sys.exit(uret())
