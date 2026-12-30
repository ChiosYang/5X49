import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import path from 'node:path';

const backend = process.env.E2E_BACKEND!;
const cards = (page: Page) => page.locator('[id^="film-link-"]');
const titles = (page: Page) => cards(page).locator('h2,h3').allTextContents();
let films: Record<string, string>;
async function control(request: APIRequestContext, action: string) {
  const response = await request.post(`${backend}/__e2e/control`, {
    headers: { 'x-e2e-token': process.env.E2E_TOKEN! }, data: { action } });
  expect(response.ok()).toBeTruthy(); return response.json();
}
test.beforeAll(async ({ request }) => {
  await control(request, 'identity_cleanup');
  films = await control(request, 'library_filter_fixture');
});
test.afterAll(async ({ request }) => { await control(request, 'identity_cleanup'); });
test.beforeEach(async ({ context }) => {
  await context.route('**/*', route => ['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname) ? route.continue() : route.abort('blockedbyclient'));
});

async function openFilters(page: Page) {
  if (!await page.getByRole('dialog', { name: 'Library filters', exact: true }).isVisible()) {
    await page.getByRole('button', { name: 'Filter', exact: true }).click();
    await page.getByRole('button', { name: 'More filters', exact: true }).click();
  }
}

async function openCustomRanges(page: Page) {
  const details = page.getByRole('dialog', {name:'Library filters',exact:true}).locator('details').filter({
    has: page.getByText('Custom ranges', { exact: true }),
  });
  if (await details.getAttribute('open') === null) {
    await details.locator('summary').click();
  }
}

async function combine(page: Page) {
  await page.goto('/en/library');
  await openFilters(page);
  await page.getByRole('searchbox', { name: 'Search library', exact: true }).fill('Orbit');
  await page.getByRole('dialog', { name: 'Library filters', exact: true }).getByRole('radio', { name: 'Watched', exact: true }).check();
  await page.getByLabel('Favorites only', { exact: true }).check();
  await openCustomRanges(page);
  for (const [label, value] of [['Minimum duration','90'],['Maximum duration','120'],
    ['Minimum Film personal rating','3'],['Maximum Film personal rating','5'],['Earliest year','1999'],['Latest year','2001']])
    await page.getByRole('spinbutton', { name: label, exact: true }).fill(value);
  await page.getByRole('button', { name: 'Apply filters', exact: true }).click();
  await expect(cards(page)).toHaveCount(2);
  expect(await titles(page)).toEqual(['Orbit Dawn', 'Orbit Echo']);
  await expect(cards(page).first()).toHaveAttribute('type', 'button'); // Touch controls have hydrated after the native GET.
}

test('a matching snapshot skips the duplicate render while status events and reconnects reconcile', async ({ page }) => {
  // Keep the real server handshake and inject only the later event notifications.
  await page.addInitScript(() => {
    const NativeSource = window.EventSource;
    window.EventSource = class extends NativeSource {
      constructor(url: string | URL, init?: EventSourceInit) {
        super(url, init);
        if (new URL(url, location.href).pathname !== '/api/library/events') return;
        this.addEventListener('connected', event => {
          const data = (event as MessageEvent<string>).data;
          document.documentElement.dataset.handshake = JSON.parse(data).library_revision;
          window.addEventListener('test-library-event', event => {
            this.dispatchEvent(new MessageEvent((event as CustomEvent<string>).detail, { data }));
          });
        }, { once: true });
      }
    };
  });
  const notify = (name: string) => page.evaluate(type => {
    window.dispatchEvent(new CustomEvent('test-library-event', { detail: type }));
  }, name);
  let renders = 0, scans = 0, health = 0;
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/library/sync/status') scans++;
    if (url.pathname === '/api/maintenance/video-health') health++;
    if (url.pathname === '/en/library' && url.searchParams.has('_rsc') &&
      request.headers()['next-router-prefetch'] !== '1') renders++;
  });
  await page.goto('/en/library');
  await expect(cards(page).first()).toHaveAttribute('type', 'button');
  const revision = await page.locator('main[data-library-revision]').getAttribute('data-library-revision');
  expect(revision).toBeTruthy();
  await expect(page.locator('html')).toHaveAttribute('data-handshake', revision!);
  // The first normal status check covers changes during hydration and gives
  // any accidental debounced page refresh enough time to start.
  await expect.poll(() => scans).toBeGreaterThanOrEqual(2);
  expect(renders).toBe(0);
  const previous = { scans, health };
  await notify('library_sync_changed');
  await notify('video_health_attention');
  await expect.poll(() => scans > previous.scans && health > previous.health, { timeout: 3500 }).toBe(true);
  expect(renders).toBe(0);
  await notify('error');
  await notify('connected');
  await expect.poll(() => renders).toBeGreaterThan(0);
});

