import { test, expect, type APIRequestContext } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import path from 'node:path';

test.describe.configure({ mode: 'serial' });

const backend = process.env.E2E_BACKEND!;
const root = process.env.E2E_ROOT!;
let ids: string[] = [];

async function control(request: APIRequestContext, action: string) {
  const response = await request.post(`${backend}/__e2e/control`, {
    headers: { 'x-e2e-token': process.env.E2E_TOKEN! },
    data: { action },
  });
  expect(response.ok()).toBeTruthy();
  return response.json();
}

test.beforeAll(async ({ request }) => {
  await control(request, 'achievement_cleanup');
  const seeded = await control(request, 'achievement_fixture');
  ids = seeded.ids;
});

test.afterAll(async ({ request }) => {
  await control(request, 'achievement_cleanup');
});

test.beforeEach(async ({ context }) => {
  await context.route('**/*', (route) => (
    ['127.0.0.1', 'localhost'].includes(new URL(route.request().url()).hostname)
      ? route.continue()
      : route.abort('blockedbyclient')
  ));
});

test('Track A: Diary quick log, URL-backed filters, and in-place viewing edit', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/en/diary');

  // 1. Direct "Log viewing" modal from Diary page
  await page.getByRole('button', { name: 'Log viewing', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Log a viewing', exact: true });
  await expect(dialog).toBeVisible();
  const searchBox = dialog.getByRole('searchbox', { name: 'Choose a film from your library', exact: true });
  await searchBox.fill('Midnight');
  await dialog.getByRole('button', { name: /Midnight/ }).first().click();

  // Sync star slider and record notes
  const starSlider = dialog.getByRole('slider', { name: "This viewing's star rating", exact: true });
  await starSlider.fill('5');
  await expect(dialog.getByRole('combobox', { name: "This viewing's rating", exact: true })).toHaveValue('5');
  await dialog.getByLabel("This viewing's notes", { exact: false }).fill('Quick logged from diary');
  await dialog.getByRole('button', { name: 'Record', exact: true }).click();
  await expect(dialog.getByText('Viewing recorded.', { exact: true })).toBeVisible();
  await dialog.getByRole('button', { name: 'Close', exact: true }).first().click();
  await expect(dialog).toBeHidden();

  await expect(page.locator('article').filter({ hasText: 'Midnight' }).first()).toBeVisible();

  // 2. URL-backed filters: Rewatches + Min rating + reload persistence
  await page.getByRole('button', { name: 'Rewatches', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('rewatch_only')).toBe('true');
  await expect(page.locator('article')).toHaveCount(2);
  await expect(page.locator('article').first()).toContainText('Emerald');

  await page.getByLabel('Filter by minimum rating', { exact: true }).selectOption('5');
  await expect.poll(() => new URL(page.url()).searchParams.get('min_rating')).toBe('5');
  await expect(page.locator('article')).toHaveCount(1);

  await page.reload();
  await expect(page.locator('article')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'Rewatches', exact: true })).toHaveAttribute('aria-pressed', 'true');

  // Clear filters and search by title
  await page.getByRole('button', { name: 'Clear filters', exact: true }).click();
  await expect.poll(() => new URL(page.url()).search).toBe('');
  await expect(page.locator('article')).toHaveCount(6);

  const filterSearch = page.getByRole('searchbox', { name: 'Filter diary by title', exact: true });
  await filterSearch.fill('Sand');
  await filterSearch.press('Enter');
  await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBe('Sand');
  await expect(page.locator('article')).toHaveCount(1);

  // 3. In-place edit renders #viewing-editor directly inside the clicked <article>,
  // and keeps the unsaved draft mounted across an uncached filter switch.
  const sandCard = page.locator('article').first();
  await sandCard.getByRole('button', { name: 'Edit viewing', exact: true }).click();
  const inlineEditor = sandCard.locator('#viewing-editor');
  await expect(inlineEditor).toBeVisible();
  await inlineEditor.getByLabel("This viewing's notes", { exact: false }).fill('Edited in place');
  await page.getByRole('button', { name: 'With notes', exact: true }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('has_notes')).toBe('true');
  await expect(page.locator('#viewing-editor').getByLabel("This viewing's notes", { exact: false })).toHaveValue('Edited in place');
  await page.locator('#viewing-editor').getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.locator('#viewing-editor').getByText('Viewing updated.', { exact: true })).toBeVisible();
});

