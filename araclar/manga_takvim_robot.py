# -*- coding: utf-8 -*-
"""Animelog manga takvimi robotu (yalnızca GitHub'da çalışır; .github/workflows/manga-takvim.yml çağırır).

  python3 araclar/manga_takvim_robot.py     veri/manga-takvim-v1.json (siteye giden), rapor/manga-cikis.json ve rapor/manga-takvim.md yazar

Mangaların önceden açıklanmış yayın takvimi yoktur. Son 42 günde gerçekten çıkan İngilizce bölümlerden her serinin günü ve sıklığı bulunur.
Kaynak: MangaUpdates günlük çıkış listesi (seri, bolum_robot.py'nin bulduğu kesin kimlikle eşleşir) ve MangaDex (AniList kimliği ya da tek anlamlı ad).

Kurallar
- Çıkışlar rapor/manga-cikis.json'da birikir. Her tur yalnızca son günlere bakar; kaçan günler sonraki turda tamamlanır, ilk tur 42 günü tarar.
- Gün Türkiye saatine göredir. Aynı bölüm iki kaynakta varsa en erken tarih geçerlidir.
- Takvime giren: son 42 günde en az 2 farklı günde bölümü çıkan, sıklığı 18 günü aşmayan ve durmamış seri
  (haftalıkta son çıkış en çok 21, iki haftalıkta 35 gün önce). Bitmiş seri girmez.
- Günü sık değişen seri "düzensiz" (d:1) işaretlenir. Hiçbir gelecek tarih üretilmez.
- Çıkan bölüm, sitedeki yayınlanan sayıdan (bolum-v1.json) ilerideyse o sayı da yükselir; asla küçülmez, toplam yazılmaz.
  Tek başına uzak bir numara (94'ten 109'a) yükseltmez; ardışık çıkışlarla desteklenmesi gerekir.
- Aynı seriyi iki grup farklı bölümden çeviriyorsa öndeki çevirinin günü geçerlidir.
- Boş, bozuk ya da öncekinin %60'ından küçük takvim yayınlanmaz; eskisi kalır."""
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
from collections import Counter
from datetime import date, datetime, timedelta, timezone

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bolum_robot import AY, DURUM as BOLUM_DURUM, RAPOR, SITEYE as BOLUM, TURLER, KaynakHatasi, SAY, mu, norm  # noqa: E402
from haber_robot import TR, VERI, oku, siteden, tarih, yaz  # noqa: E402
from takvim_robot import HIZLI, istek, sayi  # noqa: E402

CIKTI, KAYIT, METIN = os.path.join(VERI, "manga-takvim-v1.json"), os.path.join(RAPOR, "manga-cikis.json"), os.path.join(RAPOR, "manga-takvim.md")
MD = os.environ.get("ANIMELOG_MANGADEX_URL") or "https://api.mangadex.org/chapter"
PENCERE = 42                            # kaç günün çıkışına bakılır
TEKRAR = 3                              # her tur, son başarılı turdan bu kadar gün öncesine kadar yeniden bakar (geç girilen kayıtlar)
EN_AZ = int(os.environ.get("ANIMELOG_ENAZ") or 60)
ESIK_GUN = 5                            # bir kaynak bu kadar gün alınamazsa bildirilir
SIFIR = date(1970, 1, 1)
GERI = {"85563": (109, 94)}             # 25 Aralık'taki ilk turun tek MangaDex kaydıyla yanlış yükselttiği sayı; bir kez 94'e döner
GUNLER = "Pazartesi Salı Çarşamba Perşembe Cuma Cumartesi Pazar".split()


def gun(t):
    return (t - SIFIR).days


def bolum(s):
    """'232' → 232, '10.5' → 10.5, '122-126' → 126, 'v2 c14' → 14. Yoksa None."""
    s = re.sub(r"\bv(?:ol)?\.?\s*\d+(?:\.\d+)?", " ", str(s or ""), flags=re.I)
    m = re.search(r"(\d+(?:\.\d+)?)(?:\s*[-–]\s*(\d+(?:\.\d+)?))?", s)
    if not m:
        return None
    a, b = float(m[1]), float(m[2]) if m[2] else 0
    v = b if a < b < a + 200 else a
    return int(v) if v == int(v) and 0 <= v < 1e5 else v if 0 <= v < 1e5 else None


def an(s):
    try:
        z = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
        return z if z.tzinfo else z.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------- kaynaklar: her biri [(AniList kimliği, bölüm, gün)] döndürür ----------