test('Back rechecks the directory even when the stream has not seen a change', async ({ page }) => {
  await page.goto('/en/library');
  await expect(cards(page).first()).toBeVisible();
  await page.getByRole('button', { name: 'Menu', exact: true }).click();
  await page.getByRole('link', { name: 'Explore', exact: true }).click();
  await page.waitForURL('**/en/explore');
  // External file changes do not publish an event with the watcher off.
  // A history restore must do a fresh server read even for a cached grid.
  const reread = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/en/library' && url.searchParams.has('_rsc') &&
      response.request().headers()['next-router-prefetch'] !== '1' && response.ok();
  });
  await page.goBack();
  await expect(cards(page).first()).toBeVisible();
  await reread;
});

test('all conditions, sorting, reload, detail return and history retain one committed URL', async ({ page }) => {
  await combine(page);
  await page.getByRole('button', { name: 'Sort', exact: true }).click();
  await page.getByRole('link', { name: 'Duration', exact: true }).click();
  await expect.poll(() => titles(page)).toEqual(['Orbit Echo', 'Orbit Dawn']);
  const url = page.url();
  await page.reload();
  await openFilters(page);
  await expect(page.getByLabel('Minimum duration', { exact: true })).toHaveValue('90');
  await expect(page.getByLabel('Favorites only', { exact: true })).toBeChecked();
  await page.keyboard.press('Escape');
  const first = cards(page).first();
  const id = await first.getAttribute('id');
  await expect(first).toHaveAttribute("type", "button");
  await first.click();
  await page.getByRole("link", {name:"View film details",exact:true}).click();
  await page.getByRole('button', { name: /^(Return to library|Back)$/i }).click();
  await expect(page).toHaveURL(url);
  await expect(page.locator(`#${id}`)).toBeFocused();
  await openFilters(page);
  await page.getByLabel('Latest year', { exact: true }).fill('1999');
  await page.getByRole('button', { name: 'Apply filters', exact: true }).click();
  await expect(cards(page)).toHaveCount(1);
  await page.goBack();
  await expect(page).toHaveURL(url);
  await expect.poll(() => titles(page)).toEqual(['Orbit Echo', 'Orbit Dawn']);
  await expect(cards(page).first()).toHaveAttribute('type', 'button');
  await openFilters(page);
  await expect(page.getByLabel('Latest year', { exact: true })).toHaveValue('2001');
  await expect.poll(() => titles(page)).toEqual(['Orbit Echo', 'Orbit Dawn']);
});

