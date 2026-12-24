# -*- coding: utf-8 -*-
"""Animelog haber robotu (yalnızca GitHub'da çalışır; .github/workflows/haberler.yml çağırır).

  python3 araclar/haber_robot.py uret     haberleri çeker, denetler, veri/haberler-v1.json ve veri/durum-v1.json yazar
  python3 araclar/haber_robot.py bildir   art arda 2 başarısız turda hata verir (GitHub e-postası) ve bildirim metnini hazırlar

Kurallar: Denetimden geçmeyen dosya yazılmaz, eskisi aynen kalır. Robot yalnızca veri/ klasörüne yazar;
sitenin kataloglarını, sayfasını ve kullanıcı verisini değiştirmez, sitedeki kataloğu yalnızca okur."""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERI = os.environ.get("ANIMELOG_VERI") or os.path.join(KOK, "veri")
SITE = os.environ.get("ANIMELOG_SITE") or "https://animel0g.web.app/"
HABER, DURUM = os.path.join(VERI, "haberler-v1.json"), os.path.join(VERI, "durum-v1.json")
AD = {"anime": "Anime haberleri", "manga": "Manga haberleri"}
TUM = {**AD, "takvim": "Anime takvimi", "yaklasan": "Yaklaşan listesi"}          # son ikisini takvim_robot.py üretir
ESIK = 2                                    # art arda kaç başarısız turda bildirilir
TR = timezone(timedelta(hours=3))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def oku(yol, yoksa=None):
    try:
        with open(yol, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return yoksa


def yaz(yol, veri, **k):
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol + ".tmp", "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False, **(k or {"separators": (",", ":")}))
    os.replace(yol + ".tmp", yol)


def siteden(ad, tur, en_az):
    """Sitedeki herkese açık dosyayı okur; açılmazsa ya da beklenenden küçükse None."""
    for i in range(3):
        try:
            r = urllib.request.Request(SITE + ad, headers={"User-Agent": "Animelog-robot/1.0", "Cache-Control": "no-cache"})
            with urllib.request.urlopen(r, timeout=60) as y:
                v = json.loads(y.read().decode("utf-8-sig"))
            return v if isinstance(v, tur) and len(v) >= en_az else None
        except Exception as e:
            print(f"  ! {ad} siteden okunamadı ({type(e).__name__}), deneme {i + 1}/3")
            time.sleep(0 if os.environ.get("ANIMELOG_ARASIZ") else 5)
    return None


def uret():
    import haber_cek as h
    simdi = datetime.now(timezone.utc)
    damga = simdi.strftime("%Y-%m-%dT%H:%M:%SZ")
    d = oku(DURUM) or {}
    bol = d.get("bolumler") if isinstance(d.get("bolumler"), dict) else {}
    with tempfile.TemporaryDirectory() as is_:
        for ad, en_az in (("manga-v1.json", 3000), ("anime-db-v3.json", 2000)):
            v = siteden(ad, list, en_az)
            if v is None:
                print(f"  ! {ad} alınamadı; yeni haberler AniList'ten bağlanacak, eskiler bağlı kalacak.")
            else:
                yaz(os.path.join(is_, ad), v)
        eski = oku(HABER)
        if h.haber_freni(eski):                     # ilk çalışma ya da bozuk dosya: sitedeki yedekten başla
            eski = siteden("haberler-v1.json", dict, 3)
        if eski and not h.haber_freni(eski):
            yaz(os.path.join(is_, "haberler-v1.json"), eski)
        else:
            eski = None
        ort = {**os.environ, "ANIMELOG_ROBOT": is_, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
        try:
            kod = subprocess.run([sys.executable, os.path.join(KOK, "araclar", "haber_cek.py"), "--gorselsiz"], env=ort, timeout=1200).returncode
        except subprocess.TimeoutExpired:
            kod = 1
            print("DUR: haber betiği 20 dakikada bitmedi.")
        r, yeni = oku(os.path.join(is_, "haber-durum.json")) or {}, oku(os.path.join(is_, "haberler-v1.json"))
    neden = h.haber_freni(yeni) if kod in (0, 3) else "hiçbir haber kaynağı yanıt vermedi" if kod == 2 else "haber betiği hata verdi"
    if not neden and len(json.dumps(yeni, ensure_ascii=False)) > 300000:
        neden = "dosya beklenenden çok büyük"
    yazildi = not neden
    if yazildi:
        yaz(HABER, h.web_kopyasi(yeni))
    else:
        print(f"\n*** GÜVENLİK FRENİ: veri/haberler-v1.json değişmedi ({neden}). Eski haberler duruyor. ***")
    ozet = []
    for k in AD:
        b, x = dict(bol.get(k) or {}), r.get(k) or {}
        tamam = yazildi and bool(x.get("tamam"))
        b["son_deneme"] = damga
        if tamam:
            b.update(son_basari=damga, hata=0, adet=x.get("adet", 0), neden="")
        else:
            b.update(hata=int(b.get("hata") or 0) + 1, neden=(x.get("neden") or neden or "kaynaklar yanıt vermedi")[:200])
        bol[k] = b
        ozet.append(f"| {'✅' if tamam else '⚠️'} | {AD[k]} | {b.get('adet', '-')} | {tarih(b.get('son_basari'))} | {b['neden'] or 'sorun yok'} |")
    yaz(DURUM, {"v": 1, "t": damga, "bolumler": bol, "ceviri_bekleyen": r.get("ceviri_bekleyen", 0) if yazildi else d.get("ceviri_bekleyen", 0),
                "ust_uste": max((b["hata"] for b in bol.values()), default=0)}, indent=1)
    m = ["## Animelog haber robotu", "", f"Çalışma: {simdi.astimezone(TR):%d.%m.%Y %H:%M} (Türkiye)", "",
         "| Sonuç | Bölüm | Haber | Son başarılı tur | Not |", "|---|---|---|---|---|"] + ozet
    if yazildi and r.get("ceviri_bekleyen"):
        m.append(f"\n{r['ceviri_bekleyen']} haberin çevirisi bekliyor; sonraki turda yeniden denenecek.")
    ek = os.environ.get("GITHUB_STEP_SUMMARY")
    if ek:
        with open(ek, "a", encoding="utf-8") as f:
            f.write("\n".join(m) + "\n")
    print("\n" + "\n".join(m))
    return 0                                       # tek seferlik aksaklık görevi kırmızı yapmaz; karar "bildir" adımında


def tarih(t):
    try:
        return datetime.fromisoformat(str(t).replace("Z", "+00:00")).astimezone(TR).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return "henüz yok"


def bildir():
    """bildirim.md yazar (sorun varsa). Çıkış 1: art arda ESIK tur başarısız -> GitHub e-posta gönderir."""
    d = oku(DURUM) or {}
    bol = d.get("bolumler") or {}
    kotu = [k for k in TUM if int((bol.get(k) or {}).get("hata") or 0) >= ESIK]
    yol = os.environ.get("BILDIRIM") or "bildirim.md"
    if os.path.exists(yol):
        os.remove(yol)
    if d and not kotu:
        print("Bildirilecek sorun yok.")
        return 0
    s = [f"**{TUM[k]}** {bol[k]['hata']} turdur alınamıyor. Son başarılı tur: {tarih(bol[k].get('son_basari'))}. Neden: {bol[k].get('neden') or '-'}." for k in kotu] \
        or ["Durum dosyası okunamadı."]
    haber = not kotu or any(k in AD for k in kotu)
    s += ["", "Site eldeki son sağlam veriyi göstermeye devam ediyor.",
          "**Senin yapman gereken:** şimdilik yok, robot günde iki kez yeniden deniyor. 2 günden uzun sürerse "
          + ("bilgisayarında `araclar\\Haberleri-guncelle.bat`, ardından `Yayinla.bat` çalıştır ve " if haber else "") + "Claude'a haber ver.", "",
          "Sorun geçince bu kayıt kendiliğinden kapanır."]
    with open(yol, "w", encoding="utf-8") as f:
        f.write("\n".join(s) + "\n")
    print("\n".join(s))
    return 1


if __name__ == "__main__":
    komut = {"uret": uret, "bildir": bildir}.get(sys.argv[1] if len(sys.argv) > 1 else "")
    if not komut:
        print(__doc__)
        sys.exit(2)
    sys.exit(komut())
