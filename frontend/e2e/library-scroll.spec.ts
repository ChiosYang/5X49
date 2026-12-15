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
  await expect(page.getByRole('dialog')).toBeVisible();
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
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});
