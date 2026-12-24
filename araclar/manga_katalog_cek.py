# -*- coding: utf-8 -*-
"""Animelog manga kataloğu: MyAnimeList merkezli veri, eksik seriler, kapaklar, karakterler, Türkçe konular

Animelog-site\\araclar klasöründe durur ve numaralı .bat dosyalarıyla çalışır:
  0-Deneme.bat           ne değişeceğini rapora yazar; kataloğa ve public klasörüne dokunmaz
  1-Veri-cek.bat         MAL popülerlik ilk 2.400 + puan ilk 500 havuzunu kurar, eksik serileri ekler, puan / okur /
                         bölüm bilgisini günceller. Yazmadan önce sorar, yedek alır, eski seri eksilirse yazmaz.
  2-Kapak-indir.bat      yalnızca eksik ya da bozuk kapaklar (manga-kapak; Claude sürümü için)
  3-Karakter-indir.bat   yalnızca eksik yazar/çizer/karakter bilgisi ve fotoğrafları (manga-detay-v1.json, manga-karakter)
  4-Konu-cevir.bat       İngilizce konuları Türkçeye çevirir (manga-konular-v1.json)
  Manga-takvim.bat       haftalık manga takvimi (manga-takvim-v1.json)

Kaynaklar: puan, okur sayısı, bölüm ve durum resmi MAL API v2'den (yanıt vermezse Jikan); kapak, konu, karakter ve
MAL kimliği eşlemesi AniList'ten; AniList'te olmayan yeni serilerin kapağı ve konusu MAL'den.
MAL Client ID yalnızca bu klasördeki mal_client_id.txt dosyasında durur; public klasörüne hiçbir adımda kopyalanmaz.

Çeviri önce Google Gemini 3.5, o durursa Groq ile yapılır (yalnızca Python'un kendi kütüphaneleri, ek kurulum yok):
  * Anahtarlar: Gemini için GEMINI_API_KEY ya da gemini_key.txt, Groq için GROQ_API_KEY ya da groq_key.txt.
    Yoksa betik başta bir kez sorar ve istersen kaydeder. Anahtarlar yalnızca bu bilgisayarda kalır;
    hiçbir adım bunları public klasörüne kopyalamaz.
  * Gemini: POST .../v1beta/interactions, anahtar yalnızca x-goog-api-key başlığında. Groq: POST
    https://api.groq.com/openai/v1/chat/completions, anahtar yalnızca Authorization başlığında.
  * Model sırası en üstteki MODEL_ZINCIRI listesinde. Bir model 3 denemede yanıt vermezse (503/429/500/504/zaman
    aşımı) ya da günlük sınırı dolarsa bu çalışmada kapatılır ve sıradakine geçilir. Ortam değişkenleri
    GEMINI_MODELLER ve GROQ_MODELLER (virgülle ayrılmış) iki bölümü ayrı ayrı değiştirir.
  * Gemini 10'lu paketler (4.5 sn ara), Groq 8'li paketler (22 sn ara, dakikalık sınıra takılmamak için) gönderir.
    Her paketten sonra manga-konular-v1.json ve manga-gemini-durum.json güvenle (geçici dosya + yeniden adlandırma)
    yazılır. Kapatırsan ya da internet koparsa yeniden çalıştır: yalnızca çevrilmemiş seriler gönderilir.
  * Çevrilemeyen seriler eski (temizlenmiş) metinleriyle kalır ve ceviri-hata.log dosyasına yazılır.
"""
import getpass
import hashlib
import html
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- çeviri ayarları (buradan değiştirilebilir)
# Sıralı model zinciri: önce ilki denenir; durursa sıradakine geçilir. Gemini bölümü bitince Groq'a geçilir.
MODEL_ZINCIRI = [
    ("gemini", "gemini-3.5-flash-lite"),
    ("gemini", "gemini-3.5-flash"),
    ("groq", "qwen/qwen3.8-27b"),
    ("groq", "openai/gpt-oss-120b"),
    ("groq", "openai/gpt-oss-20b"),
]
MODEL_DENEME = 3                                                       # her modelde en fazla deneme sayısı
DENEME_BEKLE = [10, 20]                                                # aynı modelde denemeler arası bekleme (saniye)
GROQ_BEKLE = [15, 30, 60]                                              # Groq dakikalık 429'da Retry-After yoksa
ZAMAN_ASIMI = 90                                                       # Gemini isteğinin kesin süre sınırı (saniye)
GROQ_ZAMAN = 60                                                        # Groq isteğinin kesin süre sınırı (saniye)
GEMINI_PAKET = int(os.environ.get("ANIMELOG_GEMINI_PAKET") or 10)      # Gemini'ye bir istekte giden seri sayısı
GEMINI_ARA = float(os.environ.get("ANIMELOG_GEMINI_ARA") or 4.5)       # Gemini paketleri arası bekleme (saniye)
GROQ_PAKET = int(os.environ.get("ANIMELOG_GROQ_PAKET") or 8)           # Groq'a bir istekte giden seri sayısı
GROQ_ARA = float(os.environ.get("ANIMELOG_GROQ_ARA") or 22)            # Groq paketleri arası bekleme (8.000 TPM için)
GROQ_URL = os.environ.get("GROQ_URL") or "https://api.groq.com/openai/v1/chat/completions"


def _zincir():
    """Ortam değişkeni verilmişse o sağlayıcının modellerini değiştirir (Gemini önce, Groq sonra)."""
    bolum = {"gemini": [m for p, m in MODEL_ZINCIRI if p == "gemini"], "groq": [m for p, m in MODEL_ZINCIRI if p == "groq"]}
    degisti = False
    for sag, env, tek in (("gemini", "GEMINI_MODELLER", "GEMINI_MODEL"), ("groq", "GROQ_MODELLER", "GROQ_MODEL")):
        liste = [m.strip() for m in (os.environ.get(env) or "").split(",") if m.strip()]
        t = (os.environ.get(tek) or "").strip()
        if not liste and t:
            liste = [t] + [m for m in bolum[sag] if m != t]
        if liste:
            bolum[sag], degisti = list(dict.fromkeys(liste)), True
    if not degisti:
        return list(MODEL_ZINCIRI)
    return [("gemini", m) for m in bolum["gemini"]] + [("groq", m) for m in bolum["groq"]]


MODEL_ZINCIRI = _zincir()
GEMINI_MODELLER = [m for s_, m in MODEL_ZINCIRI if s_ == "gemini"]
# Google AI Studio'nun verdiği Interactions uç noktası. Eski generateContent adresi de çalışır:
#   https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent
GEMINI_URL = os.environ.get("GEMINI_URL") or os.environ.get("ANIMELOG_GEMINI_URL") or \
    "https://generativelanguage.googleapis.com/v1beta/interactions"

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "manga-katalog-onbellek")
OUT = os.path.join(HERE, "manga-v1.json")
OUT_K = os.path.join(HERE, "manga-konular-v1.json")
EN_K = os.path.join(HERE, "manga-konular-en.json")          # AniList'in İngilizce asılları (yeniden çeviri için saklanır)
CEV = os.path.join(HERE, "manga-ceviri-onbellek.json")      # eski sürümün (Google Çeviri) çevirileri; yalnızca okunur
DURUM = os.path.join(HERE, "manga-gemini-durum.json")       # Gemini ile çevrilenler (kaldığı yerden devam)
HATA_LOG = os.path.join(HERE, "ceviri-hata.log")
ANAHTAR_DOSYA = os.path.join(HERE, "gemini_key.txt")
GROQ_ANAHTAR_DOSYA = os.path.join(HERE, "groq_key.txt")
KAPAK = os.path.join(HERE, "manga-kapak")
DETAY = os.path.join(HERE, "manga-detay-v1.json")        # yazar/çizer, orijinal ad, karakterler (--detay)
DETAY_IMG = "https://s4.anilist.co/file/anilistcdn/character/medium/"   # karakter resimlerinin ortak ön eki
DETAY_PAKET = 25                                           # bir istekte ayrıntısı çekilen seri sayısı
URL = os.environ.get("ANIMELOG_ANILIST_URL") or "https://graphql.anilist.co"
ARA = float(os.environ.get("ANIMELOG_ARA") or 2.2)          # AniList istekleri arası en az bekleme (saniye)
EN_UZUN = 900         # site için İngilizce yedek metin bu uzunlukta kesilir
G_UZUN = 2500         # Gemini'ye gönderilen İngilizce metnin en fazla uzunluğu

TUR = {"Action": "a", "Adventure": "m", "Comedy": "k", "Drama": "d", "Fantasy": "f", "Romance": "r",
       "Sci-Fi": "b", "Slice of Life": "g", "Sports": "s", "Supernatural": "o", "Mystery": "z",
       "Thriller": "t", "Horror": "h", "Ecchi": "e", "Psychological": "p", "Music": "u",
       "Mecha": "M", "Mahou Shoujo": "L"}
ETIKET = {"Isekai": "i", "School": "O", "Military": "A", "Historical": "T", "Martial Arts": "D",
          "Super Power": "S", "Time Manipulation": "Z", "Female Harem": "H", "Male Harem": "H",
          "Mixed Gender Harem": "H", "Idol": "I", "Vampire": "V", "Survival": "Y", "Parody": "P",
          "Detective": "N", "Space": "U", "Reincarnation": "R", "Dystopian": "X", "Video Games": "G",
          "Food": "y", "Workplace": "W", "Gore": "K", "Mythology": "B", "Crime": "C", "Samurai": "Q",
          "Shounen": "1", "Seinen": "2", "Shoujo": "3", "Josei": "4", "Kids": "5"}
DUR = {"RELEASING": "RELEASING", "FINISHED": "FINISHED", "HIATUS": "HIATUS", "CANCELLED": "FINISHED"}

# Büyük harfle yazıldığında hiç çevrilmeyen anime / manga terimleri (küçük harfle yazılmışsa normal kelime gibi çevrilir)
KORUNAN = ["Shounen", "Shonen", "Seinen", "Shoujo", "Shojo", "Josei", "Hunter", "Jujutsu", "Stand", "Gate",
           "Guild", "Murim", "Cultivation", "Cultivator", "Isekai", "Manhwa", "Manhua", "Nen", "Haki",
           "Quirk", "Shinigami", "Yokai", "Youkai", "Ayakashi", "Jutsu", "Chakra", "Dao", "Qi", "Wuxia",
           "Xianxia", "Ki", "Dantian", "Hokage", "Ninja", "Samurai", "Shogun", "Oni", "Kami", "Senpai",
           "Sensei", "Otaku", "Mangaka", "Webtoon", "Esper", "Awakener", "Regressor"]
# Cümle ortasında büyük harfle yazılsa da Türkçeye çevrilmesi gereken sıradan kelimeler (maskelenmez)
SIRADAN = set("""I I'm I'll I've I'd A An The And But Or Nor So Yet For If When While After Before Since Until As At By In On Of
To From With Without Into Onto Over Under This That These Those There Here His Her Their Its Our Your My He She It They We You
Who Whom Whose What Which Why How Where One Two Three Four Five Six Seven Eight Nine Ten First Second Third Last Next Now Then
Mr Mrs Ms Miss Dr Sir Lady Lord King Queen Prince Princess Emperor Empress Empire Kingdom Duke Duchess Count Countess Baron
Knight Knights Saint Hero Heroes Demon Demons Devil Devils Dragon Dragons God Gods Goddess Heaven Hell Angel Angels Spirit Spirits
Witch Witches Wizard Wizards Mage Mages Magic Elf Elves Black White Red Blue Green Gold Golden Silver Dark Light's World War Wars
Moon Sun Star Stars Earth Sky Sea Ocean Island Mountain Forest River City Town Village Tower Castle Palace Academy School High
Middle University College Club Council Order Church Temple Sect Clan Family House Company Agency Police Army Navy Military Unit
Squad Team Group Guard Guards Brand Sword Swordsman Blade Shadow Shadows Monster Monsters Beast Beasts Human Humans North South
East West Japan Japanese Korea Korean China Chinese Taiwan English America American Europe European France French Germany German
Britain British Russia Russian Italy Italian Spain Spanish India Indian Christmas Halloween Valentine Valentine's Monday Tuesday
Wednesday Thursday Friday Saturday Sunday January February March April May June July August September October November December
Spring Summer Autumn Fall Winter New Old Great Grand Holy Sacred Eternal Ancient Royal Imperial Supreme Celestial Divine Immortal
Immortals Martial Arts Art Research Occult Student Students Council President Vice Captain General Commander Master Masters Lady's
Little Big Young Elder Mister Madam Doctor Professor Teacher Detective Officer Agent Hunter's E-rank S-rank A-rank B-rank C-rank D-rank
Rank Level Levels System Dungeon Dungeons Tournament Festival Season Chapter Volume Part Book Story Arc Volume Edition OK TV""".split())
CUMLE_SONU = re.compile(r"[.!?…:;\"“”'’()\[\]—–-]\s*$")



_KURU = [False]                                # deneme modu: True iken yalnızca indirme önbelleği yazılabilir


class KuruHata(Exception):
    pass


def yaz(yol, veri):
    if _KURU[0] and os.path.abspath(yol) != os.path.abspath(MAL_ONB):
        raise KuruHata(f"deneme modunda yazma engellendi: {os.path.basename(yol)}")
    tmp = yol + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, yol)


def oku(yol, varsayilan):
    try:
        with open(yol, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return varsayilan


# ---------------------------------------------------------------- AniList kaydı -> katalog satırı

def donustur(m, fmt, mal_dur=""):
    dur = DUR.get(m.get("status")) or (mal_dur if mal_dur in ("RELEASING", "FINISHED", "HIATUS") else None)
    if not dur:                # iki kaynakta da henüz yayımlanmamış
        return None
    ti = m.get("title") or {}
    ad = (ti.get("english") or ti.get("romaji") or "").strip()
    if not ad:
        return None
    al = (ti.get("romaji") or "").strip()
    sc = m.get("averageScore") or m.get("meanScore")
    harf = "".join(dict.fromkeys(TUR[g] for g in (m.get("genres") or []) if g in TUR))
    for t in m.get("tags") or []:
        h = ETIKET.get(t.get("name"))
        if h and (t.get("rank") or 0) >= 60 and not t.get("isMediaSpoiler") and h not in harf:
            harf += h
    # AniList'te "large" alanı yaklaşık 230 px genişliğindeki kapaktır (adresinde /cover/medium/ yazar)
    img = ((m.get("coverImage") or {}).get("large") or "").strip()
    r = {"id": m["id"], "ad": ad[:200], "fmt": fmt, "yil": (m.get("startDate") or {}).get("year"),
         "bol": m.get("chapters") or None, "cilt": m.get("volumes") or None, "dur": dur,
         "puan": round(sc / 10, 1) if sc else None, "pop": m.get("popularity") or 0, "tur": harf,
         "img": img if img.startswith("https://") else ""}
    if al and al.lower() != ad.lower():
        r["al"] = al[:200]
    return r


def onbellek_adlari():
    """Önbellekteki AniList sayfalarından her serinin bütün adları (İngilizce, romaji, diğer adlar)."""
    adlar = {}
    if not os.path.isdir(CACHE):
        return adlar
    for ad in os.listdir(CACHE):
        if not ad.endswith(".json"):
            continue
        for m in (oku(os.path.join(CACHE, ad), {}) or {}).get("media") or []:
            ti = m.get("title") or {}
            L = [ti.get("english"), ti.get("romaji")] + list(m.get("synonyms") or [])
            adlar[str(m.get("id"))] = [x.strip() for x in L if isinstance(x, str) and x.strip()]
    return adlar


# ---------------------------------------------------------------- konu temizliği

NOT_BAS = re.compile(r"(?:^|\n)[ \t]*[*_~#>\-•]*[ \t]*(?:notes?|author'?s?\s+notes?|editor'?s?\s+notes?|"
                     r"translator'?s?\s+notes?|additional\s+info(?:rmation)?|trivia|awards?)[ \t]*[*_~]*[ \t]*[:：]", re.I)
KAYNAK = re.compile(r"\(\s*(?:source|from|via|written by|description from|synopsis from)\s*:?[^)]*\)|"
                    r"\[\s*(?:source|written by|from|via)\s*:?[^\]]*\]|"
                    r"(?:^|\n)[ \t]*[~\-–—]*[ \t]*(?:source|written by|description from)\s*:[^\n]*", re.I)
ODUL = re.compile(r"^(?:nominated|winner|won\b|recipient|ranked|awarded|received|it won|the (?:manga|series) won|"
                  r"included in|placed|selected)", re.I)
YAYIN = re.compile(r"^(?:chapters?\b|ch\.|volumes?\b|vol\.|serialized|serialised|published|originally published|"
                   r"the (?:manga|series|webtoon|manhwa|manhua|story) (?:was|is|has been|began|started) (?:serialized|serialised|published|released|licensed|adapted)|"
                   r"(?:it|this (?:manga|series|work|title)) (?:was|is|has been) (?:serialized|serialised|published|licensed)|"
                   r"also (?:published|serialized)|includes?\b|contains?\b|this (?:volume|edition) (?:includes|contains)|"
                   r"(?:an? )?(?:prequel|sequel|side story|spin-?off|one-?shot)\b|licensed|english (?:version|release|translation)|"
                   r"the (?:english|official) (?:version|release|translation)|translated|(?:the )?first \d+ chapters|"
                   r"(?:the )?(?:raw|webtoon|official) (?:chapters|version)|season \d+ (?:started|began|ended)|"
                   r"(?:the series|it) (?:resumed|moved|went on hiatus|ended)|hiatus\b)", re.I)


def konu_temizle(t, kes=EN_UZUN):
    """HTML'i ve hikâyeyle ilgisiz notları (ödüller, yayın tarihçesi, kaynak) ayıklar; paragrafları korur."""
    if not isinstance(t, str) or not t.strip():
        return ""
    t = t.replace("\r", "")
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p\s*>|<p\b[^>]*>", "\n\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\u00a0", " ")
    m = NOT_BAS.search(t)
    if m and t[:m.start()].strip():    # "Notes:" ve sonrası tamamen gider
        t = t[:m.start()]
    t = re.sub(r"[ \t]*>?[ \t]*\(?notes?[ \t]*:[ \t]*(?:includes?|contains?|chapters?|volumes?|vol\.|ch\.)[^\n]*", "", t, flags=re.I)
    t = KAYNAK.sub("", t)
    paras, ilk = [], True
    for p in re.split(r"\n\s*\n", t):
        satirlar = []
        for s in p.split("\n"):
            s2 = s.strip()
            if not s2:
                continue
            yalin = re.sub(r"^[\-–—•*~>\s]+", "", s2)
            if not ilk or satirlar:     # ilk paragrafın ilk satırı her zaman hikâyedir
                if ODUL.match(yalin) or (YAYIN.match(yalin) and len(yalin) < 400) or re.match(r"^[\-•*]\s", s2):
                    continue
            satirlar.append(s2)
        if satirlar:
            paras.append(" ".join(satirlar) if all(not re.match(r"^[\-•*]", x) for x in satirlar) else "\n".join(satirlar))
            ilk = False
    t = "\n\n".join(paras)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r" +([,.;:!?…])", r"\1", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    if kes and len(t) > kes:
        t = t[:kes].rsplit(" ", 1)[0].rstrip(",;:—–- ") + "…"
    return t


# ---------------------------------------------------------------- özel ad koruması

def maske_listesi(metin, adlar):
    """Metinde geçen ve çevrilmemesi gereken adlar/terimler (uzundan kısaya)."""
    bul = set()
    for a in adlar or []:
        if len(a) >= 2 and a in metin:
            bul.add(a)
    for k in KORUNAN:
        if re.search(r"(?<![\w'’])" + re.escape(k) + r"(?:s|es)?(?![\w])", metin):
            bul.add(k)
    # cümle ortasında büyük harfle başlayan kelimeler (karakter, yer, kurum adları); cümle başındakiler
    # yalnızca başka bir yerde cümle ortasında da geçiyorsa ya da iyelik ekiyle ("Denji's") kullanılmışsa
    kelime = re.compile(r"[A-Z][a-zA-Z\u00C0-\u024F]*(?:[-'’][A-Za-z\u00C0-\u024F]+)*")
    orta, gecen = set(), []
    for m in kelime.finditer(metin):
        w = m.group(0)
        once = metin[:m.start()]
        bas = not once.strip() or bool(CUMLE_SONU.search(once)) or once.endswith("\n")
        iyelik = bool(re.search(r"['’]s$", w))
        yalin = re.sub(r"['’]s$", "", w)
        if yalin.endswith("s") and yalin[:-1] in orta:
            yalin = yalin[:-1]
        gecen.append((m.start(), m.end(), yalin))
        if yalin in SIRADAN or w in SIRADAN or len(yalin) < 2:
            continue
        if not bas or iyelik:
            orta.add(yalin)
    for _, _, y in gecen:
        if y in orta:
            bul.add(y)
        elif y.endswith("s") and y[:-1] in orta:
            bul.add(y[:-1])
    # bitişik adları birleştir (Sung Jinwoo, Yuji Itadori)
    grup = []
    for i, (b, e, y) in enumerate(gecen):
        if grup and metin[grup[-1][1]:b] == " ":
            grup.append((b, e, y))
        else:
            _birlestir(grup, bul)
            grup = [(b, e, y)]
    _birlestir(grup, bul)
    bul = {x for x in bul if not (x.endswith("s") and x[:-1] in bul)}
    return sorted(bul, key=lambda x: (-len(x), x))


FONK = set("I A An The And But Or Nor So Yet For If When While After Before Since Until As At By In On Of To From With "
           "Without Into Onto Over Under This That These Those There Here His Her Their Its Our Your My He She It They We "
           "You Who What Which Why How Where Although Though Even Every Each Now Then One Day".split())
KOR = set(KORUNAN)


def _birlestir(grup, bul):
    # adlar yan yana ise tek ad (Yuji Itadori); korunan terim içeren büyük harfli kalıp da tek parça (Devil Hunter)
    sozcuk = [x[2] for x in grup]
    i = 0
    while i < len(sozcuk):
        j = i
        while j < len(sozcuk) and sozcuk[j] in bul:
            j += 1
        if j - i > 1:
            bul.add(" ".join(sozcuk[i:j]))
        i = max(j, i + 1)
    for k, w in enumerate(sozcuk):
        if w in KOR:
            a = k
            while a > 0 and sozcuk[a - 1] not in FONK:
                a -= 1
            b = k + 1
            while b < len(sozcuk) and sozcuk[b] not in FONK:
                b += 1
            if b - a > 1:
                bul.add(" ".join(sozcuk[a:b]))




def turkce_son(t):
    t = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", t)
    t = t.replace("...", "…").replace(" …", "…")
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r" +([,.;:!?…])", r"\1", t)
    t = re.sub(r"([,;:])(?=[^\s\d\n\"”’'»)\]])", r"\1 ", t)
    t = re.sub(r"['’]{2,}", "'", t)
    t = re.sub(r"\s*\n\s*\n\s*", "\n\n", t)
    t = re.sub(r"\(\s+", "(", t)
    t = re.sub(r"\s+\)", ")", t)
    return t.strip()