def mu_cikis(bas, bugun, mu_al, tablo, bagli):
    """MangaUpdates: sayfa başına iki günlük çıkış. Eklenme anı (Türkiye günü) çıkış gününe yakınsa o kullanılır."""
    K, n, gorulen = [], 0, set()
    for sayfa in range(1, 41):
        d = mu(f"releases/days?page={sayfa}&include_metadata=true")
        if d is False:
            raise KaynakHatasi("MangaUpdates çıkış listesi okunamadı")
        L = [x for x in (d or {}).get("results") or [] if isinstance(x, dict) and isinstance(x.get("record"), dict)]
        if not L:
            if sayfa == 1:
                raise KaynakHatasi("MangaUpdates çıkış listesi boş geldi")
            break
        eski = 0
        for x in L:
            r = x["record"]
            try:
                t = date.fromisoformat(str(r.get("release_date") or "")[:10])
            except ValueError:
                continue
            if gun(t) < bas - 1:
                eski += 1
                continue
            if r.get("id") in gorulen:
                continue
            gorulen.add(r.get("id"))
            n += 1
            e = sayi((r.get("time_added") or {}).get("timestamp"))
            g = gun(t)
            if e:
                g2 = gun(datetime.fromtimestamp(e, TR).date())
                g = g2 if g <= g2 <= g + 2 else g
            s, b = ((x.get("metadata") or {}).get("series") or {}), bolum(r.get("chapter"))
            if b is None or not bas <= g <= bugun:
                continue
            aid = mu_al.get(sayi(s.get("series_id")))
            if not aid:                                        # kesin eşleşme yoksa ad; başka MangaUpdates serisine bağlı olana ad ile gidilmez
                ad = {tablo.get(norm(a)) for a in (r.get("title"), s.get("title")) if a} - {None}
                aid = next(iter(ad)) if len(ad) == 1 and not ad & bagli else None
            if aid:
                K.append((aid, b, g))
        if eski == len(L):
            break
    return K, n


def md_iste(q):
    for i in range(5):
        time.sleep(0 if HIZLI else 0.4)
        try:
            d = istek(MD + "?" + urllib.parse.urlencode(q))
            if not isinstance(d, dict) or not isinstance(d.get("data"), list):
                raise ValueError("biçim")
            return d
        except urllib.error.HTTPError as e:
            ad = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 404):
                break
            bekle = 60 if e.code == 429 else 5 * 2 ** i
        except (OSError, ValueError) as e:
            ad, bekle = type(e).__name__, 5 * 2 ** i
        if not HIZLI and i < 4:
            time.sleep(bekle)
    raise KaynakHatasi(f"MangaDex yanıt vermiyor ({ad})")


def md_cikis(bas, bugun, simdi, havuz, tablo):
    """MangaDex: yalnızca tarih, bölüm numarası ve seri kimliği alınır. Bir sorgu en çok 10.000 sonuç verdiği için tarih ilerletilerek taranır."""
    K, n, gorulen, onb = [], 0, set(), {}
    since, ofs = datetime.combine(SIFIR + timedelta(days=bas), datetime.min.time(), TR).astimezone(timezone.utc), 0
    for _ in range(700):
        d = md_iste([("limit", 100), ("offset", ofs), ("translatedLanguage[]", "en"), ("includeExternalUrl", 1), ("includes[]", "manga"),
                     ("order[publishAt]", "asc"), ("publishAtSince", since.strftime("%Y-%m-%dT%H:%M:%S"))])
        son = None
        for ch in d["data"]:
            a = ch.get("attributes") or {} if isinstance(ch, dict) else {}
            p = an(a.get("publishAt"))
            son = p or son
            z = an(a.get("readableAt")) or p
            if not z or ch.get("id") in gorulen:
                continue
            gorulen.add(ch.get("id"))
            n += 1
            g, b = gun(z.astimezone(TR).date()), bolum(a.get("chapter"))
            if b is None or z > simdi or not bas <= g <= bugun:
                continue
            m = next((x for x in ch.get("relationships") or [] if isinstance(x, dict) and x.get("type") == "manga"), None)
            if not m:
                continue
            if m.get("id") not in onb:
                t = m.get("attributes") or {}
                al, aid = sayi((t.get("links") or {}).get("al")), None
                if al:
                    aid = al if al in havuz else None          # kimliği var ama izlediğimiz seri değil: ada bakılmaz
                else:
                    adlar = [v for q in [t.get("title") or {}] + list(t.get("altTitles") or []) if isinstance(q, dict) for v in q.values()]
                    bul = {tablo.get(norm(v)) for v in adlar} - {None}
                    aid = next(iter(bul)) if len(bul) == 1 else None
                onb[m.get("id")] = aid
            if onb[m.get("id")]:
                K.append((onb[m.get("id")], b, g))
        ofs += len(d["data"])
        if not d["data"] or ofs >= (sayi(d.get("total")) or 0):
            return K, n
        if son and son > simdi:                                # ileri tarihli bölümler sona sıralanır
            return K, n
        if ofs + 100 > 10000:
            if not son or son <= since:
                break
            since, ofs = son, 0
    raise KaynakHatasi("MangaDex listesi beklenenden uzun")


