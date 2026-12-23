# -*- coding: utf-8 -*-
"""Yayından ya da kayıttan önce klasörleri gizli değer için tarar. Bulursa 1 ile çıkar; değeri asla yazmaz.
Kullanım: python3 gizli_tara.py klasör [klasör...]"""
import os
import re
import sys

ORTAM = [v.strip().strip("\"'").encode() for k, v in os.environ.items()
         if k in ("MAL_CLIENT_ID", "GEMINI_API_KEY", "GROQ_API_KEY", "YOUTUBE_API_KEY") and len(v.strip()) >= 6]
DESEN = re.compile(rb"AIza[\w-]{35}|gsk_\w{40,}|AQ\.[\w-]{30,}|gh[pousr]_\w{36,}|github_pat_\w{50,}|-----BEGIN [A-Z ]*PRIVATE KEY")
YASAK_AD = re.compile(r"client[_-]?id|_key\.txt$|\.env$|service-?account", re.I)

bulunan, sayi = [], 0
for kok in sys.argv[1:] or ["."]:
    for k, klasorler, dosyalar in os.walk(kok):
        klasorler[:] = [x for x in klasorler if x not in (".git", "node_modules")]
        for ad in dosyalar:
            y = os.path.join(k, ad)
            sayi += 1
            with open(y, "rb") as f:
                v = f.read()
            if YASAK_AD.search(ad) or DESEN.search(v) or any(g in v for g in ORTAM):
                bulunan.append(y)
if bulunan:
    print("DUR: gizli değer ya da anahtar dosyası bulundu, işlem durduruldu:")
    print("\n".join("  - " + y for y in bulunan))
    sys.exit(1)
print(f"Gizlilik denetimi temiz ({sayi} dosya).")
