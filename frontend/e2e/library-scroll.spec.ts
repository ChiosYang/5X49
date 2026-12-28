import { test, expect, type APIRequestContext, type Page } from '@playwright/test';

async function control(request: APIRequestContext, action: string) {
  const result = await request.post(`${process.env.E2E_BACKEND}/__e2e/control`, {
    headers: { 'x-e2e-token': process.env.E2E_TOKEN! }, data: { action, mode: 'scroll' },
  });
  expect(result.ok()).toBeTruthy();
}

test.beforeAll(async ({ request }) => {
  await control(request, 'identity_cleanup');
  await control(request, 'library_filter_fixture');
});
test.afterAll(async ({ request }) => { await control(request, 'identity_cleanup'); });
test.beforeEach(async ({ context }) => {
  await context.route('**/*', route => ['127.0.0.1','localhost'].includes(new URL(route.request().url()).hostname)
    ? route.continue() : route.abort('blockedbyclient'));
});

const cards = (page: Page) => page.locator('.library-card-title');
const href = '/en/library?q=Archive&sort=duration&dir=asc&year_min=1990';

test.describe('desktop scroll batches', () => {
  test.use({ hasTouch: false, viewport: { width: 1440, height: 900 } });
  test('Back restores actions under a stationary pointer', async ({ page }) => {
    await page.goto(href);
    const first = page.locator('.library-card-media').first();
    await expect(first).toBeInViewport();
    const box = (await first.boundingBox())!;
    await page.getByRole('button', { name: 'Menu', exact: true }).click();
    await page.getByRole('link', { name: 'Explore', exact: true }).click();
    await page.waitForURL('**/en/explore');
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.goBack();
    await expect(first.locator('.library-card-inspector')).toBeVisible();
    await expect(first.getByRole('button', { name: 'Favorite', exact: true })).toBeVisible();
    await page.mouse.move(0, 0);
    await expect(first.locator('.library-card-inspector')).toBeHidden();
  });

  test('a slow overlapping batch is requested once and its actions work on first focus and hover', async ({ page }) => {
    // Isolate scrolling from the independent event-stream reconciliation.
    await page.route('**/api/library/events', route => route.fulfill({ status: 204 }));
    const detailRequests: string[] = [];
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.includes('/library/film_')) detailRequests.push(url.pathname);
    });
    let requests = 0;
    let release!: () => void;
    const gate = new Promise<void>(resolve => { release = resolve; });
    await page.route(url => url.pathname === '/api/library/films/page' && url.searchParams.get('offset') === '40', async route => {
      requests++;
      await gate;
      await route.continue();
    });
    await page.goto(href);
    await expect(page.getByRole('slider')).toBeVisible();
    const media = page.locator('.library-card-media');
    const top = (await media.first().boundingBox())!.y;
    const pitch = (await media.nth(4).boundingBox())!.y - top;
    try {
      await page.evaluate(y => window.scrollTo(0, y), top + 6 * pitch);
      await expect.poll(() => requests).toBe(1);
      await page.evaluate(y => window.scrollTo(0, y), top + 16 * pitch);
      await expect(cards(page).filter({ hasText: 'Archive 080' })).toHaveCount(1);
    } finally { release(); }
    const card = (title: string) => media.filter({ has: page.getByRole('link', { name: title, exact: true }) });
    const focused = card('Archive 068');
    await focused.getByRole('link').focus();
    await page.keyboard.press('Tab');
    await expect(focused.getByRole('button', { name: 'Mark Watched' })).toBeFocused();
    await page.keyboard.press('Escape');
    const hovered = card('Archive 069');
    await hovered.getByRole('link').hover();
    await expect(hovered.getByRole('button', { name: 'Favorite' })).toBeVisible();
    expect(requests).toBe(1);
    expect(detailRequests).toEqual([]);
  });

  test('a rapid jump back does not lose an already loaded batch', async ({ page }) => {
    await page.route('**/api/library/events', route => route.fulfill({ status: 204 }));
    await page.goto(href);
    const media = page.locator('.library-card-media');
    const top = (await media.first().boundingBox())!.y;
    const pitch = (await media.nth(4).boundingBox())!.y - top;
    const jump = (row: number) => page.evaluate(y => window.scrollTo(0, y), top + row * pitch);
    await jump(13);
    const target = cards(page).filter({ hasText: 'Archive 052' });
    await expect(target).toBeInViewport();
    const distant = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/api/library/films/page' && url.searchParams.get('offset') === '160';
    });
    await jump(43);
    await distant;
    await jump(13);
    await expect(target).toBeInViewport();
    await expect(cards(page).filter({ hasText: 'Archive 172' })).toHaveCount(0);
    await target.focus();
    await expect(target).toBeFocused();
    // Next also mounts a route announcer with role="alert".
    await expect(page.getByRole('button', { name: 'Retry loading films', exact: true })).toHaveCount(0);
  });

  test('opening film details via desktop artwork and title links from scrolled non-overlay lists starts at the top', async ({ page }) => {
    const assertStartsAtTop = async (sourceUrl: string, expectedPath: string, clickTarget: () => ReturnType<Page['locator']>) => {
      await page.goto(sourceUrl);
      await expect(cards(page).first()).toBeVisible();
      const landingUrl = page.url();
      expect(new URL(landingUrl).pathname).toBe(expectedPath);
      await page.evaluate(() => window.scrollTo(0, 2400));
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(1500);
      const target = clickTarget();
      await target.scrollIntoViewIfNeeded();
      const expectedScrollY = await page.evaluate(() => window.scrollY);
      const graphDone = page.waitForResponse(response => /\/api\/films\/film_[^/]+\/graph/.test(new URL(response.url()).pathname));
      await target.click();
      await expect(page).toHaveURL(/\/(?:en\/)?library\/film_/);
      await expect(page.getByRole('dialog')).toHaveCount(0);
      await graphDone;
      await expect(page.locator('h1').first()).toBeInViewport();
      expect(await page.evaluate(() => window.scrollY)).toBe(0);
      await page.getByRole('button', { name: /^(Return to Library|返回资料库)$/i }).click();
      await expect(page).toHaveURL(landingUrl);
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBeCloseTo(expectedScrollY, -1);
    };

    await assertStartsAtTop('/zh', '/', () => page.getByRole('link', { name: 'Archive 040', exact: true }));
    await assertStartsAtTop('/en', '/en', () => cards(page).filter({ hasText: 'Archive 040' }));
    await assertStartsAtTop('/en/explore/search?q=Archive&mode=keyword', '/en/explore/search', () => cards(page).last());
    await assertStartsAtTop('/en/explore/collections/decade/1990', '/en/explore/collections/decade/1990', () => cards(page).last());
  });
});