# ---------- hesap ----------
def on_sira(B):
    """Aynı seriyi iki grup farklı yerden çevirebilir. En yeni bölümden geriye inip yalnızca günü de geriye giden bölümleri tutar:
    arkadan gelen ikinci çeviri günü bozmaz. En büyük numara yalnız kalıyorsa (yazım hatası) bir sonrakiyle denenir."""
    n, en = len(set(B.values())), {}
    for ust in sorted(B, reverse=True):
        K, g = {}, B[ust]
        for b in sorted((b for b in B if b <= ust), reverse=True):
            if B[b] <= g:
                K[b] = g = B[b]
        k = len(set(K.values()))
        if k * 4 >= n and k >= min(n, 2):
            return K
        en = K if k > len(set(en.values())) else en
    return en


def destekli(B, yay):
    """yay'dan ileri en büyük güvenilir bölüm: ya en çok 3 ileride ya da hemen altında en az iki bölüm daha çıkmış. Tek başına uzak numara sayılmaz."""
    Y = sorted((b for b in B if yay < int(b) <= yay + 15), reverse=True)     # daha büyük sıçramaya bölüm robotu karar verir
    return next((int(b) for b in Y if b - yay < 4 or sum(1 for x in Y if b - 6 <= x < b) >= 2), 0)


def eski_ceviri(ust, r, yay, sr):
    """Japon mangasında sezon numarası olmaz: çıkanlar bilinen sayının çok gerisindeyse eski bölümler yeniden çevriliyordur."""
    if r.get("fmt") != "manga":
        return False
    c = re.search(r"(\d+) cilde göre az", str((sr or {}).get("n") or ""))
    return ust < yay * 0.7 if yay else bool(c) and ust < int(c[1]) * 3


def seri_hesapla(B, yay, bugun):
    """B: {bölüm: gün}. Döner: ({"g", "s", "son", "bol", "d"}, "") ya da (None, neden girmedi)"""
    if yay:                                                    # yay_yukselt'in doğrulamadığı ileri numara (yazım hatası olabilir)
        A = {b: g for b, g in B.items() if b < yay + 1}
        B = A if len(A) >= 2 else B
    B = on_sira(B)
    T = sorted(set(B.values()))                                # aynı gün toplu gelen bölümler tek çıkış günüdür
    if len(T) < 2:
        return None, "tek"
    med = statistics.median(b - a for a, b in zip(T, T[1:]))
    s = "h" if med <= 10 else "2h" if med <= 18 else ""
    if not s:
        return None, "seyrek"
    if bugun - T[-1] > (21 if s == "h" else 35):
        return None, "durmus"
    hg = [(t + 3) % 7 for t in T]                              # 1 Ocak 1970 Perşembe
    say = Counter(hg)
    en = max(say.values())
    g = next(x for x in reversed(hg) if say[x] == en)          # eşitlikte en son çıkışın günü
    yakin = sum(1 for x in hg if min((x - g) % 7, (g - x) % 7) <= 1)
    son = max(B)
    if yay and not yay <= son < yay + 1:                       # sezonluk numara ya da doğrulanmamış sıçrama: sitedeki sayı geçerli
        son = yay
    return {"g": g, "s": s, "son": T[-1], "bol": son, "d": len(T) >= 4 and yakin < len(T) * 0.6 and sum(c for _, c in say.most_common(2)) < len(T) * 0.8}, ""


def takvim_say(t):
    G = t.get("gunler") if isinstance(t, dict) else None
    if not isinstance(G, dict) or set(G) != set("0123456"):
        return None
    if not all(isinstance(L, list) and all(isinstance(x, dict) and isinstance(x.get("id"), int) for x in L) for L in G.values()):
        return None
    return sum(map(len, G.values()))