test('Track B: Global / and Ctrl+K shortcuts and Quick Jump direct film navigation', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/en/diary');

  const nav = page.locator('nav.navigation-bar');
  const searchInput = nav.getByRole('searchbox', { name: 'Search term', exact: true });

  // Pressing / while focused inside an input must NOT hijack focus
  const filterSearch = page.getByRole('searchbox', { name: 'Filter diary by title', exact: true });
  await filterSearch.focus();
  await page.keyboard.press('/');
  await expect(filterSearch).toBeFocused();
  await filterSearch.evaluate((el) => (el as HTMLElement).blur());

  // Pressing / opens navigation search
  await page.keyboard.press('/');
  await expect(searchInput).toBeFocused();
  await searchInput.press('Escape');
  await expect(nav.getByRole('search')).toHaveCount(0);

  // Pressing Ctrl+K opens navigation search
  await page.keyboard.press('Control+k');
  await expect(searchInput).toBeFocused();

  // Default Enter with activeIndex=-1 still submits full Library search
  await searchInput.fill('Clockwork');
  const listbox = nav.getByRole('listbox', { name: 'Quick jump to films', exact: true });
  await expect(listbox).toBeVisible();
  await expect(listbox.getByRole('option').first()).toContainText('Clockwork');
  await searchInput.press('Enter');
  await expect.poll(() => new URL(page.url()).pathname + new URL(page.url()).search).toBe('/en/library?q=Clockwork');

  // Reopen via Ctrl+K, then ArrowDown + Enter jumps directly to film detail
  await page.keyboard.press('Control+k');
  await expect(searchInput).toBeFocused();
  await expect(listbox).toBeVisible();
  await searchInput.press('ArrowDown');
  await expect(listbox.getByRole('option').first()).toHaveAttribute('aria-selected', 'true');
  await searchInput.press('Enter');
  await expect(page).toHaveURL(new RegExp(`/en/library/${ids[6]}$`));
});

test('Track C: Accessible StarRating on film detail and Library random pick', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/en/library/${ids[6]}`);

  // Accessible range-based StarRating set + persist + clear
  await page.getByRole('button', { name: 'Edit rating and notes', exact: true }).click();
  const slider = page.getByRole('slider', { name: 'Your rating', exact: true });
  await expect(slider).toBeVisible();
  await slider.fill('4');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('4 / 5', { exact: true })).toBeVisible();

  await page.reload();
  await expect(page.getByText('4 / 5', { exact: true })).toBeVisible();

  await page.getByRole('button', { name: 'Edit rating and notes', exact: true }).click();
  await page.getByRole('button', { name: 'Clear', exact: true }).click();
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Unrated', { exact: true })).toBeVisible();

  // Library random pick respects active unwatched filter (North & Clockwork -> 2 films)
  await page.goto('/en/library?filter=unwatched');
  await page.getByRole('button', { name: 'Pick a random film', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Watch this tonight?', exact: true });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText('Picked at random from 2 matching films', { exact: true })).toBeVisible();

  const heading = dialog.locator('h3');
  await expect(heading).toBeVisible();
  const firstTitle = (await heading.textContent())?.trim();
  expect(['North', 'Clockwork']).toContain(firstTitle);

  await dialog.getByRole('button', { name: 'Pick another', exact: true }).click();
  const expectedSecond = firstTitle === 'North' ? 'Clockwork' : 'North';
  await expect(heading).toHaveText(expectedSecond);

  await dialog.getByRole('link', { name: /Open film/ }).click();
  const expectedId = expectedSecond === 'North' ? ids[5] : ids[6];
  await expect(page).toHaveURL(new RegExp(`/en/library/${expectedId}$`));
});

test('Track D: Settings one-click Portable ZIP and Diary CSV exports + narrow Chinese layout', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));

  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/en/settings?section=backup');

  const section = page.locator('#data-export');
  await expect(section).toBeVisible();

  // 1. Portable snapshot ZIP download
  const zipPromise = page.waitForEvent('download');
  await section.getByRole('button', { name: 'Export portable snapshot (ZIP)', exact: true }).click();
  const zipDownload = await zipPromise;
  expect(zipDownload.suggestedFilename()).toMatch(/^5x49-portable-export-\d{8}\.zip$/);
  expect(await zipDownload.failure()).toBeNull();
  const zipPath = path.join(root, 'e2e-portable.zip');
  await zipDownload.saveAs(zipPath);
  const zipBytes = await readFile(zipPath);
  expect(zipBytes.subarray(0, 2).toString('ascii')).toBe('PK');
  await expect(section.getByRole('status')).toContainText('Portable snapshot download triggered.');

  // 2. Viewing diary CSV download
  const csvPromise = page.waitForEvent('download');
  await section.getByRole('button', { name: 'Export viewing diary (CSV)', exact: true }).click();
  const csvDownload = await csvPromise;
  expect(csvDownload.suggestedFilename()).toMatch(/^5x49-viewing-diary-\d{8}\.csv$/);
  expect(await csvDownload.failure()).toBeNull();
  const csvPath = path.join(root, 'e2e-diary.csv');
  await csvDownload.saveAs(csvPath);
  const csvRaw = await readFile(csvPath);
  expect(csvRaw[0]).toBe(0xef);
  expect(csvRaw[1]).toBe(0xbb);
  expect(csvRaw[2]).toBe(0xbf);
  const csvText = csvRaw.toString('utf8').slice(1);
  expect(csvText).toContain('Title,Year,WatchedDate,WatchedDatePrecision,Rating,FilmRating,Favorite,Rewatch,Review,TMDB_ID,IMDb_ID,Source');
  expect(csvText).toContain('Memory of Emerald');
  expect(csvText).toContain(',Yes,Second viewing');
  await expect(section.getByRole('status')).toContainText('Viewing diary CSV download triggered.');

  // 3. Narrow Chinese layout smoke across Diary and Settings Backup/Export
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/zh/diary');
  await expect(page.getByRole('button', { name: '记录观影', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  await page.goto('/zh/settings?section=backup');
  await expect(page.locator('#data-export').getByRole('button', { name: '导出观影日记 (CSV)', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});
