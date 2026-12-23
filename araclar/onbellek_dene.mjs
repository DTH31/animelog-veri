// Animelog Paket 1: GitHub Pages'teki JSON, gerçek sitenin (animel0g.web.app) sayfasından okunabiliyor mu,
// yeni sürüm ne kadar sürede görünüyor? Site yalnızca ziyaretçi gibi açılır; üzerinde hiçbir şey değişmez.
import fs from 'node:fs';
import { chromium } from 'playwright-core';

const SITE = process.env.DENEME_SITE || 'https://animel0g.web.app/';
const VERI = (process.env.DENEME_VERI || '').replace(/\/?$/, '/');
const A = process.env.DENEME_A, B = process.env.DENEME_B;
const SURE = +(process.env.DENEME_SURE || 900), ADIM = +(process.env.DENEME_ADIM || 10);
const CIKTI = process.env.DENEME_CIKTI || 'rapor/onbellek.json';
const bekle = s => new Promise(r => setTimeout(r, s * 1000));
const S = { v: 1, t: new Date().toISOString(), veri: VERI, basliklar: {}, cors: false, turkce: false, yok: null, ilk: null, yeni: {}, hata: [] };

const dosya = VERI + 'deneme.json';
// 1) sunucu başlıkları (sitenin kökeniyle)
for (let i = 0; i < 30; i++) {
  try {
    const r = await fetch(dosya + '?b=' + i, { headers: { Origin: new URL(SITE).origin } });
    if (r.ok && (await r.json()).surum === A) {
      for (const k of ['access-control-allow-origin', 'cache-control', 'content-type', 'content-encoding', 'etag', 'last-modified', 'age', 'x-cache']) S.basliklar[k] = r.headers.get(k);
      break;
    }
  } catch (e) { /* sayfa henüz yayında olmayabilir */ }
  await bekle(ADIM);
}

// 2) gerçek Chrome, gerçek site sayfası
const tar = await chromium.launch({ channel: process.env.DENEME_CHROME_YOLU ? undefined : 'chrome', executablePath: process.env.DENEME_CHROME_YOLU || undefined, headless: true });
try {
  const sf = await (await tar.newContext({ locale: 'tr-TR', timezoneId: 'Europe/Istanbul' })).newPage();
  await sf.goto(SITE, { waitUntil: 'domcontentloaded', timeout: 60000 });
  const oku = (u, o) => sf.evaluate(async ([u, o]) => {
    try { const r = await fetch(u, o); if (!r.ok) return { kod: r.status }; const j = await r.json(); return { kod: r.status, surum: j.surum, yazi: j.yazi } }
    catch (e) { return { hata: String(e && e.message || e) } }
  }, [u, o || {}]);
  // üç okuma biçimi: tarayıcının normal davranışı, "önce sor" (sitenin haberlerde kullandığı) ve adrese dakika ekleme
  const BICIM = {
    normal: () => oku(dosya + '?n=1'),          // ayrı adres: 'önce sor' okuması bunun önbelleğini tazelemesin
    once_sor: () => oku(dosya, { cache: 'no-cache' }),
    dakikali: () => oku(dosya + '?z=' + Math.floor(Date.now() / 300000), { cache: 'no-cache' }),
  };
  const ilk = await BICIM.normal();
  S.ilk = ilk; S.cors = ilk.kod === 200; S.turkce = ilk.yazi === 'Çığ, şöğüt, İstanbul, ığüşöç';
  if (!S.cors) S.hata.push('Sitenin içinden okunamadı: ' + (ilk.hata || 'HTTP ' + ilk.kod));
  await BICIM.once_sor(); await BICIM.dakikali();
  S.yok = await oku(VERI + 'boyle-bir-dosya-yok.json');
  fs.writeFileSync(process.env.DENEME_HAZIR || '/dev/null', 'hazir');
  // 3) B sürümü yayınlanınca her biçimde ne zaman görünüyor
  const t0 = Date.now(); let bT = null;
  while ((Date.now() - t0) / 1000 < SURE && Object.keys(S.yeni).length < 3) {
    for (const [k, f] of Object.entries(BICIM)) if (S.yeni[k] == null) {
      const r = await f();
      if (r.surum === B) { bT ??= Date.now(); S.yeni[k] = Math.round((Date.now() - bT) / 1000); console.log(`${k}: yeni sürüm göründü (+${S.yeni[k]} sn)`) }
    }
    await bekle(ADIM);
  }
  S.ilk_gorunme = bT ? Math.round((bT - t0) / 1000) : null;
} catch (e) { S.hata.push(String(e && e.message || e).split('\n')[0].slice(0, 200)) } finally { await tar.close() }
fs.mkdirSync(CIKTI.replace(/\/[^/]*$/, ''), { recursive: true });
fs.writeFileSync(CIKTI, JSON.stringify(S, null, 1));

const dk = s => s == null ? `${Math.round(SURE / 60)} dakikada görünmedi` : s < ADIM * 1.5 ? 'hemen' : s < 90 ? `${s} saniye sonra` : `${Math.round(s / 60)} dakika sonra`;
const iyi = S.cors && S.turkce && S.yok?.kod === 404 && (S.yeni.once_sor != null || S.yeni.dakikali != null);
const md = `## Veri adresi: ${iyi ? 'SİTEDEN OKUNABİLİYOR' : 'SORUN VAR'}

| Denetim | Sonuç |
|---|---|
| animel0g.web.app sayfasından okuma (CORS) | ${S.cors ? '✅ açıldı' : '❌ açılmadı'} |
| Türkçe harfler | ${S.turkce ? '✅ doğru' : '❌ bozuk'} |
| Olmayan dosya | ${S.yok?.kod === 404 ? '✅ düzgün "bulunamadı" yanıtı' : '❌ ' + JSON.stringify(S.yok)} |
| Sunucunun önbellek süresi | ${S.basliklar['cache-control'] || '-'} |
| Sıkıştırma | ${S.basliklar['content-encoding'] || '-'} |
| Yeni sürüm, "önce sor" okuması | ${dk(S.yeni.once_sor)} |
| Yeni sürüm, dakikalı adres | ${dk(S.yeni.dakikali)} |
| Yeni sürüm, normal okuma | ${dk(S.yeni.normal)} |

Süreler, yeni sürümün ilk göründüğü ana göredir.${S.hata.length ? '\n\n**Hata:** ' + S.hata.join(' · ') : ''}
`;
fs.writeFileSync(CIKTI.replace(/\.json$/, '.md'), md); console.log('\n' + md);
process.exit(0);