test('drag jumps directly to a distant batch, restores detail and releases offscreen cards', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const offsets = new Set<number>();
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/library/films/page') offsets.add(Number(url.searchParams.get('offset')));
  });
  await page.goto(href);
  const index = page.getByRole('slider', { name: 'Jump to a film' });
  await expect(index).toHaveAttribute('aria-valuetext', '60′, film 1 of 201');
  const box = (await index.boundingBox())!;
  const lastColumn = (await cards(page).nth(3).boundingBox())!;
  expect(box.x).toBeGreaterThanOrEqual(lastColumn.x + lastColumn.width - 1);
  expect(box.width).toBeGreaterThanOrEqual(24);
  await page.mouse.move(box.x + 10, box.y + box.height - 20);
  await page.mouse.down();
  await page.mouse.move(box.x + 10, box.y + box.height - 1);
  await page.mouse.up();
  await expect(cards(page).last()).toHaveText(/Archive 200/);
  await expect(cards(page).last()).toBeInViewport();
  await expect(index).toHaveAttribute('aria-valuetext', '260′, film 201 of 201');
  expect(offsets.has(200)).toBeTruthy();
  expect(offsets.has(80)).toBeFalsy();
  expect(await cards(page).count()).toBeLessThanOrEqual(120);
  const y = await page.evaluate(() => scrollY);
  await cards(page).last().click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('h1')).toBeInViewport();
  expect(await dialog.evaluate(el => el.scrollTop)).toBe(0);
  await page.keyboard.press('Escape');
  await expect(page).toHaveURL(href);
  await expect.poll(() => page.evaluate(() => scrollY)).toBeCloseTo(y, -1);
  await page.reload();
  await expect(cards(page).last()).toBeInViewport();
  await expect(cards(page).last()).toHaveText(/Archive 200/);
  await index.press('Home');
  await expect(cards(page).first()).toHaveText(/Archive 000/);
  await expect(cards(page).first()).toBeInViewport();
  await page.reload();
  await expect(cards(page).first()).toHaveText(/Archive 000/);
  await expect(cards(page).first()).toBeInViewport();
});