def fren(v, eski, kimlikler, bugun):
    n, e = takvim_say(v), takvim_say(eski) or 0
    if n is None:
        return "takvim beklenen biçimde değil"
    if n < EN_AZ or n < e * 0.6:
        return f"takvimde yalnızca {n} seri var (önceki {e})"
    ids = [x["id"] for L in v["gunler"].values() for x in L]
    if len(ids) != len(set(ids)) or not set(ids) <= kimlikler:
        return "aynı seri iki kez ya da katalogda olmayan kimlik"
    if any(x.get("s") not in ("h", "2h") or not x.get("bol") or date.fromisoformat(x["son"]) > SIFIR + timedelta(days=bugun) for L in v["gunler"].values() for x in L):
        return "bozuk satır ya da ileri tarih"
    return ""


def yay_yukselt(bd, C, damga, geri=()):
    """Sitedeki yayınlanan sayıyı gerçek çıkışla günceller. Yalnızca büyür; toplamı kesinleşen (B) ve sayısı bilinmeyen seriye dokunulmaz."""
    n = 0
    for k, B in C.items():
        o = (bd.get("manga") or {}).get(str(k)) or {}
        if not o.get("yay") or o.get("dur") == "B":
            continue
        if k in GERI and k not in geri and o["yay"] == GERI[k][0]:
            o["yay"], n = GERI[k][1], n + 1
        x = destekli([float(b) for b in B], o["yay"])
        if x:
            o["yay"], n = x, n + 1
    if n:
        bd["tm"] = damga
    return n