test('empty, invalid ranges, clear all, legacy favorite and continuous browsing are deterministic', async ({ page }) => {
  await combine(page);
  await openFilters(page);
  await page.getByRole('searchbox', { name: 'Search library', exact: true }).fill('no-match');
  await page.getByRole('button', { name: 'Apply filters', exact: true }).click();
  await expect(cards(page)).toHaveCount(0);
  await expect(page.getByText('No films match “no-match”. Try a different title or keyword.', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Clear all conditions', exact: true }).click();
  await expect(cards(page)).toHaveCount(40);
  await openFilters(page);
  await openCustomRanges(page);
  for (const field of ['Minimum duration','Maximum duration','Minimum Film personal rating','Maximum Film personal rating','Earliest year','Latest year'])
    await expect(page.getByLabel(field, { exact: true })).toHaveValue('');
  await expect(page.getByLabel('Favorites only', { exact: true })).not.toBeChecked();
  await page.goto('/en/library?filter=favorite');
  await expect(cards(page)).toHaveCount(3);
  await openFilters(page);
  await expect(page.getByLabel('Favorites only', { exact: true })).toBeChecked();
  await page.goto('/en/library?q=Shelf&duration_min=80&duration_max=80&year_min=1980&year_max=1980');
  await expect(cards(page)).toHaveCount(40);
  await expect(page.getByRole('link', { name: 'Next page', exact: true })).toHaveCount(0);
  await cards(page).last().scrollIntoViewIfNeeded();
  await expect(cards(page)).toHaveCount(42);
  expect(await titles(page)).toEqual(Array.from({length:42}, (_,i) => 'Shelf '+String(i).padStart(2,'0')));
  expect(new URL(page.url()).searchParams.get('year_min')).toBe('1980');
  await openFilters(page);
  await page.getByLabel('Earliest year', { exact: true }).fill('2001');
  const before = page.url();
  await page.getByRole('button', { name: 'Apply filters', exact: true }).click();
  await expect(page.getByRole('form', {name:'Library filters'}).getByRole('alert')).toContainText('Check Release year');
  expect(page.url()).toBe(before);
  await page.goto('/en/library?duration_min=120&duration_max=90');
  await openFilters(page);
  await expect(page.getByRole('form', {name:'Library filters'}).getByRole('alert')).toContainText('Check Duration');
  await expect(cards(page)).toHaveCount(0);
});

test('search handoff, unsubmitted drafts and consecutive applies do not show stale results', async ({ page }) => {
  await page.goto('/en/search?q=Orbit');
  await expect(page).toHaveURL(/\/en\/library\?q=Orbit$/);
  await openFilters(page);
  await expect(page.getByRole('searchbox', { name: 'Search library', exact: true })).toHaveValue('Orbit');
  await expect(cards(page)).toHaveCount(5);
  await openCustomRanges(page);
  await page.getByLabel('Minimum duration', { exact: true }).fill('120');
  await expect(cards(page)).toHaveCount(5);
  await page.reload();
  await openFilters(page);
  await openCustomRanges(page);
  await expect(page.getByLabel('Minimum duration', { exact: true })).toHaveValue('');
  const submissions: string[] = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (request.isNavigationRequest() && url.pathname === '/en/library') submissions.push(url.searchParams.get('q') || '');
  });
  for (const query of ['Orbit Dawn', 'Orbit Echo', 'Orbit Dawn']) {
    // A native GET can display the next card before its touch controls hydrate.
    await expect(cards(page).first()).toHaveAttribute('type', 'button');
    await openFilters(page);
    await page.getByRole('searchbox', { name: 'Search library', exact: true }).fill(query);
    await page.getByRole('button', { name: 'Apply filters', exact: true }).dblclick();
    await expect(cards(page).locator('h2,h3')).toHaveText([query]);
  }
  expect(submissions).toEqual(['Orbit Dawn', 'Orbit Echo', 'Orbit Dawn']);
});

test('favorite plus watched mutation reconciles without restoring a removed card', async ({ page, request }) => {
  await combine(page);
  const response = await request.put(`${backend}/films/${films['Orbit Dawn']}/profile-state`, { data: { favorite: false } });
  expect(response.ok()).toBeTruthy();
  await expect(cards(page)).toHaveCount(1);
  await page.reload();
  expect(await titles(page)).toEqual(['Orbit Echo']);
  expect((await request.put(`${backend}/films/${films['Orbit Dawn']}/profile-state`, { data: { favorite: true } })).ok()).toBeTruthy();
});