# ---------------------------------------------------------------- Gemini ile çeviri

SISTEM = """Sen manga, manhwa ve manhua konularını Türkçeye çeviren deneyimli bir çevirmensin.
Sana bir JSON nesnesi verilecek: her anahtar bir AniList kimliği, değeri {"ad": seri adı, "metin": İngilizce konu}.
Yanıt olarak YALNIZCA şu biçimde bir JSON nesnesi döndür: {"<kimlik>": "<Türkçe konu>", ...}
Girdideki her kimlik yanıtta aynen bulunmalı; kimlik ekleme ya da atlama.

Çeviri kuralları:
1. İngilizce özeti akıcı, doğal ve anlaşılır Türkçeye çevir. Kelime kelime, robotik çeviri yapma; anlamı koru.
2. Hikâyeyle ilgisi olmayan bütün meta bilgileri tamamen çıkar: "Notes:", "Note:" ve sonrası, ödül listeleri
   ("Nominated for...", "Winner of..."), dergi ve bölüm tarihçesi ("Chapters 1-97 were released...", "Serialized in..."),
   "(Source: ...)", "[Written by ...]", HTML etiketleri. Yalnızca eserin konusunu bırak.
3. Özel adları ve terimleri ASLA bozma. Karakter adları (Denji, Pochita, Guts, Power, Light, Sung Jinwoo...), seri
   başlıkları, yer, lonca ve kurum adları metinde nasıl yazılıyorsa öyle kalır. Yerleşik anime/manga terimlerini
   (Shounen, Seinen, Hunter, Gate, Guild, Murim, Jujutsu, Stand, Nen, Chakra...) aynen ya da oturmuş Türkçe
   karşılığıyla koru; saçma sözlük çevirisi yapma. Türkçe eki kesme işaretiyle ekle: Denji'nin, Guts'a.
4. Orijinalde olmayan bilgi ya da yorum ekleme. Her seri için net, 1-2 paragraflık temiz bir konu yaz.
   Paragraf ayırmak için "\\n\\n" kullan. Başlık, tırnak ya da açıklama ekleme."""

# Yalnızca eski generateContent adresinde gönderilir; Interactions API BLOCK_NONE değerini kabul etmiyor.
GUVENLIK = [{"category": c, "threshold": "BLOCK_NONE"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]


class AnahtarHatasi(Exception):
    def __init__(self, mesaj, saglayici="gemini"):
        super().__init__(mesaj)
        self.saglayici = saglayici


class KotaDoldu(Exception):
    pass


class GeminiHatasi(Exception):
    pass


ANAHTAR_BILGI = {
    "gemini": ("GEMINI_API_KEY", ANAHTAR_DOSYA, "gemini_key.txt", "Gemini",
               "Anahtarı Google AI Studio'dan (https://aistudio.google.com/apikey) alabilirsin."),
    "groq": ("GROQ_API_KEY", GROQ_ANAHTAR_DOSYA, "groq_key.txt", "Groq",
             "Anahtarı Groq konsolundan (https://console.groq.com/keys) alabilirsin."),
}


def anahtar_al(saglayici="gemini", sor=True, istem=None):
    """Ortam değişkeni, yoksa ..._key.txt, yoksa (izin varsa) kullanıcıya gizli sorar. (anahtar, kaynak)"""
    env, dosya, dosya_ad, ad, nereden_al = ANAHTAR_BILGI[saglayici]
    k = (os.environ.get(env) or "").strip()
    if k:
        return k, f"{env} ortam değişkeni"
    try:
        with open(dosya, encoding="utf-8-sig") as f:
            k = f.read().strip()
        if k:
            return k, dosya_ad
    except OSError:
        pass
    if not sor or not sys.stdin or not sys.stdin.isatty():
        return None, None
    print(f"\n{ad} API anahtarı bulunamadı ({env} yok, {dosya_ad} yok). {nereden_al}")
    try:
        k = getpass.getpass((istem or f"{ad} anahtarını yapıştırıp Enter'a bas (boş bırakırsan {ad} atlanır)") +
                            " (yazdığın görünmez): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None, None
    if not k:
        return None, None
    try:
        c = input(f"Anahtar bu klasöre {dosya_ad} olarak kaydedilsin mi? Bir dahakine sorulmaz. (E/h): ").strip().lower()
    except EOFError:
        c = "h"
    if c in ("", "e", "evet", "y", "yes"):
        with open(dosya, "w", encoding="utf-8") as f:
            f.write(k + "\n")
        print(f"Kaydedildi: {dosya_ad} (bu dosyayı kimseyle paylaşma; web sitesine kopyalanmaz).")
    return k, "elle girildi"


ETKILESIM = "/interactions" in GEMINI_URL      # Interactions API mi, eski generateContent mi
_EK = [2]          # ek ayar düzeyi: 2 sıcaklık + JSON yanıt biçimi, 1 yalnızca sıcaklık, 0 yalnızca model + input
# Gemini "responseFormat must be set when responseMimeType is set" dediği için JSON yanıtta biçim de gönderilir.
# Alanın tam biçimi tahmin: kabul edilmezse betik bir alt düzeye iner.
YANIT_BICIMI = {"type": "object", "additionalProperties": {"type": "string"}}
_DUSUN_RED = set()                            # düşünme ayarını kabul etmeyen modeller (yalnızca generateContent)
_KAPALI = set()                               # bu çalışmada kapatılan (sağlayıcı, model) çiftleri
_SAG_KAPALI = set()                           # anahtarı reddedilen sağlayıcılar
_ANAHTAR = {}                                 # sağlayıcı -> anahtar (yalnızca bellekte)
_SAGLAYICI = ["oto"]                          # oto | gemini | groq
_GROQ_RED = {}                                # model -> Groq'un reddettiği isteğe bağlı alanlar


def _istem(paket):
    return (SISTEM + "\n\nYanıtın yalnızca geçerli bir JSON nesnesi olsun; kod bloğu, açıklama ya da başka metin ekleme."
            "\n\nÇevrilecek paket (JSON):\n" + json.dumps(paket, ensure_ascii=False))


def _govde(paket, model):
    if ETKILESIM:
        g = {"model": model, "input": _istem(paket)}
        if _EK[0] >= 1:                                  # safety_settings gönderilmez (BLOCK_NONE reddediliyor)
            g["generation_config"] = {"temperature": 0.2}
        if _EK[0] >= 2:
            g["response_mime_type"] = "application/json"
            g["response_format"] = YANIT_BICIMI
        return g
    gc = {"temperature": 0.2, "responseMimeType": "application/json"}
    if "2.5-flash" in model and model not in _DUSUN_RED:
        gc["thinkingConfig"] = {"thinkingBudget": 0}     # 2.5 Flash'ta düşünmeyi kapatır: daha hızlı, daha ucuz
    return {"systemInstruction": {"parts": [{"text": SISTEM}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(paket, ensure_ascii=False)}]}],
            "generationConfig": gc, "safetySettings": GUVENLIK}


def _metinleri_topla(x, out):
    """Yanıtın içinden düşünce olmayan bütün metin parçalarını sırayla toplar."""
    if isinstance(x, dict):
        tur = str(x.get("type") or "").lower()
        if (x.get("thought") is True or tur.startswith("thought") or tur in ("reasoning", "function_call")
                or "user" in tur or tur.endswith("input") or "tool" in tur or x.get("role") == "user"):
            return
        for anah in ("text", "output_text", "content", "output"):
            if isinstance(x.get(anah), str):
                out.append(x[anah])
                return
        for anah, v in x.items():                        # steps, outputs, content, parts, candidates… hepsi
            if anah not in ("signature", "usage", "usageMetadata", "id", "summary") and isinstance(v, (dict, list)):
                _metinleri_topla(v, out)
    elif isinstance(x, list):
        for y in x:
            _metinleri_topla(y, out)


def _sema(d):
    """Beklenmedik yanıtın kısa şeması (anahtar adları ve tipleri; metin içeriği yok)."""
    def ozet(x, derin=0):
        if isinstance(x, dict):
            if derin > 2:
                return "{…}"
            return "{" + ", ".join(f"{k}: {ozet(v, derin + 1)}" for k, v in list(x.items())[:8]) + "}"
        if isinstance(x, list):
            if derin == 1 and x and all(isinstance(y, dict) for y in x):    # steps gibi üst düzey dizilerin hepsi
                return f"[{len(x)} öğe: " + ", ".join(
                    "{type: " + repr(str(y.get("type"))) + ", alanlar: " + "/".join(list(y)[:10]) + "}" for y in x[:12]) + "]"
            return f"[{len(x)} öğe" + (": " + ozet(x[0], derin + 1) if x else "") + "]"
        if isinstance(x, str):
            return repr(x[:40]) if derin and len(x) < 40 else "metin"
        return type(x).__name__
    return ozet(d)[:900]


def yanit_metni(d):
    """Interactions (steps / outputs) ya da generateContent (candidates) yanıtından metni çıkarır. Yoksa None."""
    if not isinstance(d, dict):
        return None
    if (d.get("promptFeedback") or {}).get("blockReason"):
        return None
    parca = []
    for anah in ("steps", "outputs", "output", "candidates"):
        if anah in d:
            _metinleri_topla(d[anah], parca)
            if parca:
                break
    if not parca and isinstance(d.get("output_text"), str):
        parca = [d["output_text"]]
    metin = "".join(parca).strip()
    return metin or None


