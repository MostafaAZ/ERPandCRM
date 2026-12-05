// Takes every screenshot in shots.json. Usage: node run.js shots.json outdir
const { chromium, devices } = require('playwright');
const fs = require('fs');
const [,, listFile, out] = process.argv;
const { shots } = JSON.parse(fs.readFileSync(listFile));
const BASE = { erp: 'http://localhost:8100', crm: 'http://localhost:8101' };
fs.mkdirSync(out, { recursive: true });

async function login(page, base, user) {
  await page.goto(base + '/login/');
  await page.fill('input[name=email]', user + '@demo.example');
  await page.fill('input[name=password]', 'Demo2026pass');
  await page.click('button.btn-primary');
  const code = (await page.textContent('.alert-info')).match(/\d{6}/)[0];
  await page.fill('input[name=code]', code);
  await page.click('button.btn-primary');
  await page.waitForLoadState('networkidle');
}

(async () => {
  const browser = await chromium.launch();
  const ctxs = {};
  const meta = [];
  for (let i = 0; i < shots.length; i++) {
    const s = shots[i];
    const key = `${s.user}|${s.app}|${s.phone}`;
    let page;
    if (!ctxs[key]) {
      const opts = s.phone ? { ...devices['iPhone 13'] } : { viewport: { width: 1366, height: 820 }, deviceScaleFactor: 1.5 };
      const ctx = await browser.newContext(opts);
      const p = await ctx.newPage();
      p.on('pageerror', e => p._errs.push(e.message));
      p._errs = [];
      if (s.user) await login(p, BASE[s.app], s.user);
      ctxs[key] = p;
    }
    page = ctxs[key];
    page._errs = [];
    const m = { i, status: 0, errors: [] };
    try {
      if (s.action === 'login2fa') {
        await page.goto(BASE[s.app] + '/login/');
        await page.fill('input[name=email]', 'gm@demo.example');
        await page.fill('input[name=password]', 'Demo2026pass');
        await page.click('button.btn-primary');
        await page.waitForLoadState('networkidle');
      } else {
        const r = await page.goto(BASE[s.app] + s.url, { waitUntil: 'networkidle' });
        m.status = r ? r.status() : 0;
      }
      await page.waitForTimeout(300);
      if (s.action === 'palette') {
        await page.keyboard.press('Control+k'); await page.waitForTimeout(400);
        await page.keyboard.type('golden', { delay: 60 }); await page.waitForTimeout(1200);
      } else if (s.action === 'bell') {
        await page.click('[aria-label=Notifications]'); await page.waitForTimeout(400);
      } else if (s.action === 'usermenu') {
        await page.click('.user-chip'); await page.waitForTimeout(400);
      } else if (s.action === 'arabic') {
        await page.click('.topbar .lang-switch'); await page.waitForLoadState('networkidle');
      }
      m.heading = await page.$eval('main h1, h1', e => e.innerText.trim()).catch(() => '');
      m.buttons = await page.$$eval('main button, main a.btn, main input[type=submit]', es => {
        const seen = new Set(); const out = [];
        for (const e of es) {
          const r = e.getBoundingClientRect(); if (!r.width || !r.height) continue;
          const t = (e.innerText || e.value || e.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
          if (!t || t.length > 40 || seen.has(t)) continue; seen.add(t); out.push(t);
        }
        return out.slice(0, 18);
      });
      const file = `${String(i).padStart(3, '0')}.jpg`;
      const vp = page.viewportSize();
      let clip;
      if (s.full) {
        const h = await page.evaluate(() => document.documentElement.scrollHeight);
        clip = { x: 0, y: 0, width: vp.width, height: Math.min(h, s.phone ? 2200 : 2000) };
      }
      await page.screenshot({ path: `${out}/${file}`, type: 'jpeg', quality: 78, fullPage: !!s.full, clip });
      m.file = file;
      if (s.action === 'arabic') { await page.click('.topbar .lang-switch'); await page.waitForLoadState('networkidle'); }
      if (['palette', 'bell', 'usermenu'].includes(s.action)) await page.keyboard.press('Escape');
    } catch (e) { m.errors.push('RUNNER: ' + e.message.split('\n')[0]); }
    m.errors.push(...page._errs);
    meta.push(m);
    process.stdout.write(`${i} ${m.status} ${s.user}@${s.app} ${s.url} ${m.errors.length ? 'ERR ' + m.errors.join(' | ') : ''}\n`);
  }
  fs.writeFileSync(`${out}/meta.json`, JSON.stringify(meta, null, 1));
  await browser.close();
})();