for (const locale of ['en', 'zh']) test(`a mutation before event subscription reconciles in ${locale} despite a stale locale cookie`, async ({ page, request }) => {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route('**/api/library/events', async route => {
    await gate;
    // The initial document's stream can be cancelled by the filter navigation.
    await route.continue().catch(() => {});
  });
  try {
    await combine(page);
    if (locale === 'zh') {
      const localized = new URL(page.url());
      localized.pathname = '/zh/library';
      await page.goto(localized.toString());
      await expect(cards(page)).toHaveCount(2);
    }
    await expect(page.locator('html')).toHaveAttribute('lang', locale);
    expect((await request.put(`${backend}/films/${films['Orbit Dawn']}/profile-state`, { data: { favorite: false } })).ok()).toBeTruthy();
    // No subscriber existed for this mutation; replaying an event is not required.
    await expect(cards(page)).toHaveCount(2);
    // A prefetch response from the previous locale can arrive after navigation.
    await page.context().addCookies([{ name: 'NEXT_LOCALE', value: locale === 'zh' ? 'en' : 'zh', domain: new URL(page.url()).hostname, path: '/' }]);
    release();
    await expect.poll(() => titles(page)).toEqual(['Orbit Echo']);
    await expect(page.locator('html')).toHaveAttribute('lang', locale);
    await page.reload();
    await expect.poll(() => titles(page)).toEqual(['Orbit Echo']);
    await expect(page.locator('html')).toHaveAttribute('lang', locale);
  } finally {
    release();
    expect((await request.put(`${backend}/films/${films['Orbit Dawn']}/profile-state`, { data: { favorite: true } })).ok()).toBeTruthy();
  }
});

test('prefetching the previous language cannot overwrite the current locale cookie', async ({ request }) => {
  const previous = await request.get('/en/search', { maxRedirects: 0, headers: { cookie: 'NEXT_LOCALE=zh', 'next-router-prefetch': '1' } });
  expect(previous.status()).toBe(307);
  expect(previous.headers()['set-cookie'] || '').not.toContain('NEXT_LOCALE=');
  const navigation = await request.get('/en/search', { maxRedirects: 0, headers: { cookie: 'NEXT_LOCALE=zh' } });
  expect(navigation.status()).toBe(307);
  expect(navigation.headers()['set-cookie']).toContain('NEXT_LOCALE=en');
});

test('only personal overall stars match; external and Viewing scores cannot fill an unrated Film', async ({ page, request }) => {
  await page.goto('/en/library?q=Orbit&rating_min=5&rating_max=5');
  await expect.poll(() => titles(page)).toEqual(['Orbit Echo']);
  await openFilters(page);
  await expect(page.getByLabel('Minimum Film personal rating', {exact:true})).toHaveValue('5');
  await page.keyboard.press('Escape');
  expect((await request.put(`${backend}/films/${films['Orbit Echo']}/profile-state`, {data:{rating:2}})).ok()).toBeTruthy();
  await expect(cards(page)).toHaveCount(0);
  await page.reload();
  await expect(cards(page)).toHaveCount(0);
  expect((await request.put(`${backend}/films/${films['Orbit Echo']}/profile-state`, {data:{rating:5}})).ok()).toBeTruthy();
  await page.goto('/en/library?q=Orbit&rating_min=1');
  await expect.poll(() => titles(page)).toEqual(['Orbit Dawn','Orbit Echo','Orbit Else']);
  await page.getByRole('link',{name:'Clear all conditions',exact:true}).click();
  await expect(page.locator(`#film-link-${films['Orbit Unknown']}`)).toBeVisible();
});

test('a delayed earlier document response cannot replace a newer filter navigation', async ({ page }) => {
  await page.goto('/en/library');
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  let reached!: () => void;
  const waiting = new Promise<void>(resolve => { reached = resolve; });
  await page.route(url => url.pathname === '/en/library' && url.searchParams.get('q') === 'Orbit Dawn', async route => {
    const response = await route.fetch();
    reached();
    await gate;
    await route.fulfill({ response }).catch(() => {}); // A cancelled document is expected.
  });
  const earlier = page.goto('/en/library?q=Orbit%20Dawn').catch(error => {
    expect(String(error)).toMatch(/ERR_ABORTED|interrupted/i);
  });
  await waiting;
  await page.goto('/en/library?q=Orbit%20Echo');
  release();
  await earlier;
  await expect.poll(() => titles(page)).toEqual(['Orbit Echo']);
  await openFilters(page);
  await expect(page.getByRole('searchbox', {name:'Search library',exact:true})).toHaveValue('Orbit Echo');
});