test('three columns cross batch boundaries in both directions without missing or repeating films', async ({ page }) => {
  await page.setViewportSize({ width: 1120, height: 830 });
  await page.goto('/zh/library?q=Archive&sort=title&dir=asc');
  const index = page.getByRole('slider', { name: '快速定位影片' });
  await expect(index).toHaveAttribute('aria-valuetext','A，第 1 部，共 201 部');
  const title = (id: number) => 'Archive '+String(id).padStart(3,'0');
  for (const id of [35, 70, 110, 152, 188, 166, 156, 126, 117, 86, 79, 46, 39, 7, 2]) {
    const target = cards(page).filter({hasText:title(id)});
    await target.scrollIntoViewIfNeeded({timeout: 6500});
    await expect(target).toBeInViewport();
    const neighbor = id === 2 ? 0 : Math.min(200, Math.round(id/40)*40);
    await expect(cards(page).filter({hasText:title(neighbor)})).toHaveCount(1);
    await expect.poll(async () => {
      const titles = await cards(page).locator('h3').allTextContents();
      return titles.length > 0 && titles.every((name,i)=>name===title(Number(titles[0].slice(-3))+i));
    }).toBeTruthy();
  }
});

test('scroll prefetch respects filters, retries locally and collapses in the mobile gutter', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  let fail = true;
  await page.route(url => url.pathname === '/api/library/films/page' && url.searchParams.get('offset') === '40', route => {
    const params = new URL(route.request().url()).searchParams;
    for (const [key, value] of new URL(href, 'http://localhost').searchParams)
      expect(params.get(key === 'dir' ? 'direction' : key)).toBe(value);
    return fail ? route.fulfill({status:503}) : route.continue();
  });
  await page.goto(href);
  const index = page.getByRole('slider');
  await expect(index).toBeVisible();
  const width = (await cards(page).first().boundingBox())!.width;
  await cards(page).last().scrollIntoViewIfNeeded();
  const retry = page.getByRole('button',{name:'Retry loading films'});
  await expect(retry).toBeVisible();
  fail = false;
  await retry.click();
  await expect(cards(page).nth(40)).toHaveText(/Archive 040/);
  await expect(retry).toHaveCount(0);
  await expect(index.locator('..')).not.toHaveAttribute('data-scrolling','true');
  expect((await cards(page).first().boundingBox())!.width).toBe(width);
  const box = (await index.boundingBox())!;
  await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
  await expect(cards(page).filter({hasText:'Archive 100'})).toBeInViewport();
  await index.press('End');
  await expect(cards(page).last()).toHaveText(/Archive 200/);
  await expect(cards(page).last()).toBeInViewport();
  const lastCard = page.locator('.library-card-media').last();
  await lastCard.locator('button[id^="film-link-"]').tap();
  await expect(lastCard.getByRole('link', { name: 'View film details' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  const libraryY = await page.evaluate(() => window.scrollY);
  await lastCard.getByRole('link', { name: 'View film details' }).tap();
  const overlay = page.getByRole('dialog');
  await expect(overlay).toBeVisible();
  await expect(overlay.locator('h1')).toBeInViewport();
  expect(await overlay.evaluate(el => el.scrollTop)).toBe(0);
  await overlay.locator('[data-dialog-initial-focus]').click();
  await expect(page).toHaveURL(href);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeCloseTo(libraryY, -1);
});

test('touch inspector detail link from scrolled home starts at the top and restores return scroll', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/en');
  await expect(cards(page).first()).toBeVisible();
  const landingUrl = page.url();
  await page.evaluate(() => window.scrollTo(0, 2400));
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(1500);
  const trigger = page.getByRole('button', { name: 'Actions for Archive 012', exact: true });
  await trigger.scrollIntoViewIfNeeded();
  const expectedScrollY = await page.evaluate(() => window.scrollY);
  await trigger.tap();
  const detailsLink = trigger.locator('..').getByRole('link', { name: 'View film details', exact: true });
  await expect(detailsLink).toBeVisible();
  const graphDone = page.waitForResponse(response => /\/api\/films\/film_[^/]+\/graph/.test(new URL(response.url()).pathname));
  await detailsLink.tap();
  await expect(page).toHaveURL(/\/en\/library\/film_/);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await graphDone;
  await expect(page.locator('h1').first()).toBeInViewport();
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  await page.getByRole('button', { name: 'Return to Library', exact: true }).click();
  await expect(page).toHaveURL(landingUrl);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeCloseTo(expectedScrollY, -1);
});