def tara():
    simdi = datetime.fromisoformat(os.environ["ANIMELOG_SIMDI"]) if os.environ.get("ANIMELOG_SIMDI") else datetime.now(timezone.utc)
    damga, bugun = simdi.strftime("%Y-%m-%dT%H:%M:%SZ"), gun(simdi.astimezone(TR).date())
    st = oku(KAYIT) or {}
    if st.get("v") != 1:
        st = {"v": 1, "hata": 0, "kaynak": {}, "cikis": {}}
    kat = siteden("manga-v1.json", list, 3000)
    bd = oku(BOLUM) or {}
    neden, satir, L, E, yuk = "", [], {}, Counter(), 0
    if not kat:
        neden = "sitedeki manga kataloğu okunamadı"
    else:
        ek = bd.get("manga") or {}
        havuz = {r["id"]: r for r in kat if r.get("fmt") in TURLER and r.get("dur") != "FINISHED" and (ek.get(str(r["id"])) or {}).get("dur") != "B"}
        tablo = {}
        for r in kat:
            for a in {r.get("ad"), r.get("al")}:
                if len(norm(a)) >= 2:
                    tablo.setdefault(norm(a), set()).add(r["id"])
        tablo = {k: next(iter(v)) for k, v in tablo.items() if len(v) == 1 and next(iter(v)) in havuz}
        esl = {int(k): e["mu"] for k, e in ((oku(BOLUM_DURUM) or {}).get("esl") or {}).items() if "mu" in e and int(k) in havuz}
        mu_al, cift = {}, set()
        for k, m in esl.items():
            (cift.add(m) if m in mu_al else mu_al.__setitem__(m, k))
        for m in cift:                                         # iki katalog serisi aynı kayda bağlıysa hangisi olduğu bilinemez
            mu_al.pop(m)
        C, tamam = st["cikis"], 0
        for ad, is_ in (("MangaUpdates", lambda b: mu_cikis(b, bugun, mu_al, tablo, set(esl))), ("MangaDex", lambda b: md_cikis(b, bugun, simdi, havuz, tablo))):
            k = st["kaynak"].get(ad) or {}
            z = an(k.get("son"))
            bas = bugun - PENCERE if not z else max(bugun - PENCERE, gun(z.astimezone(TR).date()) - TEKRAR)
            try:
                K, n = is_(bas)
                if not n:
                    raise KaynakHatasi(f"{ad} boş yanıt verdi")
                for aid, b, g in K:
                    o = C.setdefault(str(aid), {})
                    bb = f"{b:g}" if b < 1e5 else str(b)
                    o[bb] = min(g, o.get(bb, g))
                st["kaynak"][ad] = {"son": damga, "neden": ""}
                tamam += 1
                satir.append(f"| ✅ | {ad} | son {bugun - bas} gün | {SAY(n)} çıkış, {SAY(len(K))} tanesi bizim serilerden |")
            except (KaynakHatasi, RuntimeError) as h:
                st["kaynak"][ad] = {"son": k.get("son"), "neden": str(h)[:200], "ilk": k.get("ilk") or damga if not k.get("son") else None}
                satir.append(f"| ⚠️ | {ad} | alınamadı | {h}. Son başarılı: {tarih(k.get('son'))} |")
        st["cikis"] = C = {a: B for a, B in ((a, {b: g for b, g in B.items() if g >= bugun - PENCERE}) for a, B in C.items()) if B and int(a) in havuz}
        if not tamam:
            neden = "iki kaynak da yanıt vermedi"
        else:
            yuk = yay_yukselt(bd, C, damga, st.get("geri") or ())
            seri = (oku(BOLUM_DURUM) or {}).get("seri") or {}
            for a, B in C.items():
                if eski_ceviri(max(map(float, B)), havuz[int(a)], (ek.get(a) or {}).get("yay"), seri.get(a)):
                    E["eski"] += 1
                    continue
                x, n = seri_hesapla({float(b): g for b, g in B.items()}, (ek.get(a) or {}).get("yay"), bugun)
                if x:
                    L[int(a)] = x
                else:
                    E[n] += 1
            G = {str(i): [] for i in range(7)}
            for a, x in sorted(L.items(), key=lambda p: -(havuz[p[0]].get("pop") or 0)):
                b = x["bol"]
                G[str(x["g"])].append({"id": a, "bol": int(b) if b == int(b) else b, "s": x["s"], "son": (SIFIR + timedelta(days=x["son"])).isoformat(), **({"d": 1} if x["d"] else {})})
            v = {"v": 1, "t": damga, "guncelleme": simdi.astimezone(TR).date().isoformat(), "kaynak": "MangaUpdates (mangaupdates.com), MangaDex (mangadex.org)", "gunler": G}
            eski = oku(CIKTI) or siteden("manga-takvim-v1.json", dict, 2)
            neden = fren(v, eski, set(havuz), bugun)
    if neden:
        st["hata"] = int(st.get("hata") or 0) + 1
        print(f"\n*** GÜVENLİK FRENİ: manga takvimi değişmedi ({neden}). Eski takvim duruyor. ***")
    else:
        st["hata"] = 0
        yaz(CIKTI, v)
        if yuk:
            yaz(BOLUM, bd)
        st["geri"] = sorted(GERI)                              # düzeltme bir kez uygulanır; seri gerçekten 109'a gelince geri alınmaz
    uzun = [ad for ad, k in st["kaynak"].items() if k.get("neden") and simdi - (an(k.get("son") or k.get("ilk")) or simdi) > timedelta(days=ESIK_GUN)]
    if kat:                                                    # katalog okunamadıysa toplanan çıkışlar olduğu gibi kalır
        yaz(KAYIT, {**st, "t": damga})
    elif os.path.exists(KAYIT):
        yaz(KAYIT, st)
    z = simdi.astimezone(TR)
    m = ["# Manga takvimi", "", f"**{z.day} {AY[z.month - 1]} {z.year} {z:%H:%M}** · " + (f"⚠️ Takvim değişmedi: {neden}." if neden else f"Takvimde **{SAY(len(L))}** seri var."), "",
         "| | Kaynak | Bakılan | Sonuç |", "|---|---|---|---|"] + satir
    if L and not neden:
        F = Counter(havuz[a]["fmt"] for a in L)
        m += ["", "| Gün | Seri | En popülerleri |", "|---|---|---|"] + [f"| {GUNLER[i]} | {len(G[str(i)])} | {', '.join(havuz[x['id']]['ad'][:30].replace('|', '/') for x in G[str(i)][:5])} |" for i in range(7)]
        m += ["", f"Manga {F['manga']}, manhwa {F['manhwa']}, manhua {F['manhua']} · iki haftada bir {sum(x['s'] == '2h' for x in L.values())} · düzensiz {sum(x['d'] for x in L.values())}",
              "", f"Takvime girmeyen: tek çıkışı olan {E['tek']}, seyrek çıkan {E['seyrek']}, bir süredir yeni bölümü gelmeyen {E['durmus']}, eski bölümleri yeniden çevrilen {E['eski']}.",
              "", f"Yayınlanan sayısı güncellenen seri: {yuk}."]
    if uzun:
        m += ["", f"> ⚠️ {' ve '.join(uzun)} {ESIK_GUN} günden uzun süredir alınamıyor."]
    m = "\n".join(m + ["", "Kaynaklar: MangaUpdates (mangaupdates.com), MangaDex (mangadex.org).", ""])
    os.makedirs(RAPOR, exist_ok=True)
    with open(METIN, "w", encoding="utf-8") as f:
        f.write(m)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(m)
    print(m)
    return 1 if st["hata"] >= 2 or uzun else 0                 # tek seferlik aksaklık bildirilmez


if __name__ == "__main__":
    sys.exit(tara())
