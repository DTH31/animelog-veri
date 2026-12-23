# -*- coding: utf-8 -*-
"""Animelog Paket 1: bütün veri kaynaklarına buluttan erişim denemesi.

Hiçbir şey yayınlamaz, animel0g.web.app sitesine dokunmaz. Yalnızca rapor/ klasörüne yazar:
  erisim.json   ayrıntılı sonuç
  erisim.md     okunur özet
  kanallar.json doğrulanan YouTube kanal kimlikleri

Gizli değerler yalnızca ortam değişkenlerinden okunur, istek başlığında gönderilir (adrese yazılmaz) ve
hiçbir çıktıya yazılmaz; hata metinleri de yazılmadan önce temizlenir.
"""
import email.utils
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

RAPOR = os.environ.get("DENEME_RAPOR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rapor")
SUNUCU = os.environ.get("DENEME_SUNUCU") or ""          # yalnızca yerel test: bütün istekler bu adrese gider
ARA = float(os.environ.get("DENEME_ARA") or 4)          # aynı kaynağa art arda istekler arası bekleme (saniye)
TUR = int(os.environ.get("DENEME_TUR") or 3)            # her kaynağın kaç kez deneneceği
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Animelog-haberler/1.0"
UA_API = "Animelog/1.0 (+https://animel0g.web.app)"
GIZLI_AD = ("MAL_CLIENT_ID", "GEMINI_API_KEY", "GROQ_API_KEY", "YOUTUBE_API_KEY")
GIZLI = {k: (os.environ.get(k) or "").strip().strip("\"'") for k in GIZLI_AD}
KANALLAR = ["@Crunchyroll", "@NetflixAnime", "@AniplexUSA", "@KADOKAWAanime", "@TOHOanimation", "@MuseAsia", "@AniOneAsia",
            "@VIZMedia", "@ToeiAnimationOfficial"]