def json_ayikla(metin):
    metin = re.sub(r"^\s*```(?:json|JSON)?\s*", "", metin.strip())
    metin = re.sub(r"\s*```\s*$", "", metin)
    try:
        return json.loads(metin)
    except ValueError:
        m = re.search(r"\{.*\}", metin, re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except ValueError:
            return None


_YOK_RE = re.compile(r"no longer available|not found|NOT_FOUND|does not exist|is not available|decommissioned|model_not_found", re.I)
_GUNLUK_RE = re.compile(r"per ?day|PerDay|daily|\bRPD\b|\bTPD\b|günlük", re.I)


class _ModelDustu(Exception):
    """Bu model bu çalışmada kullanılamıyor (404 / artık yok / günlük sınır)."""


class _SaglayiciKapandi(Exception):
    """Sağlayıcı anahtarı reddetti (401 / 403)."""


class SaglayiciDegisti(Exception):
    """Etkin sağlayıcının bütün modelleri durdu; paket kuyruğa geri konup diğer sağlayıcıyla devam edilir."""
    def __init__(self, eski, yeni):
        super().__init__(f"{eski} → {yeni}")
        self.eski, self.yeni = eski, yeni
        self.kismi = ({}, {}, {})


class _GeciciHata(Exception):
    def __init__(self, kod, mesaj, bekle=None):
        super().__init__(mesaj)
        self.kod = kod
        self.bekle = bekle


def _post(req, sure):
    """İsteği ayrı bir iş parçacığında yapar; sure saniyede bitmezse kesin olarak TimeoutError verir
    (urlopen'ın kendi zaman aşımı yalnızca tek tek okumaları sınırlar, yavaş akan yanıtı kesmez)."""
    kutu = {}

    def is_():
        try:
            with urllib.request.urlopen(req, timeout=sure) as r:
                kutu["ham"] = r.read().decode("utf-8", "replace")
        except BaseException as e:            # ana iş parçacığında yeniden fırlatılır
            kutu["hata"] = e

    t = threading.Thread(target=is_, daemon=True)
    t.start()
    t.join(sure)
    if t.is_alive():
        raise TimeoutError(f"{sure:g} sn içinde yanıt gelmedi")
    if "hata" in kutu:
        raise kutu["hata"]
    return kutu["ham"]


def _hata_mesaji(e, anahtar):
    try:
        ayr = e.read().decode("utf-8", "replace")
    except Exception:
        ayr = ""
    try:
        j = json.loads(ayr).get("error", {})
        mesaj = (j.get("message", "") if isinstance(j, dict) else str(j)) or ayr
        kod = j.get("code", "") if isinstance(j, dict) else ""
        uretilen = j.get("failed_generation") if isinstance(j, dict) else None
    except (ValueError, AttributeError):
        mesaj, kod, uretilen = ayr, "", None
    return mesaj.replace(anahtar, "***")[:300], str(kod or ""), uretilen


def _ag_hatasi(e, sure):
    if isinstance(e, TimeoutError):
        return _GeciciHata("zaman aşımı", str(e))
    r = getattr(e, "reason", e)
    if isinstance(r, TimeoutError):
        return _GeciciHata("zaman aşımı", f"{sure:g} sn içinde yanıt gelmedi")
    return _GeciciHata("bağlantı", str(r))


def _gemini_tek(anahtar, paket, model):
    """Tek Gemini isteği. Başarıda yanıt sözlüğü döner."""
    url = GEMINI_URL.replace("{MODEL}", urllib.parse.quote(model, safe=""))
    while True:
        govde = json.dumps(_govde(paket, model), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=govde, method="POST", headers={
            "Content-Type": "application/json", "x-goog-api-key": anahtar})
        try:
            ham = _post(req, ZAMAN_ASIMI)
        except urllib.error.HTTPError as e:
            mesaj, _, _ = _hata_mesaji(e, anahtar)
            if e.code in (401, 403) or (e.code == 400 and re.search(r"api[ _]?key", mesaj, re.I)):
                raise _SaglayiciKapandi(mesaj or str(e.code))
            if e.code == 404 or (e.code in (400, 410) and _YOK_RE.search(mesaj)):
                raise _ModelDustu(f"{e.code} {mesaj[:120]}".strip())
            if e.code == 429 and _GUNLUK_RE.search(mesaj):
                raise _ModelDustu(f"günlük sınır doldu: {mesaj[:120]}")
            if e.code == 400 and ETKILESIM and _EK[0] > 0:
                _EK[0] -= 1                  # ek ayarlar kabul edilmedi: bir alt düzeyle yeniden dene
                print(f"    Gemini ek ayarları kabul etmedi ({mesaj[:120]}); " +
                      ("yalnızca sıcaklık ayarıyla" if _EK[0] == 1 else "yalnızca model ve input ile") + " deneniyor.")
                continue
            if e.code == 400 and not ETKILESIM and model not in _DUSUN_RED and re.search(r"think", mesaj, re.I):
                _DUSUN_RED.add(model)
                continue
            if e.code in (429, 500, 503, 504):
                raise _GeciciHata(e.code, mesaj)
            raise GeminiHatasi(f"Gemini {e.code} ({model}): {mesaj}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise _ag_hatasi(e, ZAMAN_ASIMI)
        try:
            return json.loads(ham)
        except ValueError:
            raise _GeciciHata("JSON", "yanıt JSON değil")


def _groq_govde(paket, model):
    g = {"model": model, "messages": [
        {"role": "system", "content": SISTEM + "\n\nYanıtın yalnızca geçerli bir JSON nesnesi olsun; kod bloğu, "
                                               "açıklama ya da başka metin ekleme."},
        {"role": "user", "content": "Çevrilecek paket (JSON):\n" + json.dumps(paket, ensure_ascii=False)}],
        "temperature": 0.2, "response_format": {"type": "json_object"}}
    if model.startswith("qwen/"):
        g["reasoning_effort"] = "none"
    elif model.startswith("openai/gpt-oss"):
        g["reasoning_effort"] = "low"
    for alan in _GROQ_RED.get(model, ()):
        g.pop(alan, None)
    return g


def _groq_tek(anahtar, paket, model):
    """Tek Groq isteği. Başarıda {"_metin": yanıt metni} döner."""
    while True:
        govde = _groq_govde(paket, model)
        req = urllib.request.Request(GROQ_URL, data=json.dumps(govde, ensure_ascii=False).encode("utf-8"),
                                     method="POST", headers={"Content-Type": "application/json",
                                                             "Authorization": "Bearer " + anahtar,
                                                             "User-Agent": "Animelog-manga-katalog/1.0"})
        try:
            ham = _post(req, GROQ_ZAMAN)
        except urllib.error.HTTPError as e:
            mesaj, kod, uretilen = _hata_mesaji(e, anahtar)
            if e.code in (401, 403):
                raise _SaglayiciKapandi(mesaj or str(e.code))
            if e.code == 404 or (e.code in (400, 410) and _YOK_RE.search(mesaj + " " + kod)):
                raise _ModelDustu(f"{e.code} {mesaj[:120]}".strip())
            if e.code == 400 and kod == "json_validate_failed":
                return {"_metin": uretilen or ""}       # Groq JSON'u doğrulayamadı; üretileni yine de dene
            if e.code == 400:
                red = [a for a in ("reasoning_effort", "response_format", "temperature")
                       if a in govde and a in mesaj]
                if red:
                    _GROQ_RED.setdefault(model, set()).update(red)
                    print(f"    Groq ({model}) {', '.join(red)} alanını kabul etmedi; o alan olmadan deneniyor.")
                    continue
            if e.code == 413:
                return {"_metin": ""}                   # istek çok büyük: paket küçültülerek yeniden denenir
            if e.code == 429:
                if _GUNLUK_RE.search(mesaj):
                    raise _ModelDustu(f"günlük sınır doldu: {mesaj[:120]}")
                try:
                    bekle = float(e.headers.get("Retry-After")) + 2
                except (TypeError, ValueError, AttributeError):
                    bekle = None
                raise _GeciciHata(429, mesaj, bekle)
            if e.code in (500, 502, 503, 504):
                raise _GeciciHata(e.code, mesaj)
            raise GeminiHatasi(f"Groq {e.code} ({model}): {mesaj}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            raise _ag_hatasi(e, GROQ_ZAMAN)
        try:
            d = json.loads(ham)
        except ValueError:
            raise _GeciciHata("JSON", "yanıt JSON değil")
        try:
            return {"_metin": d["choices"][0]["message"].get("content") or "", "_bitis": d["choices"][0].get("finish_reason")}
        except (KeyError, IndexError, TypeError, AttributeError):
            not_ = f"beklenmedik Groq yanıtı ({model}): " + _sema(d)
            hata_yaz("-", "", not_)
            raise GeminiHatasi(not_ + ". Kota harcanmasın diye durduruldu.")


def etkin_zincir():
    s_ = _SAGLAYICI[0]
    return [(p, m) for p, m in MODEL_ZINCIRI if (s_ == "oto" or p == s_) and p in _ANAHTAR
            and p not in _SAG_KAPALI and (p, m) not in _KAPALI]


def etkin_saglayici():
    z = etkin_zincir()
    return z[0][0] if z else None


def _ara(saglayici=None):
    return GROQ_ARA if (saglayici or etkin_saglayici()) == "groq" else GEMINI_ARA


def _ad(p):
    return "Gemini 3.5" if p == "gemini" else "Groq"


def _modelle_gonder(paket):
    """Paketi etkin sağlayıcının modelleriyle sırayla dener. (yanıt sözlüğü, "sağlayıcı:model") döner.
    Sağlayıcının bütün modelleri durursa ve başka sağlayıcı varsa SaglayiciDegisti fırlatır."""
    z = etkin_zincir()
    if not z:
        raise GeminiHatasi("Kullanılabilir model kalmadı.")
    sag = z[0][0]
    son_kodlar = []
    for p, model in [x for x in z if x[0] == sag]:
        son = None
        for deneme in range(MODEL_DENEME):
            try:
                d = (_gemini_tek if p == "gemini" else _groq_tek)(_ANAHTAR[p], paket, model)
                return d, f"{p}:{model}"
            except _SaglayiciKapandi as e:
                _SAG_KAPALI.add(p)
                if etkin_zincir():
                    print(f"\n    {_ad(p)} anahtarı kabul etmedi ({e}).")
                    raise SaglayiciDegisti(p, etkin_zincir()[0])
                raise AnahtarHatasi(str(e), p)
            except _ModelDustu as e:
                print(f"    {p}:{model} kullanılamıyor ({e}); bu çalışmada kapatıldı.")
                son = None
                break
            except _GeciciHata as e:
                son = e
                if deneme + 1 < MODEL_DENEME:
                    if e.bekle is not None:
                        s_ = e.bekle
                    elif p == "groq" and e.kod == 429:
                        s_ = GROQ_BEKLE[min(deneme, len(GROQ_BEKLE) - 1)]
                    else:
                        s_ = DENEME_BEKLE[min(deneme, len(DENEME_BEKLE) - 1)]
                    ne = {429: "istek sınırı", "bağlantı": "bağlantı sorunu",
                          "zaman aşımı": e.args[0] if e.args else ""}.get(e.kod, "geçici sorun")
                    print(f"    {p}:{model}: {e.kod} ({ne}), {s_:g} sn sonra yeniden denenecek ({deneme + 2}/{MODEL_DENEME})…")
                    time.sleep(s_)
        _KAPALI.add((p, model))
        if son is not None:
            son_kodlar.append(son.kod)
            print(f"    {p}:{model} {MODEL_DENEME} kez başarısız oldu ({son.kod}); bu çalışmada kapatıldı.")
        sonraki = etkin_zincir()
        if sonraki and sonraki[0][0] == sag:
            print(f"    → {sonraki[0][0]}:{sonraki[0][1]} modeline geçiliyor...")
    if etkin_zincir():
        raise SaglayiciDegisti(sag, etkin_zincir()[0])
    if son_kodlar and all(k == 429 for k in son_kodlar):
        raise KotaDoldu("zincirdeki son modeller de 429 (istek sınırı) verdi")
    raise GeminiHatasi("Zincirdeki bütün modeller durdu" + (f" ({', '.join(map(str, son_kodlar))})" if son_kodlar else ""))


def _think_temizle(t):
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S | re.I)
    return re.sub(r"^\s*<think>.*", "", t, flags=re.S | re.I) if t.lstrip().lower().startswith("<think>") else t


def cevir_istek(paket):
    """Bir paketi gönderir; ({kimlik: metin}, "sağlayıcı:model") döner (sözlük eksik/bozuk olabilir)."""
    d, etiket = _modelle_gonder(paket)
    if "_metin" in d:                                    # Groq
        metin = _think_temizle(d["_metin"] or "").strip()
        if not metin:
            return {}, etiket
    else:                                                # Gemini
        metin = yanit_metni(d)
        if metin is None:
            bilinen = isinstance(d, dict) and any(k in d for k in ("outputs", "output", "candidates", "promptFeedback"))
            adimli = isinstance(d, dict) and "steps" in d
            if bilinen or (adimli and str(d.get("status") or "").lower() not in ("", "completed")):
                return {}, etiket
            not_ = f"beklenmedik yanıt yapısı ({etiket}): " + _sema(d)
            hata_yaz("-", "", not_)
            raise GeminiHatasi("Gemini yanıtından metin çıkarılamadı, " + not_ +
                               ". Kota harcanmasın diye durduruldu; GEMINI_URL ve model ayarlarını kontrol et.")
    sonuc = json_ayikla(metin)
    if not isinstance(sonuc, dict):
        hata_yaz("-", "", f"yanıt metni JSON nesnesi değil ({etiket}): " + metin[:160].replace("\n", " "))
        return {}, etiket
    return {str(k).strip(): v.strip() for k, v in sonuc.items() if isinstance(v, str) and v.strip()}, etiket


def _temiz_cikti(t):
    t = t.replace("\r", "").replace("\\n", "\n")
    m = re.search(r"\n\s*(?:\*\*)?not(?:lar)?\s*(?:\*\*)?\s*:", t, re.I)    # yine de not kaldıysa kes
    if m and t[:m.start()].strip():
        t = t[:m.start()]
    return konu_kes(turkce_son(t.strip().strip('"“”')))


def ad_bozuldu(kaynak, tr, seri_adi):
    """Serinin kendi ana adı İngilizce metinde aynen geçiyor ama çeviride hiç görünmüyorsa True."""
    a = (seri_adi or "").strip()
    return bool(a) and len(a) >= 3 and a in kaynak and a.lower() not in tr.lower()


def hata_yaz(kimlik, ad, sebep):
    try:
        with open(HATA_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {kimlik}  {ad or ''}  {sebep}\n")
    except OSError:
        pass


def paket_cevir(ids, kaynak, adlar, seri_ad):
    """Bir grup kimliği çevirir. Eksik ya da bozuk gelenleri küçük gruplarla, en son tek tek yeniden dener.
    Döner: ({kimlik: türkçe}, {kimlik: hata sebebi}, {kimlik: model})"""
    tamam, hata, modeli = {}, {}, {}

    def dene(grup, ek=""):
        paket = {k: {"ad": seri_ad.get(k) or "", "metin": kaynak[k]} for k in grup}
        if ek:
            paket = {"_not": ek, **paket}
        return cevir_istek(paket)

    try:
        _paket_dongu(ids, kaynak, seri_ad, dene, tamam, hata, modeli)
    except SaglayiciDegisti as e:
        e.kismi = ({k: _temiz_cikti(v) for k, v in tamam.items()}, hata, modeli)
        raise
    return {k: _temiz_cikti(v) for k, v in tamam.items()}, hata, modeli


def _paket_dongu(ids, kaynak, seri_ad, dene, tamam, hata, modeli):
    bekleyen = [list(ids)]
    ilk = True
    while bekleyen:
        grup = bekleyen.pop(0)
        if not ilk:
            time.sleep(_ara())
        ilk = False
        cevap, model = dene(grup)
        eksik = [k for k in grup if k not in cevap]
        for k in grup:
            if k in cevap:
                tamam[k] = cevap[k]
                modeli[k] = model
        if eksik:
            if len(eksik) == 1 and len(grup) == 1:
                hata[eksik[0]] = f"{model} boş ya da bozuk yanıt verdi (güvenlik engeli ya da JSON hatası)"
            elif len(eksik) <= 3:
                bekleyen += [[k] for k in eksik]
            else:
                y = (len(eksik) + 1) // 2
                bekleyen += [eksik[:y], eksik[y:]]
    # yalnızca serinin kendi ana adı açıkça bozulduysa, o serileri bir kez yeniden gönder
    bozuk = [k for k in tamam if ad_bozuldu(kaynak[k], tamam[k], seri_ad.get(k))]
    if bozuk:
        time.sleep(_ara())
        cevap, model = dene(bozuk, "Bu serilerde serinin adı değişmişti; seri adını metinde geçtiği gibi aynen yaz: " +
                     "; ".join(f"{k}: {seri_ad.get(k)}" for k in bozuk))
        for k in bozuk:
            yeni = cevap.get(k)
            if yeni and not ad_bozuldu(kaynak[k], yeni, seri_ad.get(k)):
                tamam[k] = yeni
                modeli[k] = model
            else:
                hata_yaz(k, seri_ad.get(k), "uyarı: çeviri kaydedildi ama seri adı çeviride görünmüyor")


# ---------------------------------------------------------------- konuları çevir

def ozet_hash(t):
    return hashlib.sha1(t.encode("utf-8")).hexdigest()[:12]


def kaynak_konular():
    """İngilizce asıllar: manga-konular-en.json; yoksa (ilk kez) mevcut İngilizce manga-konular-v1.json'dan alınır."""
    en = oku(EN_K, None)
    if isinstance(en, dict) and en:
        return en
    v1 = oku(OUT_K, None)
    if os.path.isdir(CACHE):    # en.json yoksa AniList önbelleğindeki asıllardan yeniden kur
        ham = {}
        for ad in os.listdir(CACHE):
            if not ad.endswith(".json"):
                continue
            for m in (oku(os.path.join(CACHE, ad), {}) or {}).get("media") or []:
                if isinstance(m, dict) and m.get("id") and isinstance(m.get("description"), str) and m["description"].strip():
                    ham[str(m["id"])] = m["description"]
        if isinstance(v1, dict) and v1:
            ids = {k for k in v1 if k.isdigit()}
            ham = {k: v for k, v in ham.items() if k in ids} if ids else ham
        if ham:
            yaz(EN_K, ham)
            print(f"manga-konular-en.json yeniden oluşturuldu: manga-katalog-onbellek klasöründen {len(ham)} İngilizce konu")
            return ham
    if isinstance(v1, dict) and v1 and "_dil" not in v1:
        en = {k: v for k, v in v1.items() if re.match(r"^\d+$", k) and isinstance(v, str)}
        yaz(EN_K, en)
        print(f"Mevcut manga-konular-v1.json İngilizce kaynak olarak saklandı: manga-konular-en.json ({len(en)} konu)")
        return en
    if isinstance(v1, dict) and v1:
        # yalnızca _dil'li dosya var: içindeki İngilizce kalanları kaynak say (Türkçeler eski çevirilerdir)
        enl = {str(x) for x in ((v1.get("_dil") or {}).get("en") or [])}
        print("manga-konular-en.json bulunamadı: yalnızca İngilizce kalan konular Gemini'ye gönderilecek; "
              "Türkçe olanlar olduğu gibi kalır.")
        return {k: v for k, v in v1.items() if k in enl and isinstance(v, str)}
    return {}


def katalog_adlari(katalog):
    adlar = onbellek_adlari()
    seri_ad = {}
    for r in katalog or []:
        k = str(r.get("id"))
        L = adlar.setdefault(k, [])
        for x in (r.get("ad"), r.get("al")):
            if isinstance(x, str) and x.strip() and x.strip() not in L:
                L.append(x.strip())
        if isinstance(r.get("ad"), str):
            seri_ad[k] = r["ad"]
    for k, L in adlar.items():
        seri_ad.setdefault(k, L[0] if L else "")
    return adlar, seri_ad


def konulari_cevir(katalog, cevir=True, yeniden=False, test=False):
    """True: iş bitti ya da yapılacak yok; False: çeviri yarıda kaldı (kota, anahtar, bağlantı)."""
    en = kaynak_konular()
    if not en:
        print("Çevrilecek konu bulunamadı (manga-konular-v1.json ya da manga-konular-en.json yok).")
        return True
    adlar, seri_ad = katalog_adlari(katalog)
    sira = {str(r.get("id")): i for i, r in enumerate(katalog or [])}
    yedek = {k: konu_temizle(v) for k, v in en.items()}               # sitede İngilizce kalırsa gösterilecek metin
    yedek = {k: v for k, v in yedek.items() if v}
    kaynak = {k: konu_temizle(en[k], kes=G_UZUN) for k in yedek}      # Gemini'ye giden metin
    sirali = sorted(yedek, key=lambda k: (sira.get(k, 10 ** 6), int(k) if k.isdigit() else 0))
    eski = (oku(CEV, {}) or {}).get("k", {})                          # eski Google Çeviri sonuçları
    mevcut = oku(OUT_K, {}) or {}                                     # en.json yoksa eski Türkçeler kaybolmasın
    mevcut_en = {str(x) for x in ((mevcut.get("_dil") or {}).get("en") or [])}
    korunan = [k for k, v in mevcut.items() if k not in yedek and k.isdigit() and isinstance(v, str)]
    durum = oku(DURUM, {}) or {}
    g = {} if yeniden else dict(durum.get("k") or {})

    def g_var(k):
        c = g.get(k)
        return bool(c and c.get("h") == ozet_hash(kaynak[k]) and c.get("t"))

    def cikti_yaz():
        out, en_kalan, gem = {}, [], 0
        for k in sirali:
            c = eski.get(k)
            if g_var(k):
                out[k] = g[k]["t"]
                gem += 1
            elif c and c.get("h") == ozet_hash(yedek[k]) and c.get("t"):
                out[k] = c["t"]
            elif isinstance(mevcut.get(k), str) and mevcut[k] and k not in mevcut_en and "_dil" in mevcut:
                out[k] = mevcut[k]                 # sitede Türkçesi olan konu İngilizceye dönmez
            else:
                out[k] = yedek[k]
                en_kalan.append(int(k) if k.isdigit() else k)
        for k in korunan:
            out[k] = mevcut[k]
            if k in mevcut_en:
                en_kalan.append(int(k))
        yaz(OUT_K, {"_dil": {"v": 1, "tr": len(out) - len(en_kalan), "en": en_kalan}, **out})
        yaz(DURUM, {"v": 1, "modeller": [f"{p}:{m}" for p, m in MODEL_ZINCIRI], "k": g})
        return len(out) - len(en_kalan), len(en_kalan), gem

    yap = [k for k in sirali if not g_var(k)]
    if test:
        yap = yap[:5] or sirali[:5]
    if not cevir or not yap:
        if test:
            print("Test için seri bulunamadı.")
            return True
        tr, kalan, gem = cikti_yaz()
        print(f"manga-konular-v1.json yazıldı: {tr} Türkçe ({gem} tanesi Gemini), {kalan} İngilizce (temizlenmiş) konu")
        return True
    s_ = _SAGLAYICI[0]
    kaynaklar = {}
    if s_ in ("oto", "gemini"):
        k, n = anahtar_al("gemini", istem="Gemini anahtarını yapıştırıp Enter'a bas" +
                          (" (boş bırakırsan doğrudan Groq kullanılır)" if s_ == "oto" else " (boş bırakırsan çeviri atlanır)"))
        if k:
            _ANAHTAR["gemini"], kaynaklar["gemini"] = k, n
    if s_ in ("oto", "groq"):
        k, n = anahtar_al("groq", istem=("Gemini durursa otomatik geçilecek Groq anahtarını gir "
                                         "(boş bırakırsan yalnızca Gemini çalışır)") if s_ == "oto" and _ANAHTAR
                          else "Groq anahtarını yapıştırıp Enter'a bas (boş bırakırsan çeviri atlanır)")
        if k:
            _ANAHTAR["groq"], kaynaklar["groq"] = k, n
    if not etkin_zincir():
        tr, kalan_, gem = (0, 0, 0) if test else cikti_yaz()
        print("Çeviri anahtarı olmadığı için çeviri atlandı." +
              ("" if test else f" manga-konular-v1.json yazıldı: {tr} Türkçe, {kalan_} İngilizce konu."))
        print("Anahtarı girmek için betiği yeniden çalıştır ya da bu klasöre gemini_key.txt / groq_key.txt koy.")
        return False
    toplam = len(sirali)
    print(f"\nÇeviri: {len(yap)} konu, model sırası: " + " → ".join(f"{p}:{m}" for p, m in etkin_zincir()))
    print("Anahtarlar: " + ", ".join(f"{_ad(p)} ({n})" for p, n in kaynaklar.items()) +
          f". Paket: Gemini {GEMINI_PAKET} seri / {GEMINI_ARA:g} sn, Groq {GROQ_PAKET} seri / {GROQ_ARA:g} sn.")
    if test:
        print("TEST: sonuç yalnızca ekrana yazılır, hiçbir dosya değişmez.")
    else:
        print("Kapatırsan ya da internet koparsa yeniden çalıştır; kaldığı yerden devam eder.")
    kalan = deque(yap)
    sureler = {}                                   # sağlayıcı -> son paket süreleri (bekleme dahil)
    hatali, bitti, ilk = 0, True, True
    try:
        while kalan:
            sag = etkin_saglayici()
            if not sag:
                print("\nKullanılabilir model kalmadı.")
                bitti = False
                break
            t0 = time.time()
            if not ilk:
                time.sleep(_ara(sag))
            ilk = False
            n = GEMINI_PAKET if sag == "gemini" else GROQ_PAKET
            pk = [kalan.popleft() for _ in range(min(n, len(kalan)))]
            gecis = None
            try:
                tamam, hata, modeli = paket_cevir(pk, kaynak, adlar, seri_ad)
            except SaglayiciDegisti as e:
                tamam, hata, modeli = e.kismi
                geri = [k for k in pk if k not in tamam and k not in hata]
                kalan.extendleft(reversed(geri))       # çevrilmeyenler kuyruğun başına, kaybolmaz
                gecis = e
            except AnahtarHatasi as e:
                kalan.extendleft(reversed(pk))
                dosya = ANAHTAR_BILGI[e.saglayici][2]
                print(f"\n{_ad(e.saglayici)} anahtarı kabul etmedi ({e}).")
                if kaynaklar.get(e.saglayici) == dosya:
                    print(f"{dosya} içindeki anahtar geçersiz görünüyor: dosyayı silip betiği yeniden çalıştır.")
                elif "ortam" in (kaynaklar.get(e.saglayici) or ""):
                    print(f"{ANAHTAR_BILGI[e.saglayici][0]} ortam değişkenindeki anahtar geçersiz görünüyor.")
                bitti = False
                break
            except KotaDoldu as e:
                print(f"\nİstek sınırı doldu ({e}).")
                print("Günlük ya da dakikalık sınır dolmuş olabilir. Biraz sonra ya da yarın yeniden çalıştır; kaldığı yerden devam eder.")
                bitti = False
                break
            except GeminiHatasi as e:
                print(f"\nÇeviri durdu: {e}")
                print("Yapılanlar kaydedildi; yeniden çalıştırınca kaldığı yerden devam eder.")
                bitti = False
                break
            if test:
                for k in pk:
                    if k in tamam or k in hata:
                        print(f"\n--- {seri_ad.get(k) or k} ({k})\nEN: {kaynak[k][:400]}{'…' if len(kaynak[k]) > 400 else ''}")
                        print(f"TR ({modeli.get(k, '-')}): " + (tamam.get(k) or "(çevrilemedi: " + hata.get(k, "?") + ")"))
            else:
                for k, t in tamam.items():
                    g[k] = {"h": ozet_hash(kaynak[k]), "t": t, "m": modeli.get(k)}
                for k, s2 in hata.items():
                    hata_yaz(k, seri_ad.get(k), s2)
                hatali += len(hata)
                tr, kalan_, gem = cikti_yaz()          # her paketten sonra iki dosya da güvenle yazılır
            if gecis:
                print(f"\n{_ad(gecis.eski)} durdu → {_ad(gecis.yeni[0])} ({gecis.yeni[1]}) sağlayıcısına geçiliyor... "
                      f"({len(geri)} seri kuyruğa geri kondu)")
                ilk = True                             # geçişte bekleme yok
                if not tamam:
                    continue
            sureler.setdefault(sag, []).append(time.time() - t0)
            if test:
                continue
            etiketler = list(modeli.values())
            etiket = max(set(etiketler), key=etiketler.count) if etiketler else f"{sag}:-"
            sag2 = etkin_saglayici() or sag
            n2 = GEMINI_PAKET if sag2 == "gemini" else GROQ_PAKET
            ort = sureler.get(sag2) or sureler.get(sag)
            ort = sum(ort[-5:]) / len(ort[-5:]) if ort else 0
            dk = int(-(-len(kalan) // n2) * ort / 60 + 0.999) if kalan else 0
            print(f"[{etiket}] {gem}/{toplam} konu çevrildi"
                  + (f" · {hatali} hata (ceviri-hata.log)" if hatali else "")
                  + (f" · kalan: {len(kalan)} konu, ~{dk} dk" if kalan else ""))
    finally:
        if not test:
            tr, kalan_, gem = cikti_yaz()
            print(f"manga-konular-v1.json yazıldı: {tr} Türkçe ({gem} tanesi yapay zekâ ile), {kalan_} İngilizce konu")
            eksik = len([k for k in sirali if not g_var(k)])
            if eksik:
                print(f"Çevrilmemiş {eksik} konu kaldı; betiği yeniden çalıştırınca yalnızca onlar gönderilir.")
    return bitti


def konu_kes(t, n=1500):
    if len(t) <= n:
        return t
    return t[:n].rsplit(" ", 1)[0].rstrip(",;:—–- ") + "…"


# ---------------------------------------------------------------- kapaklar

def kapak_uzanti(url):
    m = re.search(r"\.(jpe?g|png|webp|gif)(?:$|\?)", url, re.I)
    return (m.group(1).lower().replace("jpeg", "jpg")) if m else "jpg"


def resim_turu(bas, son, boy):
    """Dosya gerçekten tam bir resim mi? Türünü ya da '' döner (boş, yarım kalmış ya da HTML hata sayfası)."""
    if boy < 500:
        return ""
    if bas[:3] == b"\xff\xd8\xff":
        return "jpg" if b"\xff\xd9" in son else ""
    if bas[:8] == b"\x89PNG\r\n\x1a\n":
        return "png" if b"IEND" in son else ""
    if bas[:4] == b"RIFF" and bas[8:12] == b"WEBP":
        return "webp" if int.from_bytes(bas[4:8], "little") + 8 <= boy else ""
    return "gif" if bas[:4] == b"GIF8" else ""


def resim_dosya(yol):
    try:
        boy = os.path.getsize(yol)
        with open(yol, "rb") as f:
            bas = f.read(16)
            f.seek(max(0, boy - 65536))
            return resim_turu(bas, f.read(), boy)
    except OSError:
        return ""


def kapaklari_indir(katalog):
    """Yalnızca olmayan, boş ya da bozuk kapakları indirir. Ad düzeni: <kimlik>.<uzantı>. Döner: inmeyen kapak sayısı."""
    os.makedirs(KAPAK, exist_ok=True)
    var, bozuk = {}, {}
    for f in os.listdir(KAPAK):
        m = re.match(r"^(\d+)\.(jpg|jpeg|png|webp|gif)$", f, re.I)
        if m:
            (var if resim_dosya(os.path.join(KAPAK, f)) else bozuk).setdefault(m.group(1), f)
    isler = [(str(r["id"]), r["img"]) for r in katalog if r.get("img") and str(r["id"]) not in var]
    nb = sum(1 for s, _ in isler if s in bozuk)
    print(f"\nKapaklar: {len(var)} tanesi sağlam ve yerinde, {len(isler)} tanesi indirilecek" + (f" ({nb} tanesi boş ya da bozuk)" if nb else "") + ".")
    if not isler:
        return 0
    sayac, hata, kilit = [0], [], threading.Lock()

    def indir(is_):
        sid, url = is_
        neden = ""
        for deneme in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": KAR_UA, "Accept": "image/webp,image/png,image/jpeg,*/*;q=0.8"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    veri = r.read()
                if not resim_turu(veri[:16], veri[-65536:], len(veri)):
                    raise ValueError("gelen dosya resim değil ya da yarım")
                ad = f"{sid}.{kapak_uzanti(url)}"
                yol = os.path.join(KAPAK, ad)
                with open(yol + ".tmp", "wb") as f:
                    f.write(veri)
                os.replace(yol + ".tmp", yol)
                if sid in bozuk and bozuk[sid].lower() != ad.lower():       # bozuk kopya başka uzantıdaysa kenara alınır
                    os.replace(os.path.join(KAPAK, bozuk[sid]), os.path.join(KAPAK, bozuk[sid] + ".bozuk"))
                break
            except urllib.error.HTTPError as e:
                neden = f"HTTP {e.code}"
                if e.code in (404, 410):
                    with kilit:
                        hata.append(f"{sid}\t{neden}\t{url}")
                    break
                _uyu(2 * (deneme + 1))
            except Exception as e:
                neden = str(e)[:80]
                _uyu(2 * (deneme + 1))
        else:
            with kilit:
                hata.append(f"{sid}\t{neden}\t{url}")
        with kilit:
            sayac[0] += 1
            if sayac[0] % 100 == 0 or sayac[0] == len(isler):
                print(f"  {sayac[0]}/{len(isler)} kapak", flush=True)

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(indir, isler))
    if hata:
        with open(os.path.join(HERE, "kapak-hata.log"), "w", encoding="utf-8") as f:
            f.write("\n".join(hata) + "\n")
        print(f"  {len(hata)} kapak indirilemedi (kapak-hata.log); yeniden çalıştırınca yalnızca onlar denenir.")
    return len(hata)


# ---------------------------------------------------------------- haftalık manga takvimi (--takvim)
# AniList'te mangaların yayın günü yoktur. Bu yüzden son ~42 günde gerçekten çıkan İngilizce bölümler iki açık kaynaktan
# (MangaDex ve MangaUpdates, API anahtarı gerekmez) toplanır; her devam eden serinin yayın günü ve sıklığı bunlardan hesaplanır.
# Yalnızca manga-takvim-v1.json yazılır. Konular, çeviri durumu, detay dosyası ve kapaklar okunmaz ve değişmez.
import statistics as _ist
import unicodedata as _ud
from collections import Counter as _Sayac
from datetime import date as _tarih, datetime as _zaman, timedelta as _sure, timezone as _dilim

TAKVIM = os.path.join(HERE, "manga-takvim-v1.json")
MD_URL = os.environ.get("ANIMELOG_MANGADEX_URL") or "https://api.mangadex.org/chapter"
MU_URL = os.environ.get("ANIMELOG_MANGAUPDATES_URL") or "https://api.mangaupdates.com/v1/releases/days"
TK_GUN = 42                    # geriye bakılan gün sayısı
TK_MD_ARA = 0.4                # MangaDex istekleri arası bekleme (saniye)
TK_MU_ARA = 0.5                # MangaUpdates istekleri arası bekleme (saniye)
TK_MD_SINIR = int(os.environ.get("ANIMELOG_MD_SINIR") or 10000)           # MangaDex bir sorguda en fazla 10.000 sonuç verir (offset + limit)
TK_MU_SAYFA = 400              # MangaUpdates'te en fazla bu kadar sayfa
TK_UA = "Animelog-manga-takvim/1.0"
TR = _dilim(_sure(hours=3))    # Türkiye saati (yaz saati yok)
TK_ORAN = 0.6                  # yeni takvim öncekinin bu oranından az seri içeriyorsa yazılmaz (güvenlik freni)
TK_GUNLER = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]


class TakvimHatasi(Exception):
    pass


def tk_norm(s):
    """Başlık eşleştirme anahtarı: küçük harf, aksansız, noktalama ve boşluksuz."""
    s = _ud.normalize("NFKD", str(s or "")).lower()
    s = "".join(c for c in s if not _ud.combining(c))
    return re.sub(r"[\W_]+", "", s)


def tk_havuz(katalog):
    """RELEASING havuzu ve normalize başlık → AniList kimliği tablosu.
    Bir başlık katalogda birden fazla seriye çıkıyorsa (yalnızca biri sürüyor olsa bile) güvenli olmadığı için kullanılmaz."""
    havuz = {r["id"]: r for r in katalog if isinstance(r, dict) and r.get("dur") == "RELEASING"
             and r.get("fmt") in ("manga", "manhwa", "manhua") and isinstance(r.get("id"), int)}
    adlar = onbellek_adlari()
    tablo = {}
    for r in katalog:
        if not isinstance(r, dict) or not isinstance(r.get("id"), int):
            continue
        for ad in {r.get("ad"), r.get("al"), *adlar.get(str(r["id"]), [])}:
            k = tk_norm(ad)
            if len(k) >= 2:
                tablo.setdefault(k, set()).add(r["id"])
    tablo = {k: next(iter(v)) for k, v in tablo.items() if len(v) == 1 and next(iter(v)) in havuz}
    return havuz, tablo


def tk_bolum(s):
    """'232', '10.5', 'c.45', '123-125' → ilk sayı (float). Bulunamazsa None."""
    m = re.search(r"\d+(?:\.\d+)?", str(s or ""))
    if not m:
        return None
    try:
        v = float(m.group(0))
    except ValueError:
        return None
    return v if 0 <= v < 100000 else None


def tk_an(s):
    """ISO zaman damgası → Türkiye saatine göre tarih."""
    if not isinstance(s, str) or not s:
        return None
    try:
        z = _zaman.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if z.tzinfo is None:
        z = z.replace(tzinfo=_dilim.utc)
    return z


def tk_get(url, son, ara, kaynak):
    """GET + JSON; 429 ve geçici hatalarda bekleyip yeniden dener."""
    for deneme in range(7):
        bekle = ara - (time.time() - son[0])
        if bekle > 0:
            time.sleep(bekle)
        son[0] = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": TK_UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                s = 0
                try:
                    s = int(float(e.headers.get("Retry-After") or 0))
                except ValueError:
                    s = 0
                try:
                    ts = float(e.headers.get("X-RateLimit-Retry-After") or 0)
                    if ts > time.time():
                        s = max(s, int(ts - time.time()) + 1)
                except ValueError:
                    pass
                s = min(120, max(s, 5 * (deneme + 1)))
                print(f"    {kaynak} çok fazla istek dedi, {s} saniye bekleniyor…")
                time.sleep(s)
                continue
            if e.code >= 500 or e.code == 408:
                s = min(90, 3 * 2 ** deneme)
                print(f"    {kaynak} geçici hata ({e.code}), {s} saniye sonra yeniden denenecek…")
                time.sleep(s)
                continue
            raise TakvimHatasi(f"{kaynak} isteği reddetti (HTTP {e.code}).")
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as e:
            s = min(90, 3 * 2 ** deneme)
            print(f"    {kaynak} bağlantı sorunu ({e}), {s} saniye sonra yeniden denenecek…")
            time.sleep(s)
    raise TakvimHatasi(f"{kaynak} şu an yanıt vermiyor.")


def tk_md_seri(ch, havuz, tablo, onbellek):
    """MangaDex bölümünün serisi → AniList kimliği. links.al varsa kesin eşleşme; yoksa başlıklar."""
    manga = next((x for x in ch.get("relationships") or [] if isinstance(x, dict) and x.get("type") == "manga"), None)
    if not manga:
        return None
    mid = manga.get("id")
    if mid in onbellek:
        return onbellek[mid]
    at = manga.get("attributes") or {}
    aid = None
    al = (at.get("links") or {}).get("al")
    if al not in (None, ""):
        try:
            n = int(str(al).strip())
            aid = n if n in havuz else None          # AniList kimliği var ama havuzda değil: başka seri, başlığa bakılmaz
        except ValueError:
            al = None
    if al in (None, ""):
        adlar = list((at.get("title") or {}).values())
        for alt in at.get("altTitles") or []:
            if isinstance(alt, dict):
                adlar += list(alt.values())
        bulunan = {tablo.get(tk_norm(a)) for a in adlar if isinstance(a, str)} - {None}
        aid = next(iter(bulunan)) if len(bulunan) == 1 else None
    onbellek[mid] = aid
    return aid


def tk_mangadex(havuz, tablo, kesim):
    """MangaDex: son bölümler (readableAt'e göre yeniden eskiye). Döner: [(aid, bölüm, tarih)], istatistik."""
    son, onbellek, kayit, gorulen = [0.0], {}, [], set()
    taranan, en_eski, offset, sayfa = 0, None, 0, 0
    temel = [("limit", "100"), ("translatedLanguage[]", "en"), ("includeExternalUrl", "1"), ("includes[]", "manga")]

    def isle(ch):
        nonlocal taranan
        if not isinstance(ch, dict) or ch.get("id") in gorulen:
            return None
        gorulen.add(ch.get("id"))
        at = ch.get("attributes") or {}
        z = tk_an(at.get("readableAt")) or tk_an(at.get("publishAt"))
        if not z:
            return None
        taranan += 1
        if z < kesim:
            return z
        b = tk_bolum(at.get("chapter"))
        if b is None:
            return z
        aid = tk_md_seri(ch, havuz, tablo, onbellek)
        if aid:
            kayit.append((aid, b, z.astimezone(TR).date()))
        return z

    bitti = False
    while not bitti:
        if offset + 100 > TK_MD_SINIR:
            break
        q = temel + [("offset", str(offset)), ("order[readableAt]", "desc")]
        d = tk_get(MD_URL + "?" + urllib.parse.urlencode(q), son, TK_MD_ARA, "MangaDex")
        data = d.get("data") or []
        sayfa += 1
        if not data:
            bitti = True
            break
        for ch in data:
            z = isle(ch)
            if z is not None:
                en_eski = z if en_eski is None or z < en_eski else en_eski
                if z < kesim:
                    bitti = True
        offset += len(data)
        if sayfa % 10 == 0:
            print(f"  MangaDex: {sayfa} sayfa, {taranan} bölüm tarandı (en eski {en_eski.astimezone(TR).date() if en_eski else '-'})")
        if offset >= int(d.get("total") or 0):
            bitti = True
    if not bitti and en_eski and en_eski > kesim:
        # 10.000 sonuç sınırına gelindi: kalan aralık (kesimden en eski görülen bölüme kadar) publishAt'e göre eskiden yeniye taranır
        print("  MangaDex 10.000 sonuç sınırına geldi; kalan günler tarih aralığıyla taranıyor…")
        baslangic, offset = kesim, 0
        while True:
            if offset + 100 > TK_MD_SINIR:
                baslangic, offset = son_z, 0
            q = temel + [("offset", str(offset)), ("order[publishAt]", "asc"),
                         ("publishAtSince", baslangic.astimezone(_dilim.utc).strftime("%Y-%m-%dT%H:%M:%S"))]
            d = tk_get(MD_URL + "?" + urllib.parse.urlencode(q), son, TK_MD_ARA, "MangaDex")
            data = d.get("data") or []
            sayfa += 1
            if not data:
                break
            son_z, dur = baslangic, False
            for ch in data:
                pz = tk_an((ch.get("attributes") or {}).get("publishAt")) if isinstance(ch, dict) else None
                if pz:
                    son_z = max(son_z, pz)
                    if pz > en_eski:
                        dur = True
                        break
                isle(ch)
            offset += len(data)
            if dur or offset >= int(d.get("total") or 0):
                break
            if sayfa > 2000:
                break
    return kayit, {"sayfa": sayfa, "bolum": taranan, "eslesen": len(kayit)}


def tk_mangaupdates(havuz, tablo, kesim_tarih):
    """MangaUpdates: günlük çıkış listesi (sayfa sayfa geriye). Döner: [(aid, bölüm, tarih)], istatistik."""
    son, kayit, taranan, sayfa = [0.0], [], 0, 0
    for sayfa in range(1, TK_MU_SAYFA + 1):
        q = [("page", str(sayfa)), ("include_metadata", "true")]
        d = tk_get(MU_URL + "?" + urllib.parse.urlencode(q), son, TK_MU_ARA, "MangaUpdates")
        sonuc = d.get("results") or []
        if not sonuc:
            break
        eski = 0
        for it in sonuc:
            rec = (it or {}).get("record") or {}
            try:
                t = _tarih.fromisoformat(str(rec.get("release_date") or "")[:10])
            except ValueError:
                continue
            taranan += 1
            if t < kesim_tarih:
                eski += 1
                continue
            b = tk_bolum(rec.get("chapter"))
            if b is None:
                continue
            seri = ((it.get("metadata") or {}).get("series") or {}) if isinstance(it, dict) else {}
            bulunan = {tablo.get(tk_norm(a)) for a in (rec.get("title"), seri.get("title")) if isinstance(a, str)} - {None}
            if len(bulunan) == 1:
                kayit.append((next(iter(bulunan)), b, t))
        if sayfa % 20 == 0:
            print(f"  MangaUpdates: {sayfa} sayfa, {taranan} çıkış tarandı")
        if eski == len(sonuc):
            break
        toplam, adet = int(d.get("total_hits") or 0), int(d.get("per_page") or len(sonuc))
        if toplam and sayfa * max(1, adet) >= toplam:
            break
    return kayit, {"sayfa": sayfa, "bolum": taranan, "eslesen": len(kayit)}


def tk_hesapla(kayitlar, havuz):
    """Bölümlerden haftalık takvim. Kurallar: aynı seri + bölüm için en erken tarih; son 42 günde en az 2 farklı bölüm;
    çıkış günleri arası medyan ≤10 gün haftalık (h), 11–18 gün iki haftada bir (2h), daha uzunsa takvime girmez."""
    bol = {}
    for aid, b, t in kayitlar:
        k = (aid, b)
        if k not in bol or t < bol[k]:
            bol[k] = t
    seri = {}
    for (aid, b), t in bol.items():
        seri.setdefault(aid, {})[b] = t
    gunler = {str(i): [] for i in range(7)}
    elenen = {"tek": 0, "seyrek": 0}
    for aid, B in seri.items():
        if len(B) < 2:
            elenen["tek"] += 1
            continue
        tarihler = sorted(set(B.values()))        # aynı gün toplu yüklenen bölümler tek çıkış günü sayılır
        if len(tarihler) < 2:
            elenen["tek"] += 1
            continue
        med = _ist.median((b - a).days for a, b in zip(tarihler, tarihler[1:]))
        if med <= 10:
            s = "h"
        elif med <= 18:
            s = "2h"
        else:
            elenen["seyrek"] += 1
            continue
        say = _Sayac(t.weekday() for t in tarihler)
        en = max(say.values())
        adaylar = {g for g, c in say.items() if c == en}
        g = next(t.weekday() for t in reversed(tarihler) if t.weekday() in adaylar)   # eşitlikte en son bölümün günü
        b_son = max(B)
        gunler[str(g)].append({"id": aid, "bol": int(b_son) if b_son == int(b_son) else b_son, "s": s,
                               "son": max(tarihler).isoformat()})
    for g in gunler.values():
        g.sort(key=lambda x: (-(havuz.get(x["id"], {}).get("pop") or 0), x["id"]))
    return gunler, elenen


def takvim_say(t):
    """Takvimdeki kayıt sayısı; biçimi bozuksa None."""
    g = t.get("gunler") if isinstance(t, dict) else None
    if not isinstance(g, dict) or set(g) != {str(i) for i in range(7)}:
        return None
    if not all(isinstance(v, list) and all(isinstance(x, dict) and isinstance(x.get("id"), int) for x in v) for v in g.values()):
        return None
    return sum(len(v) for v in g.values())


def takvim_freni(yeni, eski):
    """Yazmaya engel neden ("" ise sorun yok). Boş, bozuk ya da öncekinin %60'ından küçük takvim yayınlanmaz."""
    n, e = takvim_say(yeni), takvim_say(eski) or 0
    if n is None:
        return "takvim beklenen biçimde değil"
    if n == 0:
        return "takvim boş"
    if n < e * TK_ORAN:
        return f"takvim {e} seriden {n} seriye düşüyor"
    return ""


def takvim_calistir():
    katalog = oku(OUT, None)
    if not isinstance(katalog, list) or not katalog:
        print("Bu klasörde manga-v1.json yok. Önce 1-Veri-cek.bat'ı çalıştır.")
        return 1
    havuz, tablo = tk_havuz(katalog)
    print(f"Haftalık manga takvimi: {len(havuz)} devam eden seri, son {TK_GUN} günün bölüm çıkışları (MangaDex + MangaUpdates).")
    if not havuz:
        print("Katalogda devam eden (RELEASING) seri yok.")
        return 1
    simdi = _zaman.now(_dilim.utc)
    kesim = simdi - _sure(days=TK_GUN)
    kayit, basarili = [], []
    for ad, is_ in (("MangaDex", lambda: tk_mangadex(havuz, tablo, kesim)),
                    ("MangaUpdates", lambda: tk_mangaupdates(havuz, tablo, kesim.astimezone(TR).date()))):
        print(f"{ad} taranıyor…")
        try:
            k, ist = is_()
        except TakvimHatasi as e:
            print(f"  {ad} atlandı: {e}")
            continue
        kayit += k
        basarili.append(ad)
        print(f"  {ad}: {ist['bolum']} bölüm tarandı, {ist['eslesen']} tanesi katalogdaki devam eden serilere eşleşti.")
    if not basarili:
        print("İki kaynağa da ulaşılamadı; mevcut manga-takvim-v1.json korunuyor. Biraz sonra yeniden dene.")
        return 1
    gunler, elenen = tk_hesapla(kayit, havuz)
    yeni = {"v": 1, "guncelleme": simdi.astimezone(TR).date().isoformat(), "gunler": gunler}
    neden = takvim_freni(yeni, oku(kaynak_yol("manga-takvim-v1.json"), None))
    if neden:
        print(f"\n*** GÜVENLİK FRENİ: manga takvimi YAZILMADI ({neden}). Eski takvim olduğu gibi duruyor. ***")
        print("Kaynaklar geçici olarak eksik yanıt vermiş olabilir; birkaç saat sonra yeniden çalıştır.")
        return 2
    yaz(TAKVIM, yeni)
    toplam = sum(len(v) for v in gunler.values())
    fmt = _Sayac(havuz[x["id"]]["fmt"] for v in gunler.values() for x in v)
    iki = sum(1 for v in gunler.values() for x in v if x["s"] == "2h")
    print()
    print(f"manga-takvim-v1.json yazıldı ({', '.join(basarili)}):")
    for i, ad in enumerate(TK_GUNLER):
        print(f"  {ad:<10} {len(gunler[str(i)])} seri")
    print(f"  Toplam {toplam} seri: Manga {fmt.get('manga', 0)}, Manhwa {fmt.get('manhwa', 0)}, Manhua {fmt.get('manhua', 0)}"
          f" ({toplam - iki} haftalık, {iki} iki haftada bir)")
    print(f"  Takvime girmeyen: {elenen['tek']} seri son {TK_GUN} günde tek bölüm verdi, {elenen['seyrek']} seri 18 günden seyrek çıkıyor.")
    if len(basarili) < 2:
        print("  Not: kaynaklardan biri yanıt vermediği için takvim eksik olabilir; biraz sonra yeniden çalıştırabilirsin.")
    print()
    print("Claude sürümü: Manga > Keşfet kutusunda 'Kataloğu güncelle' ile manga-takvim-v1.json'u seç.")
    print("Web sitesi: dosya public klasörüne yazıldı; yayınlamak için Yayinla.bat.")
    return 0


# ---------------------------------------------------------------- yazar / çizer, orijinal ad ve karakter ayrıntıları (--detay)
# manga-v1.json'daki serilerin ayrıntıları 25'lik gruplar halinde tek GraphQL sorgusuyla çekilir (≈ 94 istek, ≈ 3,5 dk).
# Çıktı: manga-detay-v1.json  {"_v":1,"_img":"<karakter resmi ön eki>","d":{"<id>":{"n","e","r","ey","y","c","k"}}}
#   n orijinal ad, e İngilizce ad, r romaji ad, ey bitiş yılı, y yazar(lar), c çizer(ler),
#   k karakterler [ad, 1 = ana / 0 = yan, resim (ön ek atılmış dosya adı ya da tam adres)]; boş alanlar yazılmaz.
# Her 5 pakette bir güvenle (geçici dosya + yeniden adlandırma) kaydedilir; yeniden çalıştırınca dosyada olan kimlikler atlanır.
# Çevirilere (manga-konular-v1.json, manga-gemini-durum.json) ve kapaklara hiç dokunmaz.

DSORGU = """query($ids:[Int]){Page(page:1,perPage:%d){media(id_in:$ids,type:MANGA){id
title{native english romaji} startDate{year} endDate{year}
staff(sort:[RELEVANCE,ID],perPage:15){edges{role node{name{full}}}}
characters(sort:[ROLE,FAVOURITES_DESC],perPage:12){edges{role node{name{full} image{medium}}}}}}}""" % DETAY_PAKET

YAZAR_RE = re.compile(r"\bstory\b|\boriginal creator\b|\bauthor\b|\bscript\b")
CIZER_RE = re.compile(r"\bart\b|\billustration\b|\bmangaka\b")
IKINCIL_RE = re.compile(r"translat|letter|\bedit|assist|touch-?\s?up|proofread|adapt|retouch|design|colou?r|cover|typeset")


class KarmasikSorgu(Exception):
    """AniList sorguyu fazla büyük buldu; paket küçültülerek yeniden denenir."""


def rol_ayir(rol):
    """AniList rolü -> (yazar mı, çizer mi). Parantez içi notlar ("Story & Art (Vol. 1-11)") eşleşmeyi bozmaz."""
    s = (rol or "").lower()
    if IKINCIL_RE.search(s):                       # ikincil rol, parantez içinde yazsa da alınmaz ("Story (Adaptation)")
        return False, False
    taban = re.sub(r"\([^)]*\)", " ", s).strip() or s
    return bool(YAZAR_RE.search(taban)), bool(CIZER_RE.search(taban))


def kadro_ayir(edges):
    yazar, cizer = [], []
    for e in edges or []:
        nm = (((e or {}).get("node") or {}).get("name") or {}).get("full")
        nm = (nm or "").strip()[:80]
        if not nm:
            continue
        y, c = rol_ayir((e or {}).get("role"))
        if y and nm not in yazar:
            yazar.append(nm)
        if c and nm not in cizer:
            cizer.append(nm)
    return yazar[:3], cizer[:3]


def _yil(v):
    return v if isinstance(v, int) and 1800 < v < 2200 else None


def detay_donustur(m):
    r = {}
    ti = m.get("title") or {}
    for alan, k in (("native", "n"), ("english", "e"), ("romaji", "r")):
        v = (ti.get(alan) or "").strip()
        if v:
            r[k] = v[:200]
    ey = _yil((m.get("endDate") or {}).get("year"))
    if ey:
        r["ey"] = ey
    y, c = kadro_ayir((m.get("staff") or {}).get("edges"))
    if y:
        r["y"] = y
    if c:
        r["c"] = c
    kar = []
    for e in ((m.get("characters") or {}).get("edges") or [])[:12]:
        nd = (e or {}).get("node") or {}
        nm = ((nd.get("name") or {}).get("full") or "").strip()[:80]
        if not nm:
            continue
        x = [nm, 1 if (e or {}).get("role") == "MAIN" else 0]
        img = ((nd.get("image") or {}).get("medium") or "").strip()
        if img.startswith("https://") and not re.search(r"/default\.(?:jpe?g|png|gif)$", img):
            x.append(img[len(DETAY_IMG):] if img.startswith(DETAY_IMG) else img)
        kar.append(x)
    if kar:
        r["k"] = kar
    return r


def detay_istek(ids, son):
    """Bir paket (en çok 25 kimlik) çeker; hız sınırı ve geçici hatalarda bekleyip yeniden dener."""
    govde = json.dumps({"query": DSORGU, "variables": {"ids": ids}}).encode("utf-8")
    for deneme in range(8):
        bekle = ARA - (time.time() - son[0])
        if bekle > 0:
            time.sleep(bekle)
        son[0] = time.time()
        req = urllib.request.Request(URL, data=govde, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "User-Agent": "Animelog-manga-katalog/2.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                s = int(e.headers.get("Retry-After") or 60) + 1
                print(f"    AniList çok fazla istek dedi, {s} saniye bekleniyor…")
                time.sleep(s)
                continue
            if e.code >= 500:
                s = min(120, 5 * 2 ** deneme)
                print(f"    Sunucu hatası ({e.code}), {s} saniye sonra yeniden denenecek…")
                time.sleep(s)
                continue
            try:
                metin = e.read().decode("utf-8", "replace")
            except Exception:
                metin = ""
            if re.search(r"complex|too many|max(imum)? (query|depth)", metin, re.I):
                raise KarmasikSorgu(metin[:200])
            raise RuntimeError(f"AniList {e.code}: {metin[:300]}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            s = min(120, 5 * 2 ** deneme)
            print(f"    Bağlantı sorunu ({e}), {s} saniye sonra yeniden denenecek…")
            time.sleep(s)
            continue
        veri = d.get("data") or {}
        sayfa = veri.get("Page") if isinstance(veri, dict) else None
        if d.get("errors") and not sayfa:
            metin = str(d["errors"])
            if re.search(r"complex|too many|max(imum)? (query|depth)", metin, re.I):
                raise KarmasikSorgu(metin[:200])
            raise RuntimeError(metin[:300])
        return [m for m in ((sayfa or {}).get("media") or []) if isinstance(m, dict) and isinstance(m.get("id"), int)]
    raise RuntimeError("AniList'e ulaşılamadı; biraz sonra yeniden çalıştır (indirilenler korunuyor).")


def _detay_oku():
    j = oku(DETAY, {})
    if not isinstance(j, dict) or not isinstance(j.get("d"), dict):
        return {}
    img0 = j.get("_img") if isinstance(j.get("_img"), str) else DETAY_IMG
    d = {}
    for k, v in j["d"].items():
        if not (isinstance(k, str) and k.isdigit() and isinstance(v, dict)):
            continue
        if img0 != DETAY_IMG and isinstance(v.get("k"), list):      # ön ek değiştiyse resimleri yeni ön eke göre yaz
            for x in v["k"]:
                if isinstance(x, list) and len(x) > 2 and isinstance(x[2], str) and not x[2].startswith("http"):
                    tam = img0 + x[2]
                    x[2] = tam[len(DETAY_IMG):] if tam.startswith(DETAY_IMG) else tam
        d[k] = v
    return d


def detay_yaz(d, ids):
    yaz(DETAY, {"_v": 1, "_img": DETAY_IMG, "d": {str(i): d[str(i)] for i in ids if str(i) in d}})


def detay_indir(katalog, yeniden=False):
    ids = [r["id"] for r in katalog if isinstance(r, dict) and isinstance(r.get("id"), int)]
    d = {} if yeniden else _detay_oku()
    oz = onb_oku()["oz"]
    for i in ids:
        if i >= MAL_YENI and not d.get(str(i)):
            v = oz.get(str(i - MAL_YENI)) or {}
            d[str(i)] = {k: v[k] for k in ("n", "e", "r", "y", "c") if v.get(k)}
    kalan = [i for i in ids if str(i) not in d]
    print()
    print(f"Ayrıntılar (yazar, çizer, orijinal ad, karakterler): {len(ids)} seri, "
          f"{len(ids) - len(kalan)} tanesi manga-detay-v1.json'da zaten var, {len(kalan)} çekilecek.")
    if not kalan:
        detay_yaz(d, ids)
        print("manga-detay-v1.json güncel.")
        return d
    kuyruk = deque(kalan[i:i + DETAY_PAKET] for i in range(0, len(kalan), DETAY_PAKET))
    toplam, n, son, bas = len(kuyruk), 0, [0.0], time.time()
    try:
        while kuyruk:
            p = kuyruk.popleft()
            try:
                medya = detay_istek(p, son)
            except KarmasikSorgu:
                if len(p) > 1:
                    y = len(p) // 2
                    kuyruk.appendleft(p[y:])
                    kuyruk.appendleft(p[:y])
                    toplam += 1
                    print(f"    AniList sorguyu büyük buldu; paket {len(p)} -> {y} + {len(p) - y} seriye bölündü.")
                    continue
                print(f"    {p[0]} numaralı serinin ayrıntıları alınamadı (sorgu çok büyük); atlandı.")
                d[str(p[0])] = {}
                continue
            gelen = {m["id"]: m for m in medya}
            for i in p:
                d[str(i)] = detay_donustur(gelen[i]) if i in gelen else {}
            n += 1
            if n % 5 == 0:
                detay_yaz(d, ids)
            print(f"  [{n}/{toplam} paket] {sum(1 for i in ids if str(i) in d)}/{len(ids)} seri"
                  f" · {int(time.time() - bas)} sn")
    finally:
        detay_yaz(d, ids)
    dolu = sum(1 for i in ids if d.get(str(i)))
    kar = sum(1 for i in ids if (d.get(str(i)) or {}).get("k"))
    print(f"manga-detay-v1.json yazıldı: {dolu} seri ayrıntılı, {kar} seride karakter var.")
    return d


# ---------------------------------------------------------------- karakter fotoğrafları (Claude sürümü için)
# Claude sayfası dış sitelerdeki resimleri göstermez. --detay, manga-detay-v1.json'daki karakterlerin fotoğraflarını da
# manga-karakter klasörüne indirir (dosya adı AniList'teki adıyla aynı; aynı karakter bir kez iner, olanlar atlanır).
# Claude: Manga > Keşfet kutusunda "Karakter klasörünü seç" ile bu klasör seçilir. Web sitesi fotoğrafları AniList'ten açar.

KARAKTER = os.path.join(HERE, "manga-karakter")
KAR_IS = int(os.environ.get("ANIMELOG_KAR_IS") or 4)          # aynı anda indirilen fotoğraf sayısı
KAR_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")                       # resim sunucusu tarayıcı dışı istemcileri yavaşlatabiliyor


def _kar_ad(url):
    ad = url.split("?")[0].rsplit("/", 1)[-1]
    return ad if re.match(r"^[\w.-]{1,200}\.(?:jpe?g|png|webp|gif)$", ad, re.I) else ""


def karakter_indir(d=None):
    """manga-detay-v1.json'daki karakter fotoğraflarını manga-karakter klasörüne indirir.
    4 iş parçacığı, 15 sn zaman aşımı, tarayıcı gibi başlıklar. 429/403/503'te herkes birlikte bekler (Retry-After ya da
    giderek uzayan bekleme); 404 bir daha denenmez. En geç 10 saniyede bir ilerleme satırı yazar, ilk hataların nedenini gösterir."""
    if d is None:
        d = _detay_oku()
    isler = {}
    for v in d.values():
        for x in (v or {}).get("k") or []:
            if isinstance(x, list) and len(x) > 2 and isinstance(x[2], str) and x[2]:
                url = x[2] if x[2].startswith("https://") else DETAY_IMG + x[2]
                ad = _kar_ad(url)
                if ad:
                    isler.setdefault(ad.lower(), (ad, url))
    os.makedirs(KARAKTER, exist_ok=True)
    var = {f.lower() for f in os.listdir(KARAKTER) if not f.endswith(".tmp") and os.path.getsize(os.path.join(KARAKTER, f)) > 0}
    kalan = [v for k, v in isler.items() if k not in var]
    print()
    print(f"Karakter fotoğrafları: {len(isler)} fotoğraf, {len(isler) - len(kalan)} tanesi zaten var, {len(kalan)} indirilecek (manga-karakter klasörü).")
    if not kalan:
        return
    print(f"  {KAR_IS} paralel indirme; en geç 10 saniyede bir ilerleme yazılır. Durdurmak için Ctrl+C (inenler korunur).")
    kuyruk = deque(kalan)
    kilit = threading.Lock()
    D = {"ok": 0, "hata": 0, "bekle_bitis": 0.0, "ceza": 0, "sebep": [], "son_yaz": time.time(), "dur": False,
         "yasak": 0, "basari_var": False, "kayit": []}
    bas = time.time()
    basliklar = {"User-Agent": KAR_UA, "Referer": "https://anilist.co/", "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                 "Accept-Language": "en-US,en;q=0.9"}

    def ilerleme(zorla=False):
        simdi = time.time()
        if not zorla and simdi - D["son_yaz"] < 10 and (D["ok"] + D["hata"]) % 50:
            return
        D["son_yaz"] = simdi
        bitti = D["ok"] + D["hata"]
        hiz = D["ok"] / max(1.0, simdi - bas)
        ek = f" · {int(D['bekle_bitis'] - simdi)} sn bekleniyor (sunucu yavaşlattı)" if D["bekle_bitis"] > simdi else ""
        print(f"  {bitti}/{len(kalan)} · inen {D['ok']} · hata {D['hata']} · kalan {len(kalan) - bitti} · {hiz:.1f}/sn{ek}", flush=True)

    def bir(ad, url):
        """1 = indi, 0 = kalıcı hata, None = yeniden denenecek"""
        req = urllib.request.Request(url, headers=basliklar)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                veri = r.read()
            if len(veri) < 100:
                return 0, "boş dosya"
            yol = os.path.join(KARAKTER, ad)
            with open(yol + ".tmp", "wb") as f:
                f.write(veri)
            os.replace(yol + ".tmp", yol)
            return 1, ""
        except urllib.error.HTTPError as e:
            if e.code == 404 or e.code == 410:
                return 0, f"HTTP {e.code} (AniList'te bu resim yok)"
            if e.code in (403, 429, 503, 502, 500, 504):
                ra = e.headers.get("Retry-After") if e.headers else None
                try:
                    ra = int(ra)
                except (TypeError, ValueError):
                    ra = None
                return None, (e.code, ra)
            return 0, f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            return None, ("ag", str(getattr(e, "reason", e))[:80])

    def ornek(ad, metin):
        if len(D["sebep"]) < 5:
            D["sebep"].append(metin)
            print(f"    Hata örneği: {ad} → {metin}", flush=True)

    def isci():
        while not D["dur"]:
            with kilit:
                if not kuyruk:
                    return
                ad, url = kuyruk.popleft()
            for deneme in range(6):
                if D["dur"]:
                    return
                with kilit:
                    w = D["bekle_bitis"] - time.time()
                if w > 0:
                    time.sleep(w)
                sonuc, bilgi = bir(ad, url)
                if sonuc is not None:
                    break
                kod, ek = bilgi
                yavas = kod in (403, 429, 503)
                with kilit:
                    if yavas:
                        D["ceza"] = min(D["ceza"] + 1, 6)
                        sure = ek if isinstance(ek, int) and ek > 0 else min(120, 5 * 2 ** (D["ceza"] - 1))
                        if kod == 403 and not D["basari_var"]:
                            sure = 5                         # hiç inmeden gelen 403'te uzun bekleme yok; 12'de durulur
                        D["bekle_bitis"] = max(D["bekle_bitis"], time.time() + min(sure, 300))
                        if kod == 403 and not D["basari_var"]:
                            D["yasak"] += 1
                            if D["yasak"] >= 12:
                                D["dur"] = True
                    if deneme == 0:
                        ornek(ad, f"HTTP {kod}, yeniden denenecek" if isinstance(kod, int) else f"bağlantı sorunu ({ek}), yeniden denenecek")
                if not yavas:
                    if deneme >= 2:                          # zaman aşımı / bağlantı hatası: en çok 3 deneme
                        sonuc, bilgi = 0, f"bağlantı sorunu ({ek})"
                        break
                    time.sleep(3 * (deneme + 1))
            else:
                sonuc, bilgi = 0, "sunucu 6 denemede de yavaşlattı"
            if D["dur"] and sonuc is None:
                return
            with kilit:
                if sonuc == 1:
                    D["ok"] += 1
                    D["basari_var"] = True
                    if D["ok"] % 20 == 0:
                        D["ceza"] = max(0, D["ceza"] - 1)
                else:
                    D["hata"] += 1
                    D["kayit"].append(f"{ad}\t{bilgi}")
                    ornek(ad, str(bilgi))
                ilerleme()

    isciler = [threading.Thread(target=isci, daemon=True) for _ in range(KAR_IS)]
    for t in isciler:
        t.start()
    try:
        while any(t.is_alive() for t in isciler):
            for t in isciler:
                t.join(timeout=1)
            with kilit:
                ilerleme()
    except KeyboardInterrupt:
        D["dur"] = True
        print("\n  Durduruluyor… (inen fotoğraflar korunuyor; yeniden çalıştırınca kalanlar iner)")
        for t in isciler:
            t.join(timeout=20)
        raise
    finally:
        if D["kayit"]:
            try:
                with open(os.path.join(HERE, "karakter-hata.log"), "w", encoding="utf-8") as f:
                    f.write("\n".join(D["kayit"]) + "\n")
            except OSError:
                pass
    ilerleme(True)
    if D["yasak"] >= 12:
        print("  AniList'in resim sunucusu bu bilgisayardan gelen istekleri reddediyor (HTTP 403).")
        print("  Biraz bekleyip (en az 15-30 dakika) 3-Karakter-indir.bat'ı yeniden çalıştır; inenler korunur.")
        return
    print(f"  Bitti: {D['ok']} fotoğraf indi, {D['hata']} tanesi inmedi ({int(time.time() - bas)} sn).")
    if D["hata"]:
        print("  İnmeyenler karakter-hata.log dosyasında. Yeniden çalıştırınca yalnızca eksikler denenir.")


def detay_calistir(katalog, yeniden=False):
    d = detay_indir(katalog, yeniden)
    if "--foto-yok" not in sys.argv:
        karakter_indir(d)
        print(f"\nFotoğraf klasörü: {KARAKTER}")
        print("Bu klasör yalnızca Claude sürümü içindir (Karakter klasörü); web sitesi fotoğrafları internetten açar.")
    return 0


# ---------------------------------------------------------------- MyAnimeList merkezli katalog (0-Deneme.bat, 1-Veri-cek.bat)
# Havuz   : MAL popülerlik listesinin ilk 2.400 uygun serisi + MAL puan listesinin ilk 500 uygun serisi.
#           Uygun = Manga, Manhwa ya da Manhua. Novel, Light Novel, One-shot, Doujinshi, yetişkin ve henüz yayımlanmamış
#           seriler sayılmaz; yerlerine sıradaki geçer.
# Kaynak  : resmi MAL API v2 (Client ID gerekir). Yanıt vermezse yedek: Jikan (anahtarsız, resmi değil).
# Eşleşme : yalnızca kimlikle (AniList kaydındaki idMal). Ad benzerliği hiçbir şeyi eşleştirmez, yalnızca rapora yazılır.
# Koruma  : katalogdaki hiçbir seri silinmez; ad, format, tür ve kapak adresi değişmez; bölüm ve cilt sayısı küçülmez.
# Alanlar : "pop" MAL okur sayısı, "mal" MAL kimliği, "puan" + "mp":1 MAL puanı, "alp"/"alpu" AniList'in kendi değerleri.
#           MAL puanı olmayan seride "puan" AniList'inkidir ve "mp" yazılmaz; MAL kaydı olmayanda "mal" da yazılmaz.

MAL_API = (os.environ.get("ANIMELOG_MAL_API") or "https://api.myanimelist.net/v2").rstrip("/")
JIKAN = (os.environ.get("ANIMELOG_JIKAN_URL") or "https://api.jikan.moe/v4").rstrip("/")
MAL_KIMLIK_DOSYA = os.path.join(HERE, "mal_client_id.txt")          # yalnızca bu klasörde durur
MAL_ONB = os.path.join(HERE, "manga-mal-onbellek.json")
KORUNAN_DOSYA = os.path.join(HERE, "korunan-kimlikler.json")        # 22.12.2026'daki 2.350 serinin kimlikleri
YEDEK = os.path.join(HERE, "yedek")
RAPOR = os.path.join(HERE, "rapor")
HEDEF_POP = int(os.environ.get("ANIMELOG_HEDEF_POP") or 2400)
HEDEF_PUAN = int(os.environ.get("ANIMELOG_HEDEF_PUAN") or 500)
MAL_ARA = float(os.environ.get("ANIMELOG_MAL_ARA") or 1.1)          # MAL API istekleri arası bekleme (saniye)
JIKAN_ARA = float(os.environ.get("ANIMELOG_JIKAN_ARA") or 1.3)      # Jikan sınırı: dakikada 60, saniyede 3
CARPAN = float(os.environ.get("ANIMELOG_BEKLE_CARPAN") or 1)        # yalnızca testler için
LISTE_TAZE = 12 * 3600                                              # yarıda kalan listeye bu süre içinde devam edilir
TEK_TAZE = 7 * 86400                                                # tek tek sorulan seriler bu süre yeniden sorulmaz
SATIR_SINIR = 9000                                                  # bir listede okunacak en fazla satır
MAL_YENI = 900000000                                                # AniList'te olmayan serilerin kimlik başlangıcı
UCTUR = ("manga", "manhwa", "manhua")
TUR_AD = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua", "novel": "Novel", "light_novel": "Light Novel",
          "one_shot": "One-shot", "doujinshi": "Doujinshi", "oel": "OEL"}
MAL_ALAN = ("id,title,main_picture,alternative_titles,start_date,mean,num_list_users,nsfw,media_type,status,"
            "num_volumes,num_chapters,genres")
MAL_DUR = {"finished": "FINISHED", "discontinued": "FINISHED", "currently_publishing": "RELEASING", "publishing": "RELEASING",
           "on_hiatus": "HIATUS", "not_yet_published": "YOK"}
# MAL tür adları -> sitenin tür harfleri (yalnızca AniList'te olmayan yeni seriler için)
MAL_TURLER = {"Suspense": "t", "Time Travel": "Z", "Harem": "H", "Reverse Harem": "H", "Idols (Female)": "I", "Idols (Male)": "I",
              "Organized Crime": "C", "Gourmet": "y", "Mahou Shoujo": "L", "Video Game": "G", "High Stakes Game": "G",
              "Strategy Game": "G", "Combat Sports": "s", "Team Sports": "s"}
MAL_TURLER = {**TUR, **ETIKET, **MAL_TURLER}
YETISKIN_TUR = {"Hentai", "Erotica"}
MSORGU = "query($ids:[Int]){Page(page:1,perPage:50){pageInfo{hasNextPage} media(id_in:$ids,type:MANGA){id idMal}}}"
MSORGU_EKLE = """query($ids:[Int],$p:Int){Page(page:$p,perPage:50){pageInfo{hasNextPage}
media(idMal_in:$ids,type:MANGA,sort:POPULARITY_DESC){
id idMal isAdult format title{romaji english native} synonyms countryOfOrigin startDate{year} chapters volumes status
averageScore meanScore popularity genres tags{name rank isMediaSpoiler} coverImage{large extraLarge} description(asHtml:false)}}}"""


class MalYok(Exception):
    """Kaynak şu an yanıt vermiyor."""


class MalKimlik(Exception):
    """MAL, Client ID'yi kabul etmedi."""


def _uyu(s):
    time.sleep(max(0, s * CARPAN))


def nokta(n):
    return f"{int(n):,}".replace(",", ".")


# ---------- MAL Client ID

def mal_kimlik_oku():
    """(kimlik, nereden) — ortam değişkeni ya da araclar\\mal_client_id.txt."""
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if k:
        return k, "ortam"
    try:
        with open(MAL_KIMLIK_DOSYA, encoding="utf-8-sig") as f:
            k = f.read().strip()
        return (k, "dosya") if k else (None, None)
    except OSError:
        return None, None


def _etkilesim():
    return bool(sys.stdin and sys.stdin.isatty())


def sor_eh(metin):
    """E/H sorusu. Boş Enter kabul edilmez (yanlışlıkla onay olmasın)."""
    while True:
        try:
            c = input(metin + " (E/H): ").strip().lower()
        except EOFError:
            return False
        if c in ("e", "evet", "y", "yes"):
            return True
        if c in ("h", "hayir", "hayır", "n", "no"):
            return False


class _YonlendirmeYok(urllib.request.HTTPRedirectHandler):
    """Client ID başka bir adrese taşınmasın diye yönlendirmeler izlenmez."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_MAL_AC = urllib.request.build_opener(_YonlendirmeYok)
_MAL_KIMLIK = [None]
_SON = {"mal": [0.0], "jikan": [0.0], "al": [0.0]}


def _json_al(url, kaynak, baslik):
    """GET isteği; hız sınırında ve geçici hatada bekleyip yeniden dener. 404'te None döner."""
    ara, son = (MAL_ARA if kaynak == "mal" else JIKAN_ARA), _SON[kaynak]
    ad = "MAL" if kaynak == "mal" else "Jikan"
    neden, hata = "yanıt yok", 0
    for i in range(12):
        bekle = ara - (time.time() - son[0])
        if bekle > 0:
            _uyu(bekle)
        son[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Animelog-manga-katalog/4.0", **baslik})
            with (_MAL_AC.open(req, timeout=60) if kaynak == "mal" else urllib.request.urlopen(req, timeout=60)) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            try:
                metin = e.read(2000).decode("utf-8", "replace")
            except Exception:
                metin = ""
            if kaynak == "mal" and (e.code == 401 or (e.code in (400, 403) and re.search(r"client", metin, re.I))):
                raise MalKimlik(f"HTTP {e.code}")
            neden = f"HTTP {e.code}"
            if e.code != 429 and e.code != 403 and e.code < 500:
                break
            hata += 1
            if hata > (6 if e.code == 429 else 3):
                break
            try:
                s = int((e.headers.get("Retry-After") if e.headers else 0) or 0)
            except ValueError:
                s = 0
            s = min(300, s + 1 if s > 0 else (30 * 2 ** (hata - 1) if e.code == 403 else 5 * 2 ** (hata - 1)))
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError, OSError) as e:
            hata += 1
            neden = str(getattr(e, "reason", e))[:80]
            if hata > 3:
                break
            s = 4 * 2 ** (hata - 1)
        print(f"    {ad} beklememizi istedi ({neden}), {s} saniye…", flush=True)
        _uyu(s)
    raise MalYok(neden)


def mal_api(yol, **p):
    return _json_al(f"{MAL_API}/{yol}?{urllib.parse.urlencode(p)}", "mal", {"X-MAL-CLIENT-ID": _MAL_KIMLIK[0] or ""})


def mal_kimlik_dene(k):
    """Kimliği tek satırlık bir istekle dener. True: çalışıyor, False: reddedildi. Ulaşılamazsa MalYok."""
    _MAL_KIMLIK[0] = k
    try:
        d = mal_api("manga/ranking", ranking_type="manga", limit=1)
        if not isinstance(d, dict) or not d.get("data"):
            raise MalYok("beklenmeyen yanıt")
        return True
    except MalKimlik:
        _MAL_KIMLIK[0] = None
        return False


def kaynak_sec(zorla_jikan=False):
    """'mal', 'jikan' ya da None (kullanıcı vazgeçti)."""
    if zorla_jikan:
        print("Kaynak: Jikan (yedek).")
        return "jikan"
    k, nereden = mal_kimlik_oku()
    try:
        if k:
            if mal_kimlik_dene(k):
                print("Kaynak: resmi MyAnimeList API (Client ID çalışıyor).")
                return "mal"
            print("MAL, kayıtlı Client ID'yi kabul etmedi." +
                  (" MAL_CLIENT_ID ortam değişkenini düzelt." if nereden == "ortam" else ""))
        if _etkilesim():
            print("\nMAL Client ID gerekiyor. Nasıl alınacağı KURULUM-OKU.txt dosyasında 5 adımda yazıyor.")
            for _ in range(3):
                try:
                    k = input("Client ID'yi yapıştırıp Enter'a bas (boş bırakırsan yedek kaynak Jikan sorulur): ").strip().strip("\"'")
                except EOFError:
                    k = ""
                if not k:
                    break
                if not re.match(r"^[0-9A-Za-z]{16,80}$", k):
                    print("  Bu bir Client ID'ye benzemiyor (yalnızca harf ve rakamdan oluşur, genelde 32 karakterdir).")
                    continue
                if mal_kimlik_dene(k):
                    with open(MAL_KIMLIK_DOSYA, "w", encoding="utf-8") as f:
                        f.write(k + "\n")
                    print("  Client ID çalışıyor. araclar\\mal_client_id.txt dosyasına kaydedildi; public klasörüne hiçbir zaman kopyalanmaz.")
                    return "mal"
                print("  MAL bu Client ID'yi kabul etmedi. Kopyalarken eksik kalmış olabilir.")
    except MalYok as e:
        print(f"Resmi MAL API şu an yanıt vermiyor ({e}). Yedek kaynağa (Jikan) geçiliyor.")
        return "jikan"
    if _etkilesim() and sor_eh("Client ID olmadan yedek kaynak Jikan kullanılsın mı? Daha yavaştır, 5-25 dakika sürer."):
        return "jikan"
    print("Client ID olmadan devam edilmedi. Hiçbir dosya değişmedi.")
    return None


# ---------- MAL / Jikan kaydını ortak biçime çevirme

def _sayi0(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def _metin(v, n=200):
    return re.sub(r"\s+", " ", v).strip()[:n] if isinstance(v, str) else ""


def _tur_harf(adlar):
    return "".join(dict.fromkeys(MAL_TURLER[g] for g in adlar if g in MAL_TURLER))[:20]


def _kisalt(x):
    """Uygun olmayan türlerde yalnızca rapor için gerekenler saklanır."""
    return x if x["tur"] in UCTUR else {k: x[k] for k in ("id", "ad", "tur", "uye", "puan")}


def mal_satir(n):
    if not isinstance(n, dict) or not _sayi0(n.get("id")) or not _metin(n.get("title")):
        return None
    alt = n.get("alternative_titles") if isinstance(n.get("alternative_titles"), dict) else {}
    pic = n.get("main_picture") if isinstance(n.get("main_picture"), dict) else {}
    gen = [g.get("name") for g in n.get("genres") or [] if isinstance(g, dict)]
    yil = re.match(r"^(\d{4})", str(n.get("start_date") or ""))
    puan = n.get("mean")
    tur = str(n.get("media_type") or "")
    return _kisalt({"id": n["id"], "ad": _metin(n["title"]), "en": _metin(alt.get("en")), "ja": _metin(alt.get("ja")),
                    "es": [_metin(s) for s in (alt.get("synonyms") or []) if _metin(s)][:8], "tur": tur,
                    "cilt": _sayi0(n.get("num_volumes")), "bol": _sayi0(n.get("num_chapters")), "yil": int(yil.group(1)) if yil else None,
                    "dur": MAL_DUR.get(str(n.get("status") or ""), ""), "uye": _sayi0(n.get("num_list_users")) or 0,
                    "puan": round(float(puan), 2) if isinstance(puan, (int, float)) and 0 < puan <= 10 else None,
                    "img": str(pic.get("large") or pic.get("medium") or ""),
                    "yet": 2 if n.get("nsfw") == "black" or YETISKIN_TUR & set(gen) else 1 if n.get("nsfw") == "gray" else 0,
                    "tl": _tur_harf(gen)})


def jikan_satir(x):
    if not isinstance(x, dict) or not _sayi0(x.get("mal_id")) or not _metin(x.get("title")):
        return None
    gen = [g.get("name") for k in ("genres", "explicit_genres", "themes", "demographics") for g in x.get(k) or [] if isinstance(g, dict)]
    fr = (((x.get("published") or {}).get("prop") or {}).get("from") or {}).get("year")
    puan = x.get("score")
    jpg = (x.get("images") or {}).get("jpg") or {}
    return _kisalt({"id": x["mal_id"], "ad": _metin(x["title"]), "en": _metin(x.get("title_english")), "ja": _metin(x.get("title_japanese")),
                    "es": [_metin(s) for s in (x.get("title_synonyms") or []) if _metin(s)][:8],
                    "tur": str(x.get("type") or "").lower().replace("-", "_").replace(" ", "_"),
                    "cilt": _sayi0(x.get("volumes")), "bol": _sayi0(x.get("chapters")), "yil": fr if isinstance(fr, int) else None,
                    "dur": MAL_DUR.get(str(x.get("status") or "").lower().replace(" ", "_"), ""), "uye": _sayi0(x.get("members")) or 0,
                    "puan": round(float(puan), 2) if isinstance(puan, (int, float)) and 0 < puan <= 10 else None,
                    "img": str(jpg.get("large_image_url") or jpg.get("image_url") or ""),
                    "yet": 2 if YETISKIN_TUR & set(gen) else 0, "tl": _tur_harf(gen)})


# ---------- önbellek (kaldığı yerden devam)

def onb_oku():
    j = oku(MAL_ONB, {})
    j = j if isinstance(j, dict) and j.get("v") == 2 else {}
    o = {"v": 2}
    for k in ("id", "tek", "al", "oz", "L"):
        o[k] = j[k] if isinstance(j.get(k), dict) else {}
    o["id_t"] = j.get("id_t") if isinstance(j.get("id_t"), int) else 0
    return o


def onb_yaz(o):
    yaz(MAL_ONB, o)


LISTE_AD = {"pop": "popülerlik", "puan": "puan", "manhwa": "manhwa", "manhua": "manhua"}


def liste_sayfa(o, kaynak, ad, n):
    """Listenin n. sayfası: (satırlar, son sayfa mı). Okunmuş sayfa önbellekten gelir."""
    K = o["L"].setdefault(kaynak, {"t": int(time.time()), "s": {}})
    S = K["s"].setdefault(ad, {})
    if str(n) in S:
        return S[str(n)]["r"], S[str(n)]["son"]
    if kaynak == "mal":
        d = mal_api("manga/ranking", ranking_type={"pop": "bypopularity", "puan": "all"}.get(ad, ad), limit=500, offset=n * 500,
                    nsfw="true", fields=MAL_ALAN)
        ham = (d or {}).get("data")
        if not isinstance(ham, list):
            raise MalYok("beklenmeyen yanıt")
        R = [mal_satir((x or {}).get("node")) for x in ham]
        son = not ((d.get("paging") or {}).get("next")) or not ham
    else:
        p = {"page": n + 1, "limit": 25}
        if ad == "pop":
            p["filter"] = "bypopularity"
        elif ad != "puan":
            p["type"] = ad
        d = _json_al(f"{JIKAN}/top/manga?{urllib.parse.urlencode(p)}", "jikan", {})
        ham = (d or {}).get("data")
        if not isinstance(ham, list):
            raise MalYok("beklenmeyen yanıt")
        R = [jikan_satir(x) for x in ham]
        son = not ((d.get("pagination") or {}).get("has_next_page")) or not ham
    iyi = [r for r in R if r]
    if (n == 0 and not iyi) or len(iyi) < len(R) * .8 or sum(1 for r in iyi if r["tur"]) < len(iyi) * .8:
        raise MalYok(f"{LISTE_AD[ad]} listesinin {n + 1}. sayfası eksik geldi")
    S[str(n)] = {"r": iyi, "son": son}
    onb_yaz(o)
    return iyi, son


class Liste:
    """Gerektikçe yeni sayfa okuyan, tekrar eden kayıtları ayıklayan MAL listesi."""
    def __init__(self, o, kaynak, ad):
        self.o, self.kaynak, self.ad, self.n, self.son, self.r, self._g, self._t = o, kaynak, ad, 0, False, [], set(), 0.0

    def ilerlet(self):
        if self.son or len(self.r) >= SATIR_SINIR:
            return False
        R, self.son = liste_sayfa(self.o, self.kaynak, self.ad, self.n)
        self.n += 1
        for x in R:
            if x["id"] not in self._g:
                self._g.add(x["id"])
                self.r.append(x)
        if time.time() - self._t > 8 or self.kaynak == "mal":
            self._t = time.time()
            print(f"  {LISTE_AD[self.ad]} listesi: {nokta(len(self.r))} seri okundu", flush=True)
        return True


# ---------- AniList

def al_sorgu(sorgu, degisken):
    """AniList'e sorar; hız sınırında bekler. Döner: (media listesi, devamı var mı). Eksik yanıt hata sayılır."""
    govde = json.dumps({"query": sorgu, "variables": degisken}).encode("utf-8")
    son = _SON["al"]
    for deneme in range(8):
        bekle = ARA - (time.time() - son[0])
        if bekle > 0:
            _uyu(bekle)
        son[0] = time.time()
        req = urllib.request.Request(URL, data=govde, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "Animelog-manga-katalog/4.0"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise RuntimeError(f"AniList {e.code}")
            try:
                s = int((e.headers.get("Retry-After") if e.headers else 0) or 0)
            except ValueError:
                s = 0
            s = s + 1 if s > 0 else min(120, 5 * 2 ** deneme)
            print(f"    AniList beklememizi istedi ({e.code}), {s} saniye…", flush=True)
            _uyu(s)
            continue
        except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError, OSError) as e:
            s = min(120, 5 * 2 ** deneme)
            print(f"    AniList bağlantı sorunu ({str(e)[:80]}), {s} saniye sonra yeniden denenecek…", flush=True)
            _uyu(s)
            continue
        sayfa = ((d.get("data") or {}).get("Page") or {}) if isinstance(d, dict) else {}
        if not isinstance(sayfa.get("media"), list) or d.get("errors"):
            if deneme < 3:
                _uyu(5 * 2 ** deneme)
                continue
            raise RuntimeError(str(d.get("errors") if isinstance(d, dict) else d)[:300])
        return ([m for m in sayfa["media"] if isinstance(m, dict) and isinstance(m.get("id"), int)],
                bool((sayfa.get("pageInfo") or {}).get("hasNextPage")))
    raise RuntimeError("AniList'e ulaşılamadı")


def mal_kimlikleri(katalog, o, taze):
    """Katalogdaki her serinin MAL kimliği {AniList id: MAL id ya da 0}. Yeni bir turda MAL kaydı olmayanlar yeniden sorulur."""
    K = o["id"]
    if taze and time.time() - (o.get("id_t") or 0) > 30 * 86400:       # AniList bağlantıları düzeltilmiş olabilir: ayda bir hepsi yenilenir
        K.clear()
        o["id_t"] = int(time.time())
    for r in katalog:
        if r["id"] >= MAL_YENI:
            K[str(r["id"])] = r["id"] - MAL_YENI
    eksik = [r["id"] for r in katalog if not K.get(str(r["id"])) and (taze or str(r["id"]) not in K)]
    if eksik:
        print(f"Katalogdaki {nokta(len(eksik))} serinin MAL kimliği AniList'ten soruluyor ({(len(eksik) + 49) // 50} istek)…", flush=True)
    for i in range(0, len(eksik), 50):
        p = eksik[i:i + 50]
        gelen = {m["id"]: m.get("idMal") for m in al_sorgu(MSORGU, {"ids": p})[0]}
        for k in p:
            K[str(k)] = _sayi0(gelen.get(k)) or 0
        onb_yaz(o)
    return K


def al_getir(o, mids):
    """MAL kimlikleriyle AniList kayıtlarını getirir; o['al'][mid] = kayıt ya da 0 (AniList'te yok).
    AniList yanıt vermezse hata verir: ulaşılamayan bir seri 'AniList'te yok' sayılmaz."""
    A = o["al"]

    def sor(p):
        bulunan, s = {}, 1
        while True:
            L, devam = al_sorgu(MSORGU_EKLE, {"ids": p, "p": s})
            for m in L:
                if m.get("idMal") in p and m["idMal"] not in bulunan:      # sıra AniList popülerliği: ilk gelen asıl kayıttır
                    bulunan[m["idMal"]] = m
            if not devam or s >= 5:
                return bulunan
            s += 1
    mids = [m for m in mids if str(m) not in A]
    if len(mids) > 50:
        print(f"Katalogda olmayan {nokta(len(mids))} serinin kapak ve konusu AniList'ten alınıyor ({(len(mids) + 44) // 45} istek)…", flush=True)
    yok = []
    for i in range(0, len(mids), 45):
        p = mids[i:i + 45]
        b = sor(p)
        for m, v in b.items():
            A[str(m)] = v
        yok += [m for m in p if m not in b]
        onb_yaz(o)
    for i in range(0, len(yok), 10):                       # bulunamayanlar küçük paketlerle bir kez daha sorulur
        p = yok[i:i + 10]
        b = sor(p)
        for m in p:
            A[str(m)] = b.get(m, 0)
        onb_yaz(o)


# ---------- havuz

def ad_norm(s):
    s = _ud.normalize("NFKD", str(s or "").lower())
    return re.sub(r"[\W_]+", "", "".join(c for c in s if not _ud.combining(c)))


def havuz_kur(o, kaynak, katalog, kimlik):
    """İki listeden uygun serileri seçer. Döner: (seçilen MAL satırları, eklenecek MAL kimlikleri, rapor verisi)."""
    asil = {}                                          # MAL kimliği -> katalog satırı (birden çoksa AniList'te en popüler olan)
    for r in katalog:
        m = kimlik.get(str(r["id"])) or 0
        if m and (m not in asil or (r.get("alp", r.get("pop")) or 0) > (asil[m].get("alp", asil[m].get("pop")) or 0)):
            asil[m] = r
    idler = {r["id"]: r for r in katalog}
    malsiz = {}                                        # MAL kaydı bağlı olmayan katalog serilerinin adları
    for r in katalog:
        if not kimlik.get(str(r["id"])):
            for a in (r.get("ad"), r.get("al")):
                if ad_norm(a):
                    malsiz.setdefault((r["fmt"], ad_norm(a)), r)
    atlanan, supheli = {}, {}

    def engel(x):
        """Seri havuza giremiyorsa nedeni; girebiliyorsa ''; AniList bilgisi bekleniyorsa None."""
        if x["tur"] not in UCTUR:
            return TUR_AD.get(x["tur"], x["tur"] or "Türü belirsiz")
        if x["id"] in asil:                            # zaten katalogda: ayrıca denetlenmez
            return ""
        if x["yet"] == 2:
            return "Yetişkin"
        if x["dur"] == "YOK":
            return "Yayımlanmamış"
        if str(x["id"]) not in o["al"]:
            return None
        m = o["al"][str(x["id"])]
        if m:
            return "Yetişkin" if m.get("isAdult") else ""
        if x["yet"]:                                   # AniList'te yok ve MAL "olası yetişkin" diyor: tek kaynak bu, alınmaz
            return "Yetişkin"
        return ""

    def topla(ad, hedef):
        L, sec = Liste(o, kaynak, ad), []
        if not hedef:
            return sec, 0
        L.ilerlet()
        while True:
            sec, bekleyen, son_i = [], [], 0
            for i, x in enumerate(L.r):
                e = engel(x)
                if e is None:
                    bekleyen.append(x["id"])
                elif e:
                    continue
                sec.append(x)
                if len(sec) >= hedef:
                    son_i = i + 1
                    break
            if len(sec) < hedef and L.ilerlet():
                continue
            if bekleyen:
                al_getir(o, bekleyen)
                continue
            if len(sec) < hedef * .98:                 # liste beklenenden kısa: yarım veriyle katalog kurulmaz
                raise MalYok(f"{LISTE_AD[ad]} listesinde yalnızca {len(sec)} uygun seri bulundu, {hedef} bekleniyordu")
            son_i = son_i or len(L.r)
            for x in L.r[:son_i]:
                e = engel(x)
                if e:
                    atlanan.setdefault(e, {})[x["id"]] = x
            return sec, son_i

    pop, pop_n = topla("pop", HEDEF_POP)
    puan, puan_n = topla("puan", HEDEF_PUAN)
    secili = {x["id"]: x for x in puan}
    secili.update({x["id"]: x for x in pop})
    ekle = []
    for x in list(pop) + [x for x in puan if x["id"] not in {p["id"] for p in pop}]:
        if x["id"] in asil:
            continue
        m = o["al"].get(str(x["id"]))
        if m and m["id"] in idler:                     # AniList kaydı katalogda var ama MAL bağlantısı eksikmiş: bağlanır
            if not kimlik.get(str(m["id"])):           # başka bir MAL kaydına bağlıysa var olan bağlantı bozulmaz
                kimlik[str(m["id"])] = x["id"]
                asil[x["id"]] = idler[m["id"]]
            continue
        if not m:
            ayni = next((malsiz[(x["tur"], ad_norm(a))] for a in [x["ad"], x["en"], *x["es"]] if (x["tur"], ad_norm(a)) in malsiz), None)
            if ayni:                                   # aynı adlı seri zaten katalogda: ikinci kart açılmaz, rapora yazılır
                supheli[x["id"]] = (x, ayni)
                continue
        ekle.append(x["id"])
    puan_ek = sum(1 for x in puan if x["id"] not in {p["id"] for p in pop})
    return secili, ekle, asil, {"pop": len(pop), "pop_n": pop_n, "puan": len(puan), "puan_n": puan_n, "puan_ek": puan_ek,
                                "atlanan": atlanan, "supheli": supheli}


def tek_sor(kaynak, mid):
    if kaynak == "mal":
        d = mal_api(f"manga/{mid}", fields=MAL_ALAN)
        return mal_satir(d) if d else 0
    d = _json_al(f"{JIKAN}/manga/{mid}", "jikan", {})
    return jikan_satir((d or {}).get("data")) if d else 0


def kalanlari_sor(o, kaynak, katalog, asil, bilgi):
    """Havuz dışında kalan eski serilerin MAL verisi: önce manhwa/manhua listeleri, kalanlar tek tek. Döner: sorulamayan kimlikler."""
    simdi = time.time()

    def eksikler():
        return {m: r for m, r in asil.items() if m not in bilgi and not (str(m) in o["tek"] and simdi - o["tek"][str(m)][1] < TEK_TAZE)}
    for ad in ("manhwa", "manhua"):
        ek = {m for m, r in eksikler().items() if r["fmt"] == ad}
        if len(ek) < 30:
            continue
        L, bos, az = Liste(o, kaynak, ad), 0, (8 if kaynak == "mal" else 2)
        print(f"{nokta(len(ek))} eski {ad} için MAL {ad} listesi okunuyor…", flush=True)
        try:
            while ek and bos < 2 and L.ilerlet():
                bul = [x for x in L.r if x["id"] in ek]
                for x in bul:
                    bilgi[x["id"]] = x
                    ek.discard(x["id"])
                bos = bos + 1 if len(bul) < az else 0
        except MalYok as e:
            print(f"    {ad} listesi şu an okunamadı ({e}); seriler tek tek sorulacak.")
    kalan, alinamadi = sorted(eksikler()), set()
    if kalan:
        dk = max(1, round(len(kalan) * (MAL_ARA if kaynak == "mal" else JIKAN_ARA) / 60))
        print(f"Listelerde çıkmayan {nokta(len(kalan))} eski seri MAL'den tek tek soruluyor (en az {dk} dakika).")
        print("İstediğin an kapatabilirsin; yeniden çalıştırınca kaldığı yerden devam eder.", flush=True)
    t = time.time()
    for i, m in enumerate(kalan, 1):
        try:
            x = tek_sor(kaynak, m)
        except MalYok as e:
            print(f"    MAL şu an yanıt vermiyor ({e}). Kalan {len(kalan) - i + 1} seri eski değerleriyle kalacak.")
            alinamadi = set(kalan[i - 1:])
            break
        o["tek"][str(m)] = [x or 0, int(time.time())]
        if i % 25 == 0:
            onb_yaz(o)
        if time.time() - t > 10 or i == len(kalan):
            t = time.time()
            print(f"  {i}/{len(kalan)} seri", flush=True)
    onb_yaz(o)
    for m in asil:
        t_ = o["tek"].get(str(m))
        if m not in bilgi and t_ and t_[0]:
            bilgi[m] = t_[0]
    return alinamadi


# ---------- AniList'te olmayan (ya da konusu/kapağı eksik) yeni seriler: ayrıntı MAL'den

def ozet_temizle(t):
    if not isinstance(t, str):
        return ""
    t = re.split(r"\n\s*(?:Included one-?shots?|Volume \d+ (?:one-?shots?|includes?))\b", t.replace("\r", ""), maxsplit=1, flags=re.I)[0]
    t = re.sub(r"\[\s*Written by MAL Rewrite\s*\]", "", t, flags=re.I).strip()
    return "" if re.match(r"^(?:No synopsis|This entry (?:currently )?(?:has no|doesn't have) synopsis|Looking for (?:information|synopsis))", t, re.I) else t


def ayrinti_sor(o, kaynak, mid):
    """{s: konu, img, n, e, r, y, c}: MAL'in tek seri sayfasından. Önbellekte varsa yeniden sorulmaz."""
    if str(mid) in o["oz"]:
        return o["oz"][str(mid)]
    if kaynak == "mal":
        d = mal_api(f"manga/{mid}", fields="synopsis,main_picture,alternative_titles,authors{first_name,last_name}")
        if d is None:
            return {}
        x = mal_satir({**d, "media_type": "manga"}) or {}
        kisi = [(_metin(" ".join(filter(None, [(a.get("node") or {}).get("first_name"), (a.get("node") or {}).get("last_name")])), 80),
                 str(a.get("role") or "")) for a in d.get("authors") or [] if isinstance(a, dict)]
        oz = d.get("synopsis")
    else:
        j = _json_al(f"{JIKAN}/manga/{mid}", "jikan", {})
        d = (j or {}).get("data")
        if not isinstance(d, dict):
            return {}
        x = jikan_satir({**d, "type": "Manga"}) or {}
        kisi = [(_metin(" ".join(reversed(str(a.get("name") or "").split(", "))), 80), "Story & Art") for a in d.get("authors") or [] if isinstance(a, dict)]
        oz = d.get("synopsis")
    y = [k for k, rol in kisi if k and (re.search(r"story", rol, re.I) or not rol)][:3]
    c = [k for k, rol in kisi if k and (re.search(r"\bart\b", rol, re.I) or not rol)][:3]
    v = {"s": ozet_temizle(oz), "img": x.get("img") or "", "n": x.get("ja") or "", "e": x.get("en") or "", "r": x.get("ad") or ""}
    v.update({k: L for k, L in (("y", y), ("c", c)) if L})
    o["oz"][str(mid)] = v
    onb_yaz(o)
    return v


def _bos_kapak(url):
    return not url or bool(re.search(r"/(?:default|qm_50|na\.gif|questionmark)[\w.]*(?:\.(?:jpe?g|png|gif))?$", url, re.I))


def yeni_satir(o, x):
    """Yeni seri için katalog satırı: AniList'te varsa onun kimliği ve kapağı, yoksa 900000000 + MAL kimliği ve MAL kapağı."""
    m = o["al"].get(str(x["id"]))
    img = x["img"] if x["img"].startswith("https://") and not _bos_kapak(x["img"]) else ""
    r = donustur(m, x["tur"], x["dur"]) if m else None
    if r is None:
        ad = x["en"] or x["ad"]
        r = {"id": m["id"] if m else MAL_YENI + x["id"], "ad": ad, "fmt": x["tur"], "yil": x["yil"], "bol": None, "cilt": None,
             "dur": x["dur"] if x["dur"] in ("FINISHED", "RELEASING", "HIATUS") else "RELEASING", "puan": None, "pop": 0, "tur": x["tl"], "img": img}
        if x["ad"].lower() != ad.lower():
            r["al"] = x["ad"]
    if _bos_kapak(r["img"]) and img:
        r["img"] = img
    if not r["tur"]:
        r["tur"] = x["tl"]
    return r


# ---------- birleştirme

def satir_guncelle(r, x, R):
    """MAL verisini satıra yazar. Bölüm ve cilt hiç küçülmez; biten seri yeniden 'sürüyor' yapılmaz."""
    alp = r["alp"] if isinstance(r.get("alp"), int) else (r.get("pop") or 0)
    alpu = r["alpu"] if "alpu" in r else r.get("puan")
    if x["uye"] > 0:
        r["pop"], r["mal"], r["alp"] = x["uye"], x["id"], alp
    if x["puan"]:
        r["puan"], r["mp"], r["alpu"] = x["puan"], 1, alpu
    else:
        r["puan"] = alpu
        r.pop("mp", None)
        r.pop("alpu", None)
    eski = r.get("dur")
    if x["dur"] == "FINISHED":
        yeni_bitti = eski != "FINISHED"
        if yeni_bitti:
            r["dur"] = "FINISHED"
            R["bitti"].append(r["id"])
        for k in ("bol", "cilt"):
            if x[k] and (not r.get(k) or (yeni_bitti and x[k] > r[k])):
                if k == "bol" and not yeni_bitti:
                    R["bolum"].append(r["id"])
                r[k] = x[k]
    elif x["dur"] == "HIATUS" and eski == "RELEASING":
        r["dur"] = "HIATUS"
        R["ara"].append(r["id"])
    elif x["dur"] == "RELEASING" and eski == "HIATUS":
        r["dur"] = "RELEASING"
    elif x["dur"] in ("RELEASING", "HIATUS") and eski == "FINISHED":
        R["ters"].append(r["id"])
    if not r.get("yil") and x["yil"]:
        r["yil"] = x["yil"]


def anilist_degerine_don(r):
    if "mal" in r or "mp" in r:
        r["pop"] = r["alp"] if isinstance(r.get("alp"), int) else r.get("pop") or 0
        r["puan"] = r["alpu"] if "alpu" in r else r.get("puan")
        for k in ("mal", "mp", "alp", "alpu"):
            r.pop(k, None)


def sirala(katalog):
    """Önce MAL okur sayısına göre MAL kayıtlılar, sonra AniList sayısıyla kalanlar (sitedeki sırayla aynı)."""
    katalog.sort(key=lambda r: (0 if r.get("mal") else 1, -(r.get("pop") or 0), r["id"]))
    return katalog


def birlestir(o, kaynak, katalog, kimlik, asil, secili, ekle, bilgi, alinamadi):
    """Yeni katalog (kopya üzerinde çalışır, verilen listeyi değiştirmez) ve rapor verisi."""
    yeni = json.loads(json.dumps(katalog))
    R = {"guncel": 0, "malsiz": [], "alinamadi": [], "turfark": [], "ikiz": [], "bitti": [], "ara": [], "ters": [], "bolum": [],
         "yeni": [], "maldan": [], "puansiz": 0}
    asil_id = {m: r["id"] for m, r in asil.items()}
    for r in yeni:
        mid = kimlik.get(str(r["id"])) or 0
        x = bilgi.get(mid) if mid else None
        if mid and asil_id.get(mid) != r["id"]:
            R["ikiz"].append(r["id"])                  # aynı MAL kaydına bağlı ikinci AniList kaydı: AniList verisiyle kalır
            anilist_degerine_don(r)
        elif x and x["tur"] in ("novel", "light_novel"):
            R["turfark"].append(r["id"])               # AniList bağlantısı romana gidiyor: puanı mangaya yazılmaz
            anilist_degerine_don(r)
        elif x and "uye" in x and "dur" in x:
            satir_guncelle(r, x, R)
            R["guncel"] += 1
            R["puansiz"] += not x["puan"]
        elif x:                                        # one-shot vb.: yalnızca puan ve okur
            satir_guncelle(r, {**x, "dur": "", "bol": None, "cilt": None, "yil": None}, R)
            R["guncel"] += 1
            R["puansiz"] += not x["puan"]
        elif mid in alinamadi:
            R["alinamadi"].append(r["id"])             # şu an sorulamadı: önceki değerleri olduğu gibi kalır
        else:
            R["malsiz"].append(r["id"])
            anilist_degerine_don(r)
    var = {r["id"] for r in yeni}
    for mid in ekle:
        x = secili[mid]
        r = yeni_satir(o, x)
        if r["id"] in var:
            continue
        satir_guncelle(r, x, {k: [] for k in ("bitti", "ara", "ters", "bolum")})
        var.add(r["id"])
        kimlik[str(r["id"])] = mid
        yeni.append(r)
        R["yeni"].append(r["id"])
        if r["id"] >= MAL_YENI:
            R["maldan"].append(r["id"])
    return sirala(yeni), R


# ---------- güvenlik freni, yedek, yazma

def korunan_kimlikler():
    j = oku(KORUNAN_DOSYA, {})
    return {i for i in (j.get("id") if isinstance(j, dict) else None) or [] if isinstance(i, int)}


def guvenlik_freni(yeni, eskiler):
    """Yazmaya engel sorunların listesi (boşsa sorun yok). eskiler: korunması gereken kataloglar."""
    H = []
    if not isinstance(yeni, list) or not yeni:
        return ["yeni katalog boş"]
    N = {}
    for r in yeni:
        if not isinstance(r, dict) or not isinstance(r.get("id"), int) or r["id"] <= 0 or not str(r.get("ad") or "").strip() or r.get("fmt") not in UCTUR:
            H.append(f"geçersiz satır: {str(r)[:80]}")
        elif r["id"] in N:
            H.append(f"aynı kimlik iki kez: {r['id']}")
        else:
            N[r["id"]] = r
    kay = sorted(korunan_kimlikler() - set(N))
    if kay:
        H.append(f"korunan {len(kay)} eski seri yeni katalogda yok (örnek: {', '.join(map(str, kay[:5]))})")
    for eski in eskiler:
        for e in eski or []:
            r = N.get(e.get("id"))
            if r is None:
                H.append(f"eksilen seri: {e.get('ad')} ({e.get('id')})")
                continue
            for k in ("ad", "al", "fmt"):
                if (e.get(k) or "") != (r.get(k) or ""):
                    H.append(f"{e['id']}: '{k}' alanı değişmiş")
            if e.get("img") and e["img"] != r.get("img"):
                H.append(f"{e['id']}: kapak adresi değişmiş")
            if e.get("dur") == "FINISHED" and r.get("dur") != "FINISHED":
                H.append(f"{e['id']}: biten seri yeniden '{r.get('dur')}' olmuş")
            for k in ("bol", "cilt"):
                if e.get(k) and (r.get(k) or 0) < e[k]:
                    H.append(f"{e['id']}: '{k}' küçülmüş ({e[k]} -> {r.get(k)})")
    return H


_YEDEKLENEN = set()


def yedekle(yol):
    """Dosyanın tarihli kopyasını araclar\\yedek klasörüne koyar ve kopyayı doğrular. Yedek alınamazsa hata verir."""
    if not os.path.isfile(yol):
        return None
    with open(yol, "rb") as f:
        veri = f.read()
    iz = (os.path.basename(yol), hashlib.sha1(veri).hexdigest())
    if iz in _YEDEKLENEN:
        return None
    os.makedirs(YEDEK, exist_ok=True)
    kok = os.path.join(YEDEK, time.strftime("%Y%m%d-%H%M%S-"))
    h, i = kok + os.path.basename(yol), 1
    while os.path.exists(h):
        i += 1
        h = f"{kok}{i}-{os.path.basename(yol)}"
    with open(h, "wb") as f:
        f.write(veri)
    with open(h, "rb") as f:
        if f.read() != veri:
            raise RuntimeError(f"yedek doğrulanamadı: {h}")
    _YEDEKLENEN.add(iz)
    print(f"  Yedek alındı: yedek\\{os.path.basename(h)}")
    return h


def frene_basti(H):
    print("\n*** GÜVENLİK FRENİ: katalog YAZILMADI, hiçbir dosya değişmedi. ***")
    for h in H[:8]:
        print("  - " + h)
    if len(H) > 8:
        print(f"  … ve {len(H) - 8} sorun daha")
    print("Eski katalog dosyası eksilmişse: araclar\\yedek klasöründeki en yeni manga-v1.json kopyasını public klasörüne koyup yeniden dene.")


def katalog_yaz(yeni):
    """Freni denetler, yedek alır, yazar ve diskten geri okuyup yeniden denetler. True: yazıldı."""
    eskiler = [L for L in (oku(OUT, None), oku(os.path.join(PUB, "manga-v1.json"), None) if SITE else None) if isinstance(L, list)]
    H = guvenlik_freni(yeni, eskiler)
    if H:
        frene_basti(H)
        return False
    if len(eskiler) == (2 if SITE else 1) and all(L == yeni for L in eskiler):
        print("Katalog zaten güncel; yeniden yazılmadı.")
        return True
    yedekle(OUT)
    if SITE:
        yedekle(os.path.join(PUB, "manga-v1.json"))
    yaz(OUT, yeni)
    if guvenlik_freni(oku(OUT, None), eskiler):
        raise RuntimeError("yazılan katalog doğrulanamadı; yedek klasöründeki kopyayı kullan")
    return True


# ---------- rapor

def rapor_metni(R, H, kaynak, eski, yeni, kuru):
    ad = {r["id"]: r for r in yeni}
    say = lambda L: ", ".join(f"{TUR_AD[t]} {nokta(sum(1 for i in L if ad[i]['fmt'] == t))}" for t in UCTUR)
    atl = " · ".join(f"{k} {nokta(len(v))}" for k, v in sorted(H["atlanan"].items(), key=lambda t: -len(t[1]))) or "yok"
    mp = sum(1 for r in yeni if r.get("mp"))
    ozet = [
        f"Kaynak                 : {'resmi MyAnimeList API' if kaynak == 'mal' else 'Jikan (yedek)'}",
        f"Havuz                  : popülerlik ilk {nokta(H['pop'])} + puan ilk {nokta(H['puan'])} (puan listesi {nokta(H['puan_ek'])} ek seri getirdi)",
        f"Okunan sıra            : popülerlik ilk {nokta(H['pop_n'])}, puan ilk {nokta(H['puan_n'])}",
        f"Güncellenen eski seri  : {nokta(R['guncel'])}" + (f" ({nokta(R['puansiz'])} tanesinin MAL puanı yok, AniList puanıyla kalıyor)" if R["puansiz"] else ""),
        f"EKLENEN YENİ SERİ      : {nokta(len(R['yeni']))} ({say(R['yeni'])})",
        f"  AniList'te olmayan   : {nokta(len(R['maldan']))} (kapak ve konu MAL'den)",
        f"Atlanan                : {atl}",
        f"MAL ile eşleşmeyen     : {nokta(len(R['malsiz']) + len(R['ikiz']) + len(R['turfark']))} eski seri AniList verisiyle kalıyor",
    ]
    if R["alinamadi"]:
        ozet.append(f"Şu an sorulamayan      : {nokta(len(R['alinamadi']))} seri önceki değerleriyle kaldı; sonraki çalıştırmada sorulur")
    if R["bitti"] or R["ara"] or R["bolum"]:
        ozet.append(f"Yayın durumu           : {nokta(len(R['bitti']))} seri bitti, {nokta(len(R['ara']))} seri arada, {nokta(len(R['bolum']))} serinin eksik bölüm sayısı doldu")
    if H["supheli"]:
        ozet.append(f"Elle bakılacak         : {nokta(len(H['supheli']))} seri (aynı adla katalogda var, eklenmedi)")
    ozet += [f"Katalog                : {nokta(len(eski))} -> {nokta(len(yeni))} seri, silinen 0",
             f"MAL puanlı seri        : {nokta(mp)} (AniList puanıyla {nokta(len(yeni) - mp)})"]
    U = ["ANIMELOG MANGA KATALOĞU — " + ("DENEME RAPORU (katalog değişmedi)" if kuru else "GÜNCELLEME RAPORU"), time.strftime("%d.%m.%Y %H:%M"), "", *ozet]

    def bolum(baslik, L, satir):
        if L:
            U.extend(["", f"== {baslik} ({nokta(len(L))}) ==", *[satir(x) for x in L]])
    p2 = lambda r: f"{r['puan']:.2f}".replace(".", ",") if r.get("puan") else "-"
    kisa = lambda i: f"  {ad[i]['ad']}" + (f" / {ad[i]['al']}" if ad[i].get("al") else "") + f" [{TUR_AD[ad[i]['fmt']]}]"
    bolum("Eklenecek seriler" if kuru else "Eklenen seriler", sorted(R["yeni"], key=lambda i: -(ad[i]["pop"] or 0)),
          lambda i: f"{kisa(i)}  {nokta(ad[i]['pop'])} okur, puan {p2(ad[i])}" + ("  (AniList'te yok)" if i >= MAL_YENI else ""))
    bolum("MAL kaydı olmayan eski seriler (AniList verisiyle kaldı)", R["malsiz"], kisa)
    bolum("Aynı MAL kaydına bağlı ikinci kayıtlar (AniList verisiyle kaldı)", R["ikiz"], kisa)
    bolum("MAL bağlantısı romana giden eski seriler (AniList verisiyle kaldı)", R["turfark"], kisa)
    bolum("Şu an sorulamayan eski seriler", R["alinamadi"], kisa)
    bolum("Bitti olarak işaretlenen seriler", R["bitti"], kisa)
    bolum("Araya giren seriler", R["ara"], kisa)
    bolum("MAL 'sürüyor' diyor ama katalogda bitmiş görünen seriler (değiştirilmedi)", R["ters"], kisa)
    bolum("Elle bakılacak: aynı adlı seri katalogda var, eklenmedi", list(H["supheli"].values()),
          lambda t: f"  {t[0]['ad']} (MAL {t[0]['id']})  ~  {t[1]['ad']} (katalog {t[1]['id']})")
    for k, v in sorted(H["atlanan"].items(), key=lambda t: -len(t[1])):
        bolum(f"Atlanan: {k}", sorted(v.values(), key=lambda x: -x["uye"]), lambda x: f"  {x['ad']}  {nokta(x['uye'])} okur")
    return ozet, "\r\n".join(U) + "\r\n"


def rapor_yaz(metin, kuru):
    os.makedirs(RAPOR, exist_ok=True)
    kok = os.path.join(RAPOR, ("deneme-" if kuru else "guncelleme-") + time.strftime("%Y%m%d-%H%M%S"))
    yol, i = kok + ".txt", 1
    while os.path.exists(yol):
        i += 1
        yol = f"{kok}-{i}.txt"
    with open(yol, "w", encoding="utf-8-sig", newline="") as f:
        f.write(metin)
    return yol


# ---------- 0. ve 1. adım

def veri_topla(katalog, kaynak):
    """Ağdan her şeyi toplar ve yeni kataloğu bellekte kurar. Yalnızca önbellek dosyasına yazar."""
    o = onb_oku()
    L = o["L"].get(kaynak)
    taze = not L or time.time() - (L.get("t") or 0) > LISTE_TAZE
    if taze:
        o["L"] = {kaynak: {"t": int(time.time()), "s": {}}}
        o["al"] = {k: v for k, v in o["al"].items() if v}          # AniList'e sonradan eklenmiş olabilir: yeniden sorulur
    else:
        print("Son 12 saatte indirilen listeler kullanılıyor (kaldığı yerden).")
    kimlik = mal_kimlikleri(katalog, o, taze)
    secili, ekle, asil, H = havuz_kur(o, kaynak, katalog, kimlik)
    bilgi = {}
    for S in o["L"][kaynak]["s"].values():
        for p in S.values():
            for x in p["r"]:
                bilgi.setdefault(x["id"], x)
    alinamadi = kalanlari_sor(o, kaynak, katalog, asil, bilgi)
    yeni, R = birlestir(o, kaynak, katalog, kimlik, asil, secili, ekle, bilgi, alinamadi)
    onb_yaz(o)
    return o, yeni, R, H, kimlik


def eksik_ayrintilar(o, kaynak, yeni, kimlik, en):
    """Konusu olmayan yeni serilere MAL'in özetini, kapağı boş olanlara MAL kapağını bulur. Döner: {kimlik: konu}."""
    ids = {r["id"]: r for r in yeni}
    konu = {}
    for m in o["al"].values():
        if m and m["id"] in ids and str(m["id"]) not in en and isinstance(m.get("description"), str) and konu_temizle(m["description"]):
            konu[str(m["id"])] = m["description"]
    eksik = [r for r in yeni if (kimlik.get(str(r["id"])) or 0) and
             ((str(r["id"]) not in en and str(r["id"]) not in konu) or _bos_kapak(r.get("img")) or
              (r["id"] >= MAL_YENI and str(r["id"] - MAL_YENI) not in o["oz"]))]
    sor = [r for r in eksik if str(kimlik[str(r["id"])]) not in o["oz"]]
    if sor:
        print(f"AniList'te konusu ya da kapağı olmayan {nokta(len(sor))} serinin bilgisi MAL'den alınıyor…", flush=True)
    for r in eksik:
        try:
            v = ayrinti_sor(o, kaynak, kimlik[str(r["id"])])
        except MalYok as e:
            print(f"    MAL şu an yanıt vermiyor ({e}). Kalan konular 1-Veri-cek.bat yeniden çalışınca tamamlanır.")
            break
        if v.get("s") and str(r["id"]) not in en and str(r["id"]) not in konu:
            konu[str(r["id"])] = v["s"]
        if _bos_kapak(r.get("img")) and v.get("img", "").startswith("https://") and not _bos_kapak(v["img"]):
            r["img"] = v["img"]
    return konu


def veri_akisi(kuru, a):
    print(f"Site klasörü: {PUB}" if SITE else f"Çalışma klasörü: {HERE}")
    katalog = oku(kaynak_yol("manga-v1.json"), None)
    if not isinstance(katalog, list) or not katalog:
        if SITE or korunan_kimlikler() or kuru:
            print("manga-v1.json bulunamadı ya da okunamadı. public klasöründeki dosyayı kontrol et; hiçbir şey yapılmadı.")
            return 1
        if not (_etkilesim() and sor_eh("Bu klasörde manga-v1.json yok. Katalog sıfırdan kurulsun mu?")):
            return 1
        katalog = []
    H0 = guvenlik_freni(katalog, []) if katalog else []
    if H0:
        print("Mevcut manga-v1.json eksik ya da bozuk görünüyor; güvenlik için durduruldu:")
        frene_basti(H0)
        return 1
    print(f"Mevcut katalog: {nokta(len(katalog))} seri")
    if kuru:
        print("DENEME MODU: katalog, konular, kapaklar ve public klasörü değişmez. Yalnızca araclar içine rapor ve indirme önbelleği yazılır.")
    kaynak = kaynak_sec("--jikan" in a)
    if not kaynak:
        return 1
    en = oku(kaynak_yol("manga-konular-en.json"), {})
    en = en if isinstance(en, dict) else {}
    while True:
        try:
            o, yeni, R, H, kimlik = veri_topla(katalog, kaynak)
            konu = eksik_ayrintilar(o, kaynak, yeni, kimlik, en)
            break
        except MalKimlik:
            print("MAL, Client ID'yi artık kabul etmiyor. mal_client_id.txt dosyasını silip yeniden çalıştır. Hiçbir dosya değişmedi.")
            return 1
        except MalYok as e:
            if kaynak == "mal":
                print(f"\nResmi MAL API yanıt vermiyor ({e}). Yedek kaynak Jikan deneniyor…")
                kaynak = "jikan"
                continue
            print(f"\nMAL verisi şu an alınamıyor ({e}). Hiçbir dosya değişmedi; indirilenler saklandı, biraz sonra yeniden çalıştır.")
            return 1
        except RuntimeError as e:
            print(f"\nAniList şu an yanıt vermiyor ({e}). Hiçbir dosya değişmedi; indirilenler saklandı, biraz sonra yeniden çalıştır.")
            return 1
    ozet, metin = rapor_metni(R, H, kaynak, katalog, yeni, kuru)
    print("\n" + "=" * 20 + " ÖZET " + "=" * 20)
    print("\n".join(ozet))
    print("=" * 46)
    F = guvenlik_freni(yeni, [katalog])
    if F:
        frene_basti(F)
        return 1
    print("Güvenlik freni: eski serilerin hepsi yerinde, silinen ya da küçülen kayıt yok.")
    if kuru:
        y = rapor_yaz(metin, True)
        print(f"\nTam liste: {y}")
        print("Katalog DEĞİŞMEDİ. Liste uygunsa sıradaki: 1-Veri-cek.bat (indirilen listeler 12 saat yeniden kullanılır).")
        sizinti_denetimi()
        return 0
    if "--evet" not in a and not (_etkilesim() and sor_eh("\nBu değişiklikler yazılsın mı?")):
        print("Yazılmadı. Hiçbir dosya değişmedi.")
        return 0
    if not katalog_yaz(yeni):
        return 1
    if konu:
        ham = oku(EN_K, None)
        ham = ham if isinstance(ham, dict) and ham else dict(kaynak_konular())
        ham.update({k: v for k, v in konu.items() if k not in ham})
        yaz(EN_K, ham)
    konulari_cevir(yeni, cevir=False)                  # yeni konular önce İngilizce girer; Türkçeler olduğu gibi kalır
    y = rapor_yaz(metin, False)
    tamam = site_yaz()
    print(f"\nBitti. Rapor: {y}")
    if tamam:
        print("Sıradaki: 2-Kapak-indir.bat")
    sizinti_denetimi()
    return 0 if tamam else 1


# ---------------------------------------------------------------- Animelog-site klasöründe çalışma
# Betik Animelog-site\araclar içindeyken verileri ..\public klasöründen okur, sonuçları yedek alarak yine oraya yazar.
# Kapak ve karakter klasörleri neredeyse (Masaüstü\web-guncelle) orada kullanılır; binlerce dosya kopyalanmaz.
# Anahtar dosyaları hiçbir zaman kopyalanmaz.
PUB = os.path.join(os.path.dirname(HERE), "public")
SITE = os.path.basename(HERE).lower() == "araclar" and os.path.isfile(os.path.join(PUB, "index.html"))
ESKI = os.path.join(os.path.dirname(os.path.dirname(HERE)), "web-guncelle")
SONUC = ["manga-v1.json", "manga-konular-v1.json", "manga-detay-v1.json", "manga-takvim-v1.json"]
YARDIMCI = ["manga-konular-en.json", "manga-gemini-durum.json", "manga-ceviri-onbellek.json"]


def konum_denetimi():
    """Klasör public içindeyse ya da iç içe kopyadaysa durur. True: devam edilebilir."""
    k = HERE
    while True:
        if os.path.basename(k).lower() == "public" or os.path.isfile(os.path.join(k, "firebase-auth.js")):
            print("DUR: bu klasör public'in içinde. Burada kalırsa Client ID siteyle birlikte yayınlanır.")
            print("araclar klasörünü Animelog-site'ın içine, public'in YANINA taşı ve yeniden çalıştır.")
            return False
        if os.path.dirname(k) == k:
            break
        k = os.path.dirname(k)
    if SITE and os.path.isfile(os.path.join(os.path.dirname(os.path.dirname(HERE)), "public", "index.html")):
        print("DUR: bu, Animelog-site içindeki ikinci (eski) kopya. araclar klasörünü en dıştaki Animelog-site'ın içine koy.")
        return False
    return True


def kaynak_yol(ad):
    """Dosyanın okunacağı yer. Sonuç dosyalarında public esas alınır; araclar'daki kopya yalnızca daha yeniyse (yarıda kalmış iş) kullanılır."""
    h, p, e = os.path.join(HERE, ad), os.path.join(PUB, ad), os.path.join(ESKI, ad)
    if not SITE:
        return h
    if ad in SONUC:
        if os.path.isfile(p):
            return h if os.path.isfile(h) and os.path.getmtime(h) > os.path.getmtime(p) + 2 else p
        return h if os.path.isfile(h) else e
    var = [y for y in (h, e, p) if os.path.isfile(y)]
    return max(var, key=os.path.getmtime) if var else h


def site_hazirla():
    """Çalışma kopyalarını araclar'a alır, kapak/karakter klasörlerini ve çeviri anahtarlarını bulundukları yerde kullanır."""
    if not SITE:
        return
    for ad in SONUC + YARDIMCI:
        y, h = kaynak_yol(ad), os.path.join(HERE, ad)
        if y != h and os.path.isfile(y):
            shutil.copy2(y, h)
    klasorleri_bul()


def klasorleri_bul():
    global KAPAK, KARAKTER, CACHE
    if not SITE:
        return

    def klasor(ad):
        return next((os.path.join(k, ad) for k in (HERE, ESKI, PUB) if os.path.isdir(os.path.join(k, ad))), os.path.join(HERE, ad))
    KAPAK, KARAKTER, CACHE = klasor("manga-kapak"), klasor("manga-karakter"), klasor("manga-katalog-onbellek")
    for sag in ANAHTAR_BILGI:                          # anahtarlar kopyalanmaz, yerinden okunur; public'e hiç girmez
        env, dosya, ad, *kalan = ANAHTAR_BILGI[sag]
        if not os.path.exists(dosya) and os.path.isfile(os.path.join(ESKI, ad)):
            ANAHTAR_BILGI[sag] = (env, os.path.join(ESKI, ad), ad, *kalan)


def _kayip(ad, eski, yeni):
    """Sonuç dosyası public'e yazılmadan önce son denetim: eskide olup yenide olmayan bir şey varsa nedenini döner."""
    try:
        E, Y = json.loads(eski), json.loads(yeni)
    except ValueError:
        return "" if not eski.strip() else "dosya okunamadı"
    if ad == "manga-v1.json":
        H = guvenlik_freni(Y, [E] if isinstance(E, list) else [])
        return H[0] if H else ""
    if ad == "manga-konular-v1.json":
        tr = lambda d: {k for k, v in d.items() if k.isdigit() and v} - {str(x) for x in ((d.get("_dil") or {}).get("en") or [])}
        n = len({k for k in E if k.isdigit()} - set(Y)) + (len(tr(E) - tr(Y)) if isinstance(E.get("_dil"), dict) else 0)
        return f"{n} konu eksiliyor" if n else ""
    if ad == "manga-takvim-v1.json":
        return takvim_freni(Y, E)
    if ad == "manga-detay-v1.json":
        n = sum(1 for k, v in (E.get("d") or {}).items() if v and not (Y.get("d") or {}).get(k))
        return f"{n} serinin ayrıntısı eksiliyor" if n else ""
    return ""


def site_yaz():
    """Sonuç dosyalarını public klasörüne koyar. Yalnızca SONUC listesindeki dört dosya; önce fren, sonra yedek. True: sorun yok."""
    if not SITE:
        return True
    n, iyi = 0, True
    for ad in SONUC:
        y, h = os.path.join(HERE, ad), os.path.join(PUB, ad)
        if not os.path.isfile(y):
            continue
        with open(y, "rb") as f:
            veri = f.read()
        if os.path.isfile(h):
            with open(h, "rb") as f:
                eski = f.read()
            if eski == veri:
                continue
            neden = _kayip(ad, eski, veri)
            if neden:
                print(f"*** GÜVENLİK FRENİ: public\\{ad} YAZILMADI ({neden}). ***")
                iyi = False
                continue
            yedekle(h)
        with open(h + ".tmp", "wb") as f:
            f.write(veri)
        os.replace(h + ".tmp", h)
        n += 1
        print(f"  public\\{ad} güncellendi")
    return iyi


def sizinti_denetimi():
    """public klasöründe anahtar dosyası ya da anahtarın kendisi var mı? True: temiz."""
    if not SITE:
        return True
    gizli, bulunan = [], []
    for d in (MAL_KIMLIK_DOSYA, *(b[1] for b in ANAHTAR_BILGI.values())):
        try:
            with open(d, encoding="utf-8-sig") as f:
                k = f.read().strip()
            if len(k) >= 12:
                gizli.append(k.encode("utf-8"))
        except OSError:
            pass
    k = (os.environ.get("MAL_CLIENT_ID") or "").strip()
    if len(k) >= 12:
        gizli.append(k.encode("utf-8"))
    for kok, klasorler, dosyalar in os.walk(PUB):
        klasorler[:] = [k for k in klasorler if not (kok == PUB and k in ("manga-kapak", "manga-karakter"))]
        for ad in dosyalar:
            y = os.path.join(kok, ad)
            if re.search(r"client[_-]?id|_key\.txt$", ad, re.I):
                bulunan.append(y)
            elif gizli and re.search(r"\.(?:json|js|html?|txt|css|webmanifest|bat|py|log|bak|tmp|yedek)$", ad, re.I):
                try:
                    with open(y, "rb") as f:
                        v = f.read()
                    if any(g in v for g in gizli):
                        bulunan.append(y)
                except OSError:
                    pass
    if bulunan:
        print("\n*** DİKKAT: public klasöründe anahtar bulundu. Bunları silmeden siteyi YAYINLAMA: ***")
        for y in bulunan[:10]:
            print("  - " + os.path.relpath(y, PUB))
        return False
    print("Gizlilik denetimi: public klasöründe Client ID ya da anahtar yok.")
    return True


# ---------------------------------------------------------------- ana akış

ESKI_SECENEK = {"--yenile", "--tam-1000", "--mal-yenile", "--detay-yenile"}
YARDIM = """Bu betiği doğrudan değil, numaralı .bat dosyalarıyla çalıştır:
  0-Deneme.bat           ne değişeceğini gösterir, kataloğa dokunmaz        (--deneme)
  1-Veri-cek.bat         MAL verisini çeker, eksik serileri ekler           (--veri)
  2-Kapak-indir.bat      eksik ya da bozuk kapakları indirir                (--kapak)
  3-Karakter-indir.bat   eksik ayrıntı ve karakter fotoğraflarını indirir   (--karakter)
  4-Konu-cevir.bat       İngilizce konuları Türkçeye çevirir                (--cevir)
  Manga-takvim.bat       haftalık manga takvimini günceller                 (--takvim)
Ek seçenekler: --jikan (yedek kaynak), --evet (sormadan yaz), --test (5 konuyu ekrana çevirir), --saglayici gemini|groq"""


def _saglayici_sec(argv):
    for i, x in enumerate(argv):
        if x.startswith("--saglayici="):
            return x.split("=", 1)[1].strip().lower()
        if x == "--saglayici" and i + 1 < len(argv):
            return argv[i + 1].strip().lower()
    return "oto"


def main():
    a = set(sys.argv[1:])
    if not konum_denetimi():
        return 1
    if a & ESKI_SECENEK:
        print("Bu seçenek kaldırıldı: kataloğu baştan yazdığı için sonradan eklenen seriler silinebiliyordu. 1-Veri-cek.bat'ı kullan.")
        return 1
    sec = _saglayici_sec(sys.argv[1:])
    if sec not in ("oto", "gemini", "groq"):
        print(f"--saglayici yalnızca oto, gemini ya da groq olabilir (verilen: {sec}).")
        return 1
    _SAGLAYICI[0] = sec
    if "--deneme" in a:
        _KURU[0] = True                                # bundan sonra yaz() yalnızca önbelleğe izin verir
        klasorleri_bul()
        return veri_akisi(True, a)
    if not a & {"--veri", "--mal", "--kapak", "--sadece-kapak", "--karakter", "--detay", "--cevir", "--sadece-cevir", "--test", "--takvim"}:
        print(YARDIM)
        return 0
    site_hazirla()
    if a & {"--veri", "--mal"}:
        return veri_akisi(False, a)
    katalog = oku(OUT, None)
    if not isinstance(katalog, list) or not katalog:
        print("manga-v1.json bulunamadı. Önce 1-Veri-cek.bat'ı çalıştır.")
        return 1
    if "--takvim" in a:
        s = takvim_calistir()
        return s if site_yaz() else 1
    if a & {"--kapak", "--sadece-kapak"}:
        eksik = kapaklari_indir(katalog)
        print(f"\nBitti. Klasör: {KAPAK}")
        print("Bu klasör yalnızca Claude sürümü içindir (Kapakları güncelle); web sitesi kapakları internetten açar.")
        print("Yeniden çalıştırırsan yalnızca eksikler denenir." if eksik else "Sıradaki: 3-Karakter-indir.bat")
        return 0
    if a & {"--karakter", "--detay"}:
        s = detay_calistir(katalog)
        iyi = site_yaz()
        if s == 0 and iyi:
            print("Sıradaki: 4-Konu-cevir.bat")
        sizinti_denetimi()
        return s if iyi else 1
    bitti = konulari_cevir(katalog, cevir="--ceviri-yok" not in a, yeniden=False, test="--test" in a)
    if "--test" in a:
        return 0
    iyi = site_yaz()
    print("\nBitti. Web sitesi için şimdi Yayinla.bat'a çift tıkla." if bitti and iyi and SITE else
          "\nKalan konular için 4-Konu-cevir.bat'ı daha sonra yeniden çalıştır; o zamana kadar İngilizce görünürler.")
    sizinti_denetimi()
    return 0 if iyi else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nDurduruldu. Yeniden çalıştırınca kaldığı yerden devam eder.")
        sys.exit(1)
    except PermissionError as e:
        print(f"\nDosyaya yazılamadı: {e.filename}. Dosya başka bir programda açık olabilir; kapatıp yeniden çalıştır.")
        sys.exit(1)
    except Exception as e:
        print(f"\nHata: {e}")
        print("Yapılanlar korunuyor; yeniden çalıştırınca kaldığı yerden devam eder.")
        sys.exit(1)