test('desktop and narrow Chinese layout preserve title/navigation and expose all controls', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.goto('/zh/library?q=Orbit&filter=watched&favorite=true&duration_min=90&duration_max=120&rating_min=3&rating_max=5&year_min=1999&year_max=2001');
  await expect(cards(page)).toHaveCount(2);
  await expect(page.locator('h1')).toHaveClass(/type-display-editorial/);
  await page.screenshot({ path: path.join('e2e-artifacts', 'library-filters-desktop-zh.png'), fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: '筛选', exact: true }).click();
  await page.screenshot({ path: path.join('e2e-artifacts', 'library-filters-menu-zh-390.png'), fullPage: true });
  await page.getByRole('button', { name: '更多筛选', exact: true }).click();
  await expect(page.getByRole('button', { name: '应用筛选', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: path.join('e2e-artifacts', 'library-filters-narrow-zh.png'), fullPage: true });
  expect(errors).toEqual([]);
});

test('filter icon secondary menu, preset pills, removable chips, and collapsible custom ranges simplify everyday filtering', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/en/library');

  // 0. No persistent quick-filter pill bar clutters the page at rest
  await expect(page.getByRole('group', { name: 'Quick filters', exact: true })).toHaveCount(0);

  // Clearing an uncommitted draft on an unfiltered URL resets and closes the drawer
  await openFilters(page);
  const initialDialog = page.getByRole('dialog', { name: 'Library filters', exact: true });
  await initialDialog.getByRole('button', { name: '4★+', exact: true }).click();
  await expect(initialDialog.getByRole('button', { name: '4★+', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await initialDialog.getByRole('link', { name: 'Clear all conditions', exact: true }).click();
  await expect(initialDialog).toHaveCount(0);
  await openFilters(page);
  await expect(page.getByRole('dialog', { name: 'Library filters', exact: true }).getByRole('button', { name: '4★+', exact: true })).toHaveAttribute('aria-pressed', 'false');
  await page.keyboard.press('Escape');

  // 1. Secondary menu under the Filter icon provides one-click All / Unwatched / Watched + Favorites without opening the drawer
  // Keyboard open -> Tab into menu -> Escape returns focus; outside click dismisses; navigation preserves trigger focus
  const filterBtn = page.getByRole('button', { name: 'Filter', exact: true });
  await filterBtn.focus();
  await page.keyboard.press('Enter');
  const quickMenu = page.getByRole('group', { name: 'Quick filters', exact: true });
  await expect(quickMenu).toBeVisible();
  await page.keyboard.press('Tab');
  await expect(quickMenu.getByRole('link', { name: 'All', exact: true })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(quickMenu).toHaveCount(0);
  await expect(filterBtn).toBeFocused();

  await filterBtn.click();
  await expect(quickMenu).toBeVisible();
  await page.locator('h1').click();
  await expect(quickMenu).toHaveCount(0);

  await filterBtn.click();
  await expect(quickMenu).toBeVisible();
  await page.screenshot({ path: path.join('e2e-artifacts', 'library-filters-menu-en-1440.png') });
  await quickMenu.getByRole('link', { name: 'Unwatched', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('filter')).toBe('unwatched');
  await expect(filterBtn).toBeFocused();

  await filterBtn.click();
  await page.getByRole('group', { name: 'Quick filters', exact: true }).getByRole('link', { name: 'Favorites', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('favorite')).toBe('true');
  await expect(cards(page)).toHaveCount(1);
  expect(await titles(page)).toEqual(['Orbit Else']);
  await expect(filterBtn).toBeFocused();

  // 2. Drawer starts with Custom ranges and Filter rules collapsed; one-click presets fill bounds
  await openFilters(page);
  const dialog = page.getByRole('dialog', { name: 'Library filters', exact: true });
  const customDetails = dialog.locator('details').filter({ has: page.getByText('Custom ranges', { exact: true }) });
  const rulesDetails = dialog.locator('details').filter({ has: page.getByText('Filter rules', { exact: true }) });
  await expect(customDetails).toHaveCount(1);
  await expect(rulesDetails).toHaveCount(1);
  await expect(customDetails).toHaveJSProperty('open', false);
  await expect(rulesDetails).toHaveJSProperty('open', false);

  // Toggle a preset on and off, then apply 3★+ and 90–120m across All favorites
  await dialog.getByRole('radio', { name: 'All', exact: true }).check();
  const preset2000s = dialog.getByRole('button', { name: '2000s', exact: true });
  await preset2000s.click();
  await expect(preset2000s).toHaveAttribute('aria-pressed', 'true');
  await preset2000s.click();
  await expect(preset2000s).toHaveAttribute('aria-pressed', 'false');

  await dialog.getByRole('button', { name: '3★+', exact: true }).click();
  await dialog.getByRole('button', { name: '90–120m', exact: true }).click();
  await dialog.getByRole('button', { name: 'Apply filters', exact: true }).click();

  await expect.poll(() => new URL(page.url()).searchParams.get('rating_min')).toBe('3');
  await expect.poll(() => new URL(page.url()).searchParams.get('duration_min')).toBe('90');
  await expect.poll(() => new URL(page.url()).searchParams.get('duration_max')).toBe('120');
  await expect.poll(() => titles(page)).toEqual(['Orbit Dawn', 'Orbit Echo', 'Orbit Else']);

  // 3. Quick-filter menu preserves existing ranges, query, and non-default sort; removable chips clear one condition
  await page.goto('/en/library?sort=duration&dir=desc&q=Orbit&rating_min=3');
  await page.getByRole('button', { name: 'Filter', exact: true }).click();
  await page.getByRole('group', { name: 'Quick filters', exact: true }).getByRole('link', { name: 'Watched', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('filter')).toBe('watched');
  expect(new URL(page.url()).searchParams.get('sort')).toBe('duration');
  expect(new URL(page.url()).searchParams.get('q')).toBe('Orbit');
  expect(new URL(page.url()).searchParams.get('rating_min')).toBe('3');

  await page.getByRole('button', { name: 'Filter', exact: true }).click();
  await page.getByRole('group', { name: 'Quick filters', exact: true }).getByRole('link', { name: 'Favorites', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('favorite')).toBe('true');
  expect(new URL(page.url()).searchParams.get('filter')).toBe('watched');

  const applied = page.getByLabel('Applied filters', { exact: true });
  await applied.getByRole('link', { name: /Remove filter: Favorites only/ }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('favorite')).toBeNull();
  expect(new URL(page.url()).searchParams.get('filter')).toBe('watched');
  expect(new URL(page.url()).searchParams.get('rating_min')).toBe('3');

  // 4. Secondary menu and drawer stay within viewport bounds on narrow, tablet & desktop viewports in en and zh
  for (const [locale, quickLabel, filterLabel, moreLabel] of [
    ['en', 'Quick filters', 'Filter', 'More filters'],
    ['zh', '快捷筛选', '筛选', '更多筛选'],
  ] as const) {
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto(`/${locale}/library?filter=unwatched&favorite=true`);
      await expect(page.getByRole('group', { name: quickLabel, exact: true })).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await page.getByRole('button', { name: filterLabel, exact: true }).click();
      const menu = page.getByRole('group', { name: quickLabel, exact: true });
      await expect(menu).toBeVisible();
      const box = (await menu.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width + 1);
      if (locale === 'zh' && width === 1440) {
        await page.screenshot({ path: path.join('e2e-artifacts', 'library-filters-menu-zh-1440.png') });
      }
      await menu.getByRole('button', { name: moreLabel, exact: true }).click();
      const narrowDialog = page.getByRole('dialog');
      await expect(narrowDialog).toBeVisible();
      expect(await narrowDialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(page.getByRole('button', { name: filterLabel, exact: true })).toBeFocused();
    }
  }
});
