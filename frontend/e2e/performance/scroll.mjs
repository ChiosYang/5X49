// Optional read-only measurement against a running library. No fixtures or writes.
// node e2e/performance/scroll.mjs http://127.0.0.1:3000/zh/library [CPU slowdown]
import { pathToFileURL } from 'node:url';
import { setTimeout as wait } from 'node:timers/promises';
import { chromium } from 'playwright';

// Evaluated inside Chromium. Keep both directions separate: the return trip
// exercises a warm image cache and mounting already visited batches.
export async function measureScroll({ direction, duration }) {
  const grid = document.querySelector('.library-card-title')?.closest('.grid');
  if (!grid || document.documentElement.scrollHeight <= innerHeight) {
    throw new Error('Expected a scrollable 5X49 library');
  }
  const tasks = [];
  const observer = new PerformanceObserver(list => tasks.push(...list.getEntries()));
  observer.observe({ type: 'longtask' });
  const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
  const deltas = [];
  let blank = 0;
  const start = await frame();
  let now = start;
  while (now - start < duration) {
    const last = now;
    now = await frame();
    const progress = Math.min((now - start) / duration, 1);
    const distance = document.documentElement.scrollHeight - innerHeight;
    window.scrollTo({ top: distance * (direction === 1 ? progress : 1 - progress), behavior: 'instant' });
    // Probe one point every ten frames to limit forced layout. This counts
    // actual batch placeholders only, not image load time or normal row gaps.
    if (deltas.length % 10 === 0) {
      const node = document.elementFromPoint(innerWidth * 0.4, innerHeight * 0.5);
      if (node?.closest('[aria-hidden="true"]')?.parentElement === grid) blank++;
    }
    deltas.push(now - last);
  }
  await new Promise(resolve => setTimeout(resolve, 550));
  observer.disconnect();
  const long = tasks.filter(t => t.startTime >= start && t.startTime <= now);
  const images = performance.getEntriesByType('resource').filter(
    e => e.startTime >= start && e.startTime <= now && e.initiatorType === 'img',
  );
  deltas.sort((a, b) => a - b);
  const frames = deltas.length;
  return {
    frames,
    avgFPS: 1000 * frames / (now - start),
    p95: deltas[Math.ceil(frames * 0.95) - 1],
    p99: deltas[Math.ceil(frames * 0.99) - 1],
    maxFrame: deltas.at(-1),
    longFrames: deltas.filter(ms => ms > 40).length,
    tasks: long.length,
    blocking: long.reduce((sum, t) => sum + Math.max(0, t.duration - 50), 0),
    blank,
    probes: Math.ceil(frames / 10),
    imageKB: images.reduce((sum, r) => sum + r.transferSize, 0) / 1024,
  };
}

async function run(url, slowdown) {
  if (!url || !['http:', 'https:'].includes(new URL(url).protocol) || !Number.isFinite(slowdown) || slowdown < 1) {
    throw new Error('Provide a library URL and an optional CPU slowdown factor >= 1');
  }
  const browser = await chromium.launch({ executablePath: process.env.E2E_CHROMIUM_PATH || undefined });
  try {
    for (const width of [1440, 390]) {
      const context = await browser.newContext({ viewport: { width, height: 900 }, hasTouch: width === 390 });
      const page = await context.newPage();
      const cdp = await context.newCDPSession(page);
      await cdp.send('Emulation.setCPUThrottlingRate', { rate: slowdown });
      await page.addInitScript(() => performance.setResourceTimingBufferSize(15000));
      const counts = { requests: 0, streams: 0, detailPrefetches: 0, pages: 0, pageErrors: 0, httpErrors: 0 };
      page.on('pageerror', () => counts.pageErrors++);
      page.on('response', r => { if (r.status() >= 400) counts.httpErrors++; });
      page.on('request', r => {
        counts.requests++;
        const { pathname } = new URL(r.url());
        if (pathname === '/api/library/events') counts.streams++;
        if (pathname === '/api/library/films/page') counts.pages++;
        if (pathname.includes('/library/film_') && r.headers()['next-router-prefetch'] === '1') {
          counts.detailPrefetches++;
        }
      });
      await page.goto(url, { waitUntil: 'domcontentloaded' });
      await page.locator('.library-card-title').first().waitFor();
      await wait(2100);
      const duration = width === 1440 ? 12000 : 21000;
      const down = await page.evaluate(measureScroll, { direction: 1, duration });
      const up = await page.evaluate(measureScroll, { direction: -1, duration });
      console.log(JSON.stringify({ width, slowdown, duration, down, up, counts }));
      await context.close();
    }
  } finally {
    await browser.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await run(process.argv[2], Number(process.argv[3] ?? 1));
}