MODELLER = {"gemini": ["gemini-3.5-flash-lite", "gemini-3.5-flash"],
            "groq": ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"]}
TR = timezone(timedelta(hours=3))
YT = "https://www.googleapis.com/youtube/v3/"


def temiz(t):
    """Çıktıya gidecek metinden gizli değerleri siler."""
    t = str(t)
    for v in GIZLI.values():
        if len(v) >= 6:
            t = t.replace(v, "***").replace(urllib.parse.quote(v, safe=""), "***")
    return re.sub(r"\s+", " ", re.sub(r"(AIza|gsk_|AQ\.)[\w.-]{10,}", "***", t)).strip()[:180]


class _Yonlendirme(urllib.request.HTTPRedirectHandler):
    """Gizli değer taşıyan istek başka bir adrese yönlendirilirse izlenmez."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


AC, AC_GIZLI = urllib.request.build_opener(), urllib.request.build_opener(_Yonlendirme)


def al(url, baslik=None, veri=None, gizli=False, ua=UA_API):
    if SUNUCU:
        p = urllib.parse.urlsplit(url)
        url = f"{SUNUCU}/{p.netloc}{p.path}" + (f"?{p.query}" if p.query else "")
    b = {"User-Agent": ua, "Accept-Language": "en-US,en;q=0.8", **(baslik or {})}
    if veri is not None:
        veri = json.dumps(veri).encode()
        b["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=veri, headers=b)
    with (AC_GIZLI if gizli else AC).open(req, timeout=30) as r:
        return r.read()


def js(*a, **k):
    return json.loads(al(*a, **k).decode("utf-8"))


SONUC = []


def dene(grup, ad, is_, zorunlu=False, gizli=None, tur=None):
    """is_() -> (adet, not, en yeni tarih ya da None). TUR kez dener; kaç kez açıldığını yazar."""
    r = {"grup": grup, "ad": ad, "zorunlu": zorunlu, "basari": 0, "deneme": 0, "adet": 0, "not": "", "en_yeni": None, "ms": None}
    SONUC.append(r)
    if gizli and not GIZLI[gizli]:
        r["not"] = f"denenmedi: {gizli} GitHub Secrets'a eklenmemiş"
        print(f"  -  {ad}: {r['not']}")
        return None
    hata, deger = [], None
    for i in range(tur or TUR):
        if i:
            time.sleep(ARA)
        t = time.time()
        r["deneme"] += 1
        try:
            adet, not_, yeni, *ek = is_()
            if not adet:
                raise ValueError("yanıt geldi ama içi boş")
            r.update(adet=adet, en_yeni=yeni, ms=round((time.time() - t) * 1000))
            r["not"] = temiz(not_)
            r["basari"] += 1
            deger = ek[0] if ek else True
        except urllib.error.HTTPError as e:
            try:
                g = e.read(400).decode("utf-8", "replace")
            except Exception:
                g = ""
            hata.append(f"HTTP {e.code}")
            if e.code in (400, 401, 403) and gizli:
                hata[-1] += " (anahtar kabul edilmedi ya da API açık değil: " + re.sub(r"\d{9,}", "***", temiz(re.sub(r"<[^>]+>|[{}\"\n]", " ", g)))[:110] + ")"
            if e.code == 429:
                time.sleep(min(60, int(e.headers.get("Retry-After") or 5) if str(e.headers.get("Retry-After") or "5").isdigit() else 5))
        except Exception as e:
            hata.append(temiz(getattr(e, "reason", None) or e) or type(e).__name__)
    if hata:
        r["not"] = (r["not"] + " · " if r["not"] else "") + "hata: " + ", ".join(dict.fromkeys(hata))
    r["tamam"] = r["basari"] == r["deneme"]
    print(f"  {'✓' if r['tamam'] else '~' if r['basari'] else '✗'}  {ad}: {r['basari']}/{r['deneme']} · {r['adet']} kayıt · {r['not']}")
    return deger


def tarih(ts):
    return datetime.fromtimestamp(ts, TR).strftime("%d.%m.%Y %H:%M") if ts else None


def rss(url, suz=None):
    def is_():
        kok = ET.fromstring(al(url, ua=UA))
        ts, n = [], 0
        for it in kok.iter("item"):
            n += 1
            if suz and not re.search(suz, (it.findtext("title") or "") + " " + " ".join(c.text or "" for c in it.findall("category")), re.I):
                continue
            try:
                z = email.utils.parsedate_to_datetime(it.findtext("pubDate") or "")
                ts.append((z if z.tzinfo else z.replace(tzinfo=timezone.utc)).timestamp())
            except (TypeError, ValueError):
                pass
        return n, f"{len(ts)} tanesi manga ile ilgili" if suz else "", tarih(max(ts)) if ts else None
    return is_


def youtube_api():
    h = {"X-Goog-Api-Key": GIZLI["YOUTUBE_API_KEY"]}
    bul, yok = {}, []

    def kanallar():
        bul.clear()
        yok.clear()
        for k in KANALLAR:
            d = js(YT + "channels?" + urllib.parse.urlencode({"part": "snippet,contentDetails", "forHandle": k}), h, gizli=True)
            L = d.get("items") or []
            if L:
                bul[k] = {"id": L[0]["id"], "ad": L[0]["snippet"]["title"], "liste": L[0]["contentDetails"]["relatedPlaylists"]["uploads"]}
            else:
                yok.append(k)
        return len(bul), "bulunan: " + ", ".join(v["ad"] for v in bul.values()) + (" · bulunamayan adres: " + ", ".join(yok) if yok else ""), None, True

    def videolar():
        n, yeni, kapali = 0, "", []
        for v in bul.values():
            try:
                d = js(YT + "playlistItems?" + urllib.parse.urlencode({"part": "contentDetails", "playlistId": v["liste"], "maxResults": 10}), h, gizli=True)
            except urllib.error.HTTPError as e:
                if e.code != 404:                     # 404: yalnızca bu kanalın video listesi yok; başka hata bütün kaynağı ilgilendirir
                    raise
                kapali.append(v["ad"])
                continue
            for x in d.get("items") or []:
                n += 1
                yeni = max(yeni, (x.get("contentDetails") or {}).get("videoPublishedAt") or "")
        if len(kapali) > 2 or not n:
            raise ValueError("video listesi açılmayan kanallar: " + (", ".join(kapali) or "hepsi boş"))
        return n, f"{len(bul) - len(kapali)}/{len(bul)} kanalın son videoları" + (" · video listesi olmayan: " + ", ".join(kapali) if kapali else ""), tarih(datetime.fromisoformat(yeni.replace("Z", "+00:00")).timestamp()) if yeni else None

    if dene("Anime haberleri", "YouTube Data API: kanallar", kanallar, True, "YOUTUBE_API_KEY", 1):
        dene("Anime haberleri", "YouTube Data API: son videolar", videolar, True, "YOUTUBE_API_KEY", 2)
    return bul


def youtube_rss(bul):
    if not bul:
        SONUC.append({"grup": "Anime haberleri", "ad": "YouTube RSS (yedek)", "zorunlu": False, "basari": 0, "deneme": 0, "adet": 0, "en_yeni": None,
                      "ms": None, "not": "denenmedi: kanal kimlikleri YouTube API ile alınıyor", "tamam": False})
        return
    say = [0, 0]

    def is_():
        iyi, kod = 0, []
        for v in bul.values():
            say[1] += 1
            try:
                if ET.fromstring(al("https://www.youtube.com/feeds/videos.xml?channel_id=" + v["id"], ua=UA)).find("{http://www.w3.org/2005/Atom}entry") is not None:
                    iyi += 1
                    say[0] += 1
            except urllib.error.HTTPError as e:
                kod.append(str(e.code))
            except ET.ParseError:
                kod.append("bozuk yanıt")
        if not iyi:
            raise ValueError("hiçbir kanalın akışı açılmadı (" + ", ".join(dict.fromkeys(kod)) + ")")
        return iyi, f"toplam {say[1]} istekten {say[0]} tanesi açıldı" + (f"; hata kodları {', '.join(dict.fromkeys(kod))}" if kod else ""), None
    dene("Anime haberleri", "YouTube RSS (yedek)", is_)


def anilist():
    u = "https://graphql.anilist.co"

    def takvim():
        a = int(time.time())
        d = js(u, veri={"query": "query($a:Int,$b:Int){Page(perPage:50){airingSchedules(airingAt_greater:$a,airingAt_lesser:$b,sort:TIME)"
                                 "{airingAt episode media{idMal title{romaji}}}}}", "variables": {"a": a, "b": a + 7 * 86400}})
        L = d["data"]["Page"]["airingSchedules"]
        return len(L), "önümüzdeki 7 günün ilk sayfası; ilk yayın " + (tarih(L[0]["airingAt"]) if L else "-") + " (Türkiye)", None

    def durum():
        d = js(u, veri={"query": "{a:Media(idMal:21,type:ANIME){status episodes nextAiringEpisode{episode}} m:Media(id:30013,type:MANGA){status chapters}}"})["data"]
        n = (d["a"].get("nextAiringEpisode") or {}).get("episode")
        return 2, f"One Piece anime: {d['a']['status']}, toplam {d['a']['episodes'] or 'yok'}, sıradaki bölüm {n or '-'}; manga: {d['m']['status']}, toplam {d['m']['chapters'] or 'yok'}", None
    dene("Takvim", "AniList: yayın saatleri", takvim, True)
    dene("Bölüm sayıları", "AniList: durum ve toplam", durum, True)


def mal():
    h = {"X-MAL-CLIENT-ID": GIZLI["MAL_CLIENT_ID"]}

    def is_():
        a = js("https://api.myanimelist.net/v2/anime/21?fields=num_episodes,status", h, gizli=True)
        m = js("https://api.myanimelist.net/v2/manga/13?fields=num_chapters,status", h, gizli=True)
        return 2, f"One Piece anime: {a.get('status')}, toplam {a.get('num_episodes')}; manga: {m.get('status')}, toplam {m.get('num_chapters')}", None
    dene("Bölüm sayıları", "Resmî MAL API", is_, True, "MAL_CLIENT_ID")

    def jikan():
        d = js("https://api.jikan.moe/v4/anime/21")["data"]
        return 1, f"One Piece: {d.get('status')}, toplam {d.get('episodes') or 'yok'}", None
    dene("Bölüm sayıları", "Jikan (MAL yedeği)", jikan)


def manga_kaynaklari():
    def seri():
        d = js("https://api.mangaupdates.com/v1/series/55099564912")
        return 1, f"One Piece: yayınlanan son bölüm {d.get('latest_chapter')}, durum {d.get('status')}", None

    def gunluk():
        d = js("https://api.mangaupdates.com/v1/releases/days?page=1&include_metadata=true")
        L = d.get("results") or []
        return len(L), f"en yeni çıkış günü {max((str((x.get('record') or {}).get('release_date') or '') for x in L), default='-')}", None

    def dex():
        d = js("https://api.mangadex.org/chapter?limit=20&translatedLanguage[]=en&includes[]=manga&order[readableAt]=desc")
        L = d.get("data") or []
        al_ = sum(1 for c in L for r in c.get("relationships") or [] if r.get("type") == "manga" and ((r.get("attributes") or {}).get("links") or {}).get("al"))
        return len(L), f"{al_} tanesinde AniList kimliği var", None
    dene("Bölüm sayıları", "MangaUpdates: seri bilgisi", seri, True)
    dene("Takvim", "MangaUpdates: günlük çıkışlar", gunluk, True)
    dene("Takvim", "MangaDex (yedek)", dex)


def ceviri():
    def is_(url, h, saglayici, alan, liste):
        def f():
            d = js(url, h, gizli=True)
            var = {str(x.get(alan) or "").replace("models/", "") for x in d.get(liste) or []}
            yok = [m for m in MODELLER[saglayici] if m not in var]
            return len(var), "kullandığımız modellerin hepsi var" if not yok else "listede olmayan model: " + ", ".join(yok), None
        return f
    dene("Çeviri", "Gemini anahtarı", is_("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
                                        {"x-goog-api-key": GIZLI["GEMINI_API_KEY"]}, "gemini", "name", "models"), True, "GEMINI_API_KEY", 1)
    dene("Çeviri", "Groq anahtarı", is_("https://api.groq.com/openai/v1/models",
                                      {"Authorization": "Bearer " + GIZLI["GROQ_API_KEY"]}, "groq", "id", "data"), False, "GROQ_API_KEY", 1)


def rapor_yaz(bul):
    os.makedirs(RAPOR, exist_ok=True)
    simdi = datetime.now(TR).strftime("%d.%m.%Y %H:%M")
    for r in SONUC:
        r.setdefault("tamam", False)
    kapali = [r for r in SONUC if r["zorunlu"] and not r["basari"]]
    kesik = [r for r in SONUC if r["basari"] and not r["tamam"]]
    ozet = "BÜTÜN ANA KAYNAKLAR AÇILDI" if not kapali else f"{len(kapali)} ANA KAYNAK AÇILMADI"
    haber = [r for r in SONUC if r["grup"] == "Manga haberleri" and r["basari"]]
    m = [f"## Kaynak erişimi: {ozet}", "", f"Deneme zamanı: {simdi} (Türkiye). Siteye hiçbir şey yayınlanmadı.", ""]
    if kapali:
        m += ["**Açılmayan ana kaynaklar:** " + ", ".join(r["ad"] for r in kapali), ""]
    if kesik:
        m += ["**Kesintili çalışanlar:** " + ", ".join(r["ad"] for r in kesik), ""]
    m += ["**Manga haberi veren kaynak sayısı:** " + str(len(haber)), "",
          "| Sonuç | Kaynak | Açılan | Kayıt | En yeni | Not |", "|---|---|---|---|---|---|"]
    for r in SONUC:
        i = "✅" if r["tamam"] else "⚠️" if r["basari"] else "➖" if not r["deneme"] else "❌"
        m.append(f"| {i} | {r['ad']}{' (ana)' if r['zorunlu'] else ''} | {r['basari']}/{r['deneme']} | {r['adet']} | {r['en_yeni'] or '-'} | {r['not'].replace('|', '/')} |")
    metin = "\n".join(m) + "\n"
    veri = {"v": 1, "t": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ozet": ozet, "kaynaklar": SONUC}
    for ad, x in (("erisim.md", metin), ("erisim.json", json.dumps(veri, ensure_ascii=False, indent=1)),
                  ("kanallar.json", json.dumps({k: {"id": v["id"], "ad": v["ad"]} for k, v in bul.items()}, ensure_ascii=False, indent=1))):
        if any(len(g) >= 6 and g in x for g in GIZLI.values()):
            print("DUR: rapora gizli değer karışmış, hiçbir şey yazılmadı.")
            return 1
        with open(os.path.join(RAPOR, ad), "w", encoding="utf-8") as f:
            f.write(x)
    print("\n" + ozet)
    return 0


def main():
    print("Animelog kaynak erişim denemesi (hiçbir şey yayınlanmaz)\n")
    dene("Manga haberleri", "Anime News Network RSS", rss("https://www.animenewsnetwork.com/all/rss.xml?ann-edition=us", r"manga|manhwa|manhua|webtoon"), True)
    dene("Manga haberleri", "MyAnimeList Haber RSS (yedek adayı)", rss("https://myanimelist.net/rss/news.xml", r"manga|manhwa|manhua|webtoon"))
    dene("Manga haberleri", "Crunchyroll News RSS (yedek adayı)", rss("https://cr-news-api-service.prd.crunchyrollsvc.com/v1/en-US/rss", r"manga|manhwa|manhua|webtoon"))
    bul = youtube_api()
    youtube_rss(bul)
    anilist()
    mal()
    manga_kaynaklari()
    ceviri()
    return rapor_yaz(bul)


if __name__ == "__main__":
    sys.exit(main())
