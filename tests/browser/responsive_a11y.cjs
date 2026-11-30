const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '../../src/plex_cast_bridge');

function relLuminance([r, g, b]) {
  const f = (c) => {
    const v = c / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

function contrastRatio(fg, bg) {
  const l1 = relLuminance(fg);
  const l2 = relLuminance(bg);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

function parseRgb(color) {
  const m = String(color || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
}

(async () => {
  const viewports = [
    [1440, 900], [1280, 800], [1024, 768], [768, 1024], [390, 844], [360, 800],
  ];
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.BROWSER_EXECUTABLE ? { executablePath: process.env.BROWSER_EXECUTABLE } : {}),
  });

  const mockBody = (p, method) => {
    if (p === '/api/speakers') return [{ name: 'Kitchen', enabled: true, model: 'Google Nest', google_home_name: 'Kitchen Plex', google_home_visible: true }];
    if (p === '/api/plex/status') return { linked: true, plex_ready: true };
    if (p === '/api/status') return { Kitchen: { state: 'PLAYING', current_track: { title: 'Track', artist: 'Artist', album: 'Album' }, volume: 0.2, speaker: 'Kitchen' } };
    if (p === '/api/music-index') {
      return {
        settings: { indexing_enabled: false, schedule: 'manual', ai_enabled: false },
        scan: { status: 'idle', scanned: 0 },
        counts: { tracks: 0, artists: 0, albums: 0 },
        quality: { tracks_with_artist_and_album: 0, tracks_with_genres: 0, tracks_with_moods: 0, tracks_with_play_count: 0, albums_with_year: 0 },
      };
    }
    if (p === '/api/library/browse') return { kind: 'artists', items: [{ title: 'Artist', type: 'artist', rating_key: '1', art: '' }] };
    if (p === '/api/scenes/templates') return { builtin_config: { enabled: false }, templates: [], google_home_sync: { state: 'idle' } };
    if (p === '/api/scenes?kind=custom') return { scenes: [] };
    if (p === '/api/mixes') return { mixes: [] };
    if (p.startsWith('/api/')) return {};
    return {};
  };

  for (const [width, height] of viewports) {
    const page = await browser.newPage({ viewport: { width, height } });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));

    await page.route('**/*', async (route) => {
      const p = new URL(route.request().url()).pathname;
      if (p === '/') {
        return route.fulfill({ contentType: 'text/html', body: fs.readFileSync(path.join(root, 'templates/dashboard.html')) });
      }
      if (p.startsWith('/static/')) {
        const file = path.join(root, p.replace('/static/', 'static/'));
        return route.fulfill({ contentType: p.endsWith('.css') ? 'text/css' : 'text/javascript', body: fs.readFileSync(file) });
      }
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(mockBody(p, route.request().method())) });
    });

    const routes = ['#player', '#library', '#dj', '#speakers', '#settings'];
    for (const hash of routes) {
      await page.goto(`http://bridge.test/${hash}`);
      await page.waitForTimeout(150);
      const size = await page.evaluate(() => ({ width: innerWidth, scroll: document.documentElement.scrollWidth }));
      if (size.scroll > size.width) throw new Error(`${hash} ${width}x${height}: horizontal overflow ${size.scroll} > ${size.width}`);

      if (hash === '#settings') {
        const tabs = ['connections', 'playback', 'library', 'diagnostics', 'backup'];
        for (const tab of tabs) {
          await page.locator(`[data-settings-tab="${tab}"]`).click();
          await page.waitForTimeout(50);
        }
      }

      if (hash === '#speakers' && (width === 390 || width === 360)) {
        const overlap = await page.evaluate(() => {
          const nodes = [...document.querySelectorAll('#deviceList .device .switch, #deviceList .device button, #deviceList .device select, #deviceList .device input.field-select')];
          for (let i = 0; i < nodes.length; i++) {
            const a = nodes[i].getBoundingClientRect();
            if (!a.width || !a.height) continue;
            for (let j = i + 1; j < nodes.length; j++) {
              const b = nodes[j].getBoundingClientRect();
              if (!b.width || !b.height) continue;
              const hit = a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
              if (hit) return true;
            }
          }
          return false;
        });
        if (overlap) throw new Error(`${hash} ${width}x${height}: overlapping interactive controls on Speakers`);
      }

      const hiddenBad = await page.evaluate(() => [...document.querySelectorAll('[hidden]')].some((el) => getComputedStyle(el).display !== 'none'));
      if (hiddenBad) throw new Error(`${hash} ${width}x${height}: [hidden] element visible`);

      const contrastFails = await page.evaluate(() => {
        const fails = [];
        const isLarge = (px) => px >= 18 || px >= 14;
        const visible = (el) => {
          if (!el?.isConnected) return false;
          if (el.closest('.sr-only')) return false;
          for (let n = el; n; n = n.parentElement) {
            if (n.hidden) return false;
            const s = getComputedStyle(n);
            if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
          }
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        };
        document.querySelectorAll('main *, .masthead *, .mini-player *, .footnote *').forEach((el) => {
          if (el.children.length) return;
          if (!visible(el)) return;
          const text = (el.textContent || '').trim();
          if (!text) return;
          const style = getComputedStyle(el);
          if (style.visibility === 'hidden' || style.display === 'none') return;
          const fg = style.color;
          let bgEl = el;
          let bg = 'rgb(18, 19, 16)';
          while (bgEl) {
            const s = getComputedStyle(bgEl);
            if (s.backgroundColor && !s.backgroundColor.includes('rgba(0, 0, 0, 0)') && s.backgroundColor !== 'transparent') {
              bg = s.backgroundColor;
              break;
            }
            bgEl = bgEl.parentElement;
          }
          const parse = (c) => {
            const m = String(c).match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
            return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
          };
          const fgRgb = parse(fg);
          const bgRgb = parse(bg);
          if (!fgRgb || !bgRgb) return;
          const l1 = 0.2126 * ((fgRgb[0] / 255) ** 2.2) + 0.7152 * ((fgRgb[1] / 255) ** 2.2) + 0.0722 * ((fgRgb[2] / 255) ** 2.2);
          const l2 = 0.2126 * ((bgRgb[0] / 255) ** 2.2) + 0.7152 * ((bgRgb[1] / 255) ** 2.2) + 0.0722 * ((bgRgb[2] / 255) ** 2.2);
          const ratio = (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
          const px = parseFloat(style.fontSize) || 14;
          const need = isLarge(px) ? 3 : 4.5;
          if (ratio < need) fails.push(`${text.slice(0, 40)} (${ratio.toFixed(2)}:1)`);
        });
        return fails.slice(0, 3);
      });
      if (contrastFails.length) throw new Error(`${hash} ${width}x${height}: contrast failures: ${contrastFails.join('; ')}`);
    }

    if (errors.length) throw new Error(`${width}x${height}: page errors ${errors.join('; ')}`);
    console.log(`responsive_a11y passed at ${width}x${height}`);
    await page.close();
  }

  await browser.close();
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
