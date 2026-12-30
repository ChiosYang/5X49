import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import en from "../messages/en.json";
import zh from "../messages/zh.json";

const backend = process.env.E2E_BACKEND!;
const hall = "/diary?view=achievements";

async function control(request: APIRequestContext, action: string) {
  const result = await request.post(backend + "/__e2e/control", {
    headers: { "x-e2e-token": process.env.E2E_TOKEN! }, data: { action },
  });
  expect(result.ok()).toBeTruthy();
  return result.json();
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);
}

test.beforeEach(async ({ context }) => {
  await context.route("**/*", route => ["127.0.0.1", "localhost"].includes(new URL(route.request().url()).hostname)
    ? route.continue() : route.abort("blockedbyclient"));
});
test.afterEach(async ({ request }) => { await control(request, "achievement_cleanup"); });

for (const locale of ["zh", "en"] as const) {
  test(`achievement posters, viewing memories and a fifth director film in ${locale}`, async ({ page, request }) => {
    const copy = locale === "en" ? en : zh;
    const t = copy.Achievements;
    const route = "/" + locale + hall;
    const { ids } = await control(request, "achievement_fixture");
    await request.post(backend + "/profile/achievement-notifications/claim");
    await page.setViewportSize({ width: locale === "en" ? 390 : 1280, height: 920 });
    const issues: string[] = [];
    const reviews: string[] = [];
    const collections: string[] = [];
    page.on("pageerror", error => issues.push(error.message));
    page.on("request", req => {
      const { pathname } = new URL(req.url());
      if (pathname.startsWith("/achievements/") && !/^\/achievements\/A(0[1-9]|1[0-9]|20)\.webp$/.test(pathname)) {
        issues.push("Non-badge illustration used " + pathname);
      }
      if (/\/profile\/achievements\/[^/]+\/films$/.test(pathname)) collections.push(pathname);
      if (req.url().includes("historical-awards")) issues.push("Local notification cache requested over HTTP");
      if (/\/films\/[^/]+\/viewings$/.test(new URL(req.url()).pathname)) reviews.push(req.url());
    });
    await page.goto(route);
    const region = page.getByRole("region", { name: t.title });
    await expect(region.locator('button[id^="badge-"]')).toHaveCount(20);
    await expect(region.locator("#badge-A01")).toHaveAccessibleName(new RegExp(t.unlocked));
    await expect(region.locator("#badge-A03")).toHaveAccessibleName(new RegExp(t.locked));
    await expect(region.getByText(t.pins.A12.name)).toHaveCount(0);
    await expect(region.locator("img[src$='/A12.webp']")).toHaveCount(0);
    await expect.poll(() => region.locator("img[src^='/achievements/A']").evaluateAll(
      images => images.filter(img => (img as HTMLImageElement).naturalWidth > 0).length
    )).toBe(19);
    const featured = region.getByRole("group", { name: t.choose, exact: true });
    await expect(featured.getByRole("link")).toHaveCount(2);
    const nextFilm = featured.getByRole("link", { name: "Midnight" });
    await expect(nextFilm).toHaveAttribute("href", new RegExp("/library/" + ids[4] + "$"));
    const artwork = new URL(await nextFilm.locator("img").evaluate((img: HTMLImageElement) => img.src));
    expect(artwork.origin).toBe(new URL(page.url()).origin);
    expect(artwork.pathname).toMatch(/^\/api\/(artwork-cache|media)\//);
    await expect.poll(() => nextFilm.locator("img").evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
    expect(collections).toEqual(["/api/profile/achievements/A03/films"]);
    await fits(page);
    await page.screenshot({ path: `e2e-artifacts/achievements-gallery-${locale}.png`, fullPage: true, animations: "disabled" });
    await page.getByRole("button", { name: t.groups.directors, exact: true }).click();
    await expect(region.locator('button[id^="badge-"]')).toHaveCount(4);
    await region.locator("#badge-A03").focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/badge=A03/);
    await expect(region.locator("#badge-A03")).toHaveCount(0);
    await expect(region.getByRole("progressbar")).toHaveAttribute("value", "4");
    await expect(region.getByRole("heading", { name: t.pins.A03.name })).toBeVisible();
    const wall = region.getByRole("region", { name: t.watched });
    const first = wall.getByRole("button", { name: /Emerald/ });
    await expect(first.locator("img")).toBeVisible();
    await expect.poll(() => first.locator("img").evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
    await expect(wall.getByRole("button", { name: /Falls/ })).toBeVisible();
    await expect(page.locator("h1")).toHaveClass(/type-display-editorial/);
    const posterBox = await first.locator("img").boundingBox();
    expect(posterBox).not.toBeNull();
    if (locale === "zh") {
      expect(posterBox!.width).toBeGreaterThanOrEqual(96);
      expect(posterBox!.width).toBeLessThanOrEqual(160);
    } else {
      expect(posterBox!.width).toBeGreaterThanOrEqual(90);
      expect(posterBox!.width).toBeLessThanOrEqual(140);
    }
    await page.screenshot({ path: `e2e-artifacts/achievements-wall-${locale}.png`, fullPage: true, animations: "disabled" });
    await fits(page);
    expect(reviews).toHaveLength(0);
    await first.click();
    const dialog = page.getByRole("dialog", { name: t.recall });
    await expect(dialog.getByText("Memory of Emerald")).toBeVisible();
    const original = dialog.locator("img");
    await expect(original).toHaveAttribute("src", /\/api\/media\/_roots\/.*%20%230%20Emerald/);
    await expect(original).toHaveCSS("object-fit", "contain");
    await expect.poll(() => original.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(320);
    expect(reviews).toHaveLength(1);
    await dialog.getByRole("combobox").selectOption({ index: 0 });
    await expect(dialog.getByText("Second viewing")).toBeVisible();
    await page.screenshot({ path: `e2e-artifacts/achievements-memory-${locale}.png`, animations: "disabled" });
    await dialog.getByRole("button", { name: t.nextPoster }).click();
    await expect(dialog.getByText("Memory of Sand")).toBeVisible();
    await expect(original).toHaveAttribute("src", /\/api\/media\/_roots\/.*%20%231%20Sand/);
    await page.keyboard.press("Escape");
    await expect(first).toBeFocused();
    await page.goBack();
    await expect(region.locator("#badge-A03")).toBeFocused();
    await expect(region.locator('button[id^="badge-"]')).toHaveCount(4);
    await region.locator("#badge-A03").click();
    await wall.getByRole("button", { name: new RegExp(t.choose) }).click();
    await region.getByRole("link", { name: /Midnight/ }).click();
    await expect(page).toHaveURL(new RegExp("/library/" + ids[4]));
    await page.getByRole("button", { name: copy.FilmDetail.markWatched, exact: true }).click();
    await page.getByRole("link", { name: new RegExp(t.pins.A03.name) }).click();
    await expect(wall.getByRole("button", { name: /Midnight/ })).toBeVisible();
    await expect(wall.getByRole("button", { name: /Midnight/ })).toHaveAccessibleName(new RegExp(t.trigger));
    await expect(wall.getByText(t.trigger, { exact: true })).toHaveCount(1);
    await region.getByRole("button", { name: t.wear }).click();
    await expect(page.getByRole("link", { name: t.pins.A03.name, exact: true })).toBeVisible();
    await region.getByRole("button", { name: t.replay }).click();
    await expect(page.getByRole("dialog", { name: t.replay })).toBeVisible();
    await page.screenshot({ path: `e2e-artifacts/achievements-replay-${locale}.png`, animations: "disabled" });
    await page.keyboard.press("Escape");
    await page.reload();
    await expect(region.getByRole("button", { name: t.remove })).toBeVisible();
    await expect(page.locator("aside[role=status]")).toHaveCount(0);
    await fits(page);
    await region.getByRole("button", { name: t.remove }).click();
    await expect(region.getByRole("button", { name: t.wear })).toBeVisible();
    expect(issues).toEqual([]);
  });
}

test("the featured film still opens when its thumbnail and original poster both fail", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.route("**/api/artwork-cache/**", route => route.fulfill({ status: 404 }));
  await page.route("**/api/media/**", route => route.fulfill({ status: 404 }));
  await page.goto("/en" + hall);
  const shelf = page.getByRole("group", { name: en.Achievements.choose, exact: true });
  const film = shelf.getByRole("link", { name: "Midnight" });
  await expect(film.getByText("1994")).toBeVisible();
  await expect(film.locator("img")).toHaveCount(0);
  await film.click();
  await expect(page).toHaveURL(new RegExp("/library/" + ids[4]));
});

test("a completed gallery opens its own viewing records and falls back to type when a film has no art", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  for (const i of [4, 5, 6]) {
    const result = await request.post(backend + "/films/" + ids[i] + "/viewings", {
      data: { watched_at: `2026-0${i + 3}-01`, notes: "Gallery memory " + i, idempotency_key: "achievement-gallery-" + i },
    });
    expect(result.ok()).toBeTruthy();
  }
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.setViewportSize({ width: 320, height: 900 });
  await page.goto("/en" + hall);
  const shelf = page.getByRole("group", { name: en.Achievements.watched, exact: true });
  await expect(shelf.getByRole("button")).toHaveCount(3);
  await fits(page);
  const poster = shelf.getByRole("button", { name: /Midnight/ });
  await poster.click();
  const memory = page.getByRole("dialog", { name: en.Achievements.recall });
  await expect(memory.getByText("Gallery memory 4")).toBeVisible();
  await expect(memory.locator("img")).toHaveAttribute("src", /\/api\/media\/_roots\/.*%20%234%20Midnight/);
  await page.screenshot({ path: "e2e-artifacts/achievements-gallery-memory.png", animations: "disabled" });
  await page.keyboard.press("Escape");
  await expect(poster).toBeFocused();
  const missing = shelf.getByRole("button", { name: /Falls/ });
  await expect(missing.locator("img")).toHaveCount(0);
  await expect(missing.getByText("1992")).toBeVisible();
  await missing.click();
  await expect(memory.getByText("Memory of Falls")).toBeVisible();
  await expect(memory.locator("img")).toHaveCount(0);
});

test("atlas, manual local director, notifications and hidden pin across sizes", async ({ page, request }) => {
  await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/en" + hall);
  const region = page.getByRole("region", { name: en.Achievements.title });
  await region.getByRole("button", { name: "Pin atlas" }).click();
  for (const width of [320, 390, 768, 1280]) {
    await page.setViewportSize({ width, height: 850 });
    await expect(region.locator("#badge-A04")).toBeVisible();
    await fits(page);
    await page.screenshot({ path: `e2e-artifacts/achievements-atlas-${width}.png`, fullPage: true, animations: "disabled" });
  }
  await region.locator("#badge-A04").click();
  await region.getByRole("button", { name: "Enlarge pin" }).click();
  await expect(page.getByRole("dialog", { name: "Dream Architect" })).toBeVisible();
  await page.keyboard.press("Escape");
  await region.getByRole("button", { name: "View achievement" }).click();
  await region.getByRole("button", { name: "Select local director" }).click();
  const picker = page.getByRole("dialog", { name: "Select local director" });
  await picker.getByRole("button", { name: /Local Artist/ }).click();
  await picker.getByRole("button", { name: "Confirm link" }).click();
  await expect(region.getByText("Local director · Local Artist")).toBeVisible();
  await region.getByRole("button", { name: "Pin atlas" }).click();
  await region.getByRole("button", { name: "Notifications", exact: true }).click();
  await expect(region.getByRole("button", { name: "Notifications", exact: true })).toHaveAttribute("aria-pressed", "false");
  await region.getByRole("button", { name: "Gallery" }).click();
  await region.locator("#badge-A12").click();
  await region.getByRole("button", { name: "Reveal hint" }).click();
  await expect(region.getByText(en.Achievements.secretHint)).toBeVisible();
  await expect(region.getByRole("link", { name: "Emerald" })).toBeVisible();
  await expect(region.getByText(en.Achievements.pins.A12.name)).toHaveCount(0);
});

test("unlock from a fifth diary entry and inspect the correct occasion", async ({ page, request }) => {
  const { film_id: filmId } = await control(request, "viewing_review_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.goto(`/en/diary?film=${filmId}`);
  await page.getByRole("button", { name: en.Diary.watchToday, exact: true }).click();
  await page.getByRole("link", { name: /Groundhog Day/ }).click();
  const region = page.getByRole("region", { name: en.Achievements.title });
  await expect(region.getByText("Watched 5 times")).toBeVisible();
  await region.getByRole("button", { name: /Synthetic Rewatch/ }).click();
  const list = page.getByRole("combobox", { name: en.Achievements.occasion });
  await expect(list.locator("option")).toHaveCount(5);
  await expect(list.locator("option", { hasText: en.Achievements.trigger })).toHaveCount(1);
});

test("removing and re-adding the fifth film pauses and restores the title without a second celebration", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  const url = backend + "/films/" + ids[4] + "/viewings";
  const add = async (key: string) => {
    const response = await request.post(url, { data: { watched_at: "2026-07-02", idempotency_key: key } });
    expect(response.ok()).toBeTruthy();
    return response.json();
  };
  const fifth = await add("achievement-fifth-first");
  const claim = backend + "/profile/achievement-notifications/claim";
  expect((await (await request.post(claim)).json()).unlocked).toContain("A03");
  await page.goto("/en" + hall + "&badge=A03");
  await page.getByRole("button", { name: en.Achievements.wear }).click();
  const title = page.getByRole("link", { name: en.Achievements.pins.A03.name, exact: true });
  const wall = page.getByRole("region", { name: en.Achievements.watched });
  await expect(title).toBeVisible();
  await expect(wall.getByText(en.Achievements.trigger, { exact: true })).toHaveCount(1);
  const deleted = await request.delete(backend + "/viewings/" + fifth.id, { params: { revision: fifth.revision } });
  expect(deleted.ok()).toBeTruthy();
  await expect(page.getByRole("progressbar")).toHaveAttribute("value", "4");
  await expect(title).toHaveCount(0);
  await expect(wall.getByRole("button", { name: /Midnight/ })).toHaveCount(0);
  await add("achievement-fifth-again");
  await expect(title).toBeVisible();
  await expect(wall.getByRole("button", { name: /Midnight/ })).toBeVisible();
  await expect(wall.getByText(en.Achievements.trigger, { exact: true })).toHaveCount(0);
  expect(await (await request.post(claim)).json()).toEqual({ history: [], unlocked: [] });
  await expect(page.locator("aside[role=status]")).toHaveCount(0);
});

test("historical credit waits for the gallery and appears once without a live toast", async ({ page, request }) => {
  await control(request, "achievement_history");
  const claim = await request.post(backend + "/profile/achievement-notifications/claim?include_history=false");
  expect(await claim.json()).toEqual({ history: [], unlocked: [] });
  const requests: string[] = [];
  page.on("request", req => {
    if (req.url().includes("claim?include_history=true")) requests.push(req.url());
  });
  await page.goto("/en" + hall + "&badge=A03");
  await expect(page.getByRole("button", { name: /Emerald/ })).toBeVisible();
  expect(requests).toHaveLength(0);
  await page.getByRole("button", { name: en.Achievements.hall, exact: true }).click();
  const message = page.getByRole("button", { name: /2 pins from past records/ });
  await expect(message).toBeVisible();
  await expect(page.locator("aside[role=status]")).toHaveCount(0);
  await message.click();
  await expect(page).toHaveURL(/shelf=memories/);
  await expect(page.locator("#badge-A01")).toBeVisible();
  const retry = page.waitForResponse(response => response.url().includes("claim?include_history=true"));
  await page.reload();
  expect(await (await retry).json()).toEqual({ history: [], unlocked: [] });
  await expect(page.locator("#badge-A01")).toBeVisible();
  await expect(message).toHaveCount(0);
});

test("empty gallery directs a new profile to the library", async ({ page, request }) => {
  await control(request, "achievement_cleanup");
  await page.setViewportSize({ width: 320, height: 720 });
  await page.goto("/en" + hall);
  await expect(page.getByRole("heading", { name: en.Achievements.noFilms })).toBeVisible();
  await expect(page.getByRole("link", { name: en.Achievements.library })).toHaveAttribute("href", "/en/library");
  await fits(page);
});

test("a missing thumbnail uses the original local poster, preserving Unicode, spaces and #", async ({ page, request }) => {
  await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.route("**/api/artwork-cache/**", route => route.fulfill({ status: 404 }));
  await page.goto("/en" + hall + "&badge=A03");
  const img = page.getByRole("button", { name: /Emerald/ }).locator("img");
  await expect(img).toHaveAttribute("src", /\/api\/media\/_roots\/.*%20%230%20Emerald/);
  await expect.poll(() => img.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBe(320);
});

test("open memories stay on their original film and deleted entries are never silently substituted", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  await page.goto("/en" + hall + "&badge=A03");
  await page.getByRole("button", { name: /Emerald/ }).click();
  const dialog = page.getByRole("dialog", { name: en.Achievements.recall });
  await expect(dialog.getByText("Memory of Emerald")).toBeVisible();
  const url = (i: number) => backend + "/films/" + ids[i] + "/viewings";
  const earlier = await request.post(url(1), { data: { watched_at: "2020", idempotency_key: "achievements-earlier-date" } });
  expect(earlier.ok()).toBeTruthy();
  await expect(page.locator('#achievement-hall button[id^="film-link-"]').first()).toHaveAttribute("id", "film-link-" + ids[1]);
  await expect(dialog.getByText("Memory of Emerald")).toBeVisible();
  const records: { notes: string; id: string; revision: string }[] = await (await request.get(url(0))).json();
  const removed = records.find(v => v.notes === "Memory of Emerald")!;
  const deletion = await request.delete(backend + "/viewings/" + removed.id, { params: { revision: removed.revision } });
  expect(deletion.ok()).toBeTruthy();
  await expect(dialog.getByText(en.Achievements.recordGone)).toBeVisible();
  await expect(dialog.getByText("Second viewing")).toHaveCount(0);
});

test("a failed graph lookup earns nothing and a successful explicit retry can earn the pin", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  let offline = true;
  await page.route("**/api/graph/path?*", route => offline ? route.fulfill({ status: 503 }) : route.continue());
  await page.goto(`/en/explore/graph?a=${ids[0]}&b=${ids[1]}`);
  const find = page.getByRole("button", { name: en.GlobalGraph.find });
  await find.click();
  await expect(page.getByText(en.GlobalGraph.error)).toBeVisible();
  expect((await (await request.get(backend + "/profile/achievements/A11")).json()).unlocked).toBeFalsy();
  offline = false;
  await find.click();
  await expect(page.getByRole("link", { name: /Everything Connects/ })).toBeVisible();
});

test("an explicit successful path earns a private memory, opening a URL cannot", async ({ page, request }) => {
  const { ids } = await control(request, "achievement_fixture");
  await request.post(backend + "/profile/achievement-notifications/claim");
  const check = async () => (await (await request.get(backend + "/profile/achievements/A11")).json()).unlocked;
  await page.goto(`/en/explore/graph?a=${ids[0]}&b=${ids[1]}&find=1`);
  await expect(page.getByRole("region", { name: en.GlobalGraph.paths }).getByRole("heading", { level: 3 }).first()).toBeVisible();
  expect(await check()).toBeFalsy();
  await page.getByRole("button", { name: en.GlobalGraph.find }).click();
  await expect.poll(check).toBe(true);
  await page.getByRole("link", { name: /Everything Connects/ }).click();
  await expect(page.getByText(/Wong Kar-wai/).first()).toBeVisible();
  await fits(page);
});

test("automatic personal hall selects one film for two pins and preserves their real memories", async ({ page, request }) => {
  const { ids } = await control(request, "library_achievement_fixture");
  const api = backend + "/profile/v2/achievements";
  await expect.poll(async () => {
    const result = await request.get(api);
    return result.ok() && !(await result.json()).syncing;
  }).toBe(true);
  const catalog = await (await request.get(api)).json();
  const pins = catalog.items.filter((b: { kind?: string }) => b.kind);
  expect(pins).toHaveLength(2);
  const key = pins.find((b: { kind: string }) => b.kind === "genre").id;
  expect(catalog.recommended).toBe(key);
  await request.post(api + "/notifications/claim");
  const issues: string[] = [];
  page.on("pageerror", err => issues.push(err.message));
  page.on("request", r => { if (r.url().includes("/achievements/lib_") && r.url().endsWith(".webp")) issues.push(r.url()); });
  await page.goto("/zh" + hall);
  const region = page.locator("#achievement-hall");
  await expect(region.getByRole("heading", { name: "最后一枚线索" })).toBeVisible();
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(2);
  await expect(region.locator('button[id^="badge-A"]')).toHaveCount(20);
  await expect(region.locator('a[id^="film-link-"]').first()).toHaveAttribute("href", "/library/" + ids[5]);
  await expect(region.locator("#film-link-" + ids[5] + " img")).toBeVisible();
  await fits(page);
  await page.screenshot({ path: "e2e-artifacts/library-hall-mobile.png", fullPage: true, animations: "disabled" });
  await region.locator("#badge-" + key).click();
  await region.getByText("为什么有这枚徽章").click();
  await expect(region.getByText(/收录时.*8/)).toBeVisible();
  await region.getByRole("button", { name: "追踪专题" }).click();
  await expect(region.getByRole("button", { name: "取消追踪" })).toBeVisible();
  await page.reload();
  await expect(region.getByRole("heading", { name: "最后一枚线索" })).toBeVisible();
  await region.getByRole("button", { name: new RegExp(zh.Achievements.choose) }).click();
  await region.locator("#film-link-" + ids[5]).click();
  await page.getByRole("button", { name: zh.FilmDetail.markWatched, exact: true }).click();
  const notice = page.locator("aside[role=status]");
  await expect(notice).toContainText("2");
  await notice.getByRole("link").click();
  await region.locator("#badge-" + key).click();
  await expect(region.getByRole("button", { name: /Night Train/ })).toHaveAccessibleName(new RegExp(zh.Achievements.trigger));
  await region.getByRole("button", { name: zh.Achievements.wear }).click();
  await expect(page.getByRole("link", { name: "银幕侦探", exact: true })).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 940 });
  await page.goto("/en" + hall + "&shelf=atlas&scope=personal&pick=" + key);
  await expect(region.getByRole("heading", { name: "The Last Clue" })).toBeVisible();
  await fits(page);
  await page.screenshot({ path: "e2e-artifacts/library-atlas-desktop.png", fullPage: true, animations: "disabled" });
  expect(issues).toEqual([]);
});

test("personal controls confirm local identities, shelve and restore, opt out and recover", async ({ page, request }) => {
  await control(request, "library_achievement_fixture");
  await request.post(backend + "/profile/v2/achievements/notifications/claim");
  const t = en.Achievements;
  const labels = t.libraryPins;
  await page.setViewportSize({ width: 360, height: 790 });
  await page.goto("/en" + hall);
  const region = page.locator("#achievement-hall");
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(2);
  const manage = region.getByRole("button", { name: labels.more });
  await manage.click();
  const dialog = page.getByRole("dialog", { name: labels.manage });
  await dialog.getByRole("button", { name: labels.directors }).click();
  const confirm = dialog.getByRole("button", { name: /Confirm identity.*Local Filmmaker/ });
  await expect(confirm).toBeVisible();
  await fits(page);
  await page.screenshot({ path: "e2e-artifacts/library-local-directors.png", animations: "disabled" });
  await confirm.click();
  await expect(dialog.getByRole("button", { name: /Withdraw confirmation/ })).toBeVisible();
  await page.keyboard.press("Escape");
  const director = region.locator('button[id^="badge-lib_"]').filter({ hasText: "Local Filmmaker" });
  await expect(director).toBeVisible();
  await director.click();
  await region.getByRole("button", { name: labels.shelve, exact: true }).click();
  await expect(region.getByRole("button", { name: labels.restore, exact: true })).toBeVisible();
  await region.getByRole("button", { name: t.hall, exact: true }).click();
  await expect(director).toHaveCount(0);
  await region.getByRole("button", { name: labels.browse }).click();
  await region.getByRole("combobox", { name: t.status }).selectOption("shelved");
  await director.click();
  await region.getByRole("button", { name: labels.restore, exact: true }).click();
  await expect(region.getByRole("button", { name: labels.shelve, exact: true })).toBeVisible();
  await page.goto("/en" + hall);
  await manage.click();
  await dialog.getByLabel(labels.enabled).uncheck();
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(0);
  await expect(region.locator('button[id^="badge-A"]')).toHaveCount(20);
  await region.getByRole("button", { name: labels.enable }).click();
  await expect(director).toBeVisible();
  await fits(page);
});

test("personal suggestions swap a full shelf and cover all five badge designs", async ({ page, request }) => {
  await control(request, "library_display_fixture");
  await request.post(backend + "/profile/v2/achievements/notifications/claim");
  await page.setViewportSize({ width: 1360, height: 960 });
  const t = zh.Achievements.libraryPins;
  const region = page.locator("#achievement-hall");
  await page.goto("/zh" + hall);
  const pins = region.locator('button[id^="badge-lib_"]');
  await expect(pins).toHaveCount(6);
  for (const kind of ["director", "decade", "eras", "genre", "country"]) {
    await expect(pins.locator(`svg[data-pin="${kind}"]`).first()).toBeVisible();
  }
  await page.screenshot({ path: "e2e-artifacts/library-hall-desktop.png", fullPage: true, animations: "disabled" });
  await region.getByRole("button", { name: t.more }).click();
  const dialog = page.getByRole("dialog", { name: t.manage });
  const adopt = dialog.getByRole("button", { name: new RegExp(t.adopt) });
  await expect(adopt).toBeDisabled();
  await dialog.getByRole("combobox", { name: t.replace }).selectOption({ index: 1 });
  await expect(adopt).toBeEnabled();
  await page.screenshot({ path: "e2e-artifacts/library-suggestions.png", animations: "disabled" });
  await adopt.click();
  await expect(dialog).not.toBeVisible();
  await expect(region.getByRole("heading", { name: /罗马午后场/ })).toBeVisible();
  await expect(page).toHaveURL(/badge=lib_[a-f0-9]{32}/);
  await page.setViewportSize({ width: 320, height: 760 });
  await fits(page);
  await page.goBack();
  await expect(pins).toHaveCount(6);
});

test("publication refreshes the catalog without refetching an unchanged classic poster shelf", async ({ page, request }) => {
  await control(request, "achievement_fixture");
  const api = "/api/profile/v2/achievements";
  await request.post(backend + "/profile/v2/achievements/notifications/claim");
  let publish!: () => void;
  const signal = new Promise<void>(resolve => { publish = resolve; });
  await page.route("**/api/library/events", async route => {
    await signal;
    await route.fulfill({ contentType: "text/event-stream",
      body: "retry: 60000\nevent: library_achievements_changed\ndata: {}\n\n" });
  });
  const requests: string[] = [];
  page.on("request", req => {
    const path = new URL(req.url()).pathname;
    if (/\/profile\/achievements\/[^/]+\/films$/.test(path)) requests.push(path);
  });
  await page.goto("/zh" + hall, { waitUntil: "domcontentloaded" });
  const film = page.getByRole("link", { name: "Midnight" });
  await expect(film).toBeVisible();
  const updated = page.waitForResponse(r => new URL(r.url()).pathname === api && r.ok());
  publish();
  await updated;
  await expect(film).toBeVisible();
  expect(requests).toEqual(["/api/profile/achievements/A03/films"]);
});

test("pending catalog recovers when publication precedes the event subscription", async ({ page, request }) => {
  await control(request, "library_achievement_fixture");
  const endpoint = backend + "/profile/v2/achievements";
  await expect.poll(async () => (await (await request.get(endpoint)).json()).syncing).toBe(false);
  await request.post(endpoint + "/notifications/claim");
  // Replay only the first pre-publication response, with no SSE delivery.
  // Subsequent reads and every poster request go to the live, completed backend.
  await page.route("**/api/library/events", route => route.fulfill({ status: 204 }));
  await page.route("**/api/profile/v2/achievements", async route => {
    const before = await (await request.get(endpoint + "?scope=classic")).json();
    await route.fulfill({ json: { ...before, recommended: null, syncing: true } });
  }, { times: 1 });
  await page.goto("/en" + hall);
  const region = page.locator("#achievement-hall");
  await expect(region.getByText(en.Achievements.libraryPins.syncing)).toBeVisible();
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(2);
  await expect(region.getByRole("heading", { name: "The Last Clue" })).toBeVisible();
  await expect(region.getByText(en.Achievements.libraryPins.syncing)).toHaveCount(0);
});

test("curated programmes show real posters, missing works and an automatic first attainment", async ({ page, request }) => {
  const { ids } = await control(request, "curated_screenings");
  const t = zh.Achievements;
  const region = page.locator("#achievement-hall");
  const issues: string[] = [];
  page.on("pageerror", err => issues.push(err.message));
  await page.setViewportSize({ width: 1360, height: 980 });
  await page.goto("/zh" + hall);
  const badges = region.locator('button[id^="badge-lib_"]');
  for (const kind of ["series", "showcase", "combo"]) await expect(badges.locator(`svg[data-pin="${kind}"]`)).toBeVisible();
  await expect(region.getByRole("heading", { name: "教父三部曲" })).toBeVisible();
  await fits(page);
  await expect.poll(() => region.locator("#film-link-" + ids[2] + " img").evaluateAll(
    images => images.some(img => (img as HTMLImageElement).naturalWidth > 0))).toBe(true);
  await page.screenshot({ path: "e2e-artifacts/v21-hall.png", fullPage: true, animations: "disabled" });
  await badges.filter({ hasText: "香港犯罪片" }).click();
  await expect(region.getByText(/看过 5 部制作地区.*犯罪/)).toBeVisible();
  await region.getByRole("button", { name: t.hall, exact: true }).click();
  await badges.filter({ hasText: "教父三部曲" }).click();
  const lineup = region.getByRole("list", { name: t.curated.lineup });
  await expect(lineup.locator("img")).toHaveCount(3);
  await expect(region.getByRole("link", { name: /Paramount/ })).toHaveAttribute("rel", /noreferrer/);
  await expect(lineup.getByText("已看过")).toHaveCount(2);
  await expect(lineup.getByText("可以观看")).toHaveCount(1);
  await page.screenshot({ path: "e2e-artifacts/v21-trilogy.png", fullPage: true, animations: "disabled" });
  await lineup.locator("#film-link-" + ids[0]).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await lineup.locator("#film-link-" + ids[2]).click();
  await page.getByRole("button", { name: zh.FilmDetail.markWatched, exact: true }).click();
  await expect(page.locator("aside[role=status]")).toContainText("教父三部曲");
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/zh" + hall);
  await expect(region.getByRole("button", { name: "1 份片单待补齐" })).toBeVisible();
  await badges.filter({ hasText: "教父三部曲" }).click();
  await expect(lineup.getByText(t.trigger)).toBeVisible();
  await region.getByRole("button", { name: t.hall, exact: true }).click();
  await region.getByRole("button", { name: "1 份片单待补齐" }).click();
  const dialog = page.getByRole("dialog", { name: t.libraryPins.manage });
  await expect(dialog.getByRole("button", { name: t.curated.series })).toHaveAttribute("aria-pressed", "true");
  const partial = dialog.getByRole("region", { name: "爱在三部曲" });
  await expect(partial.getByText("爱在午夜降临前")).toBeVisible();
  await expect(partial.getByText(t.curated.missing)).toBeVisible();
  await expect(partial.getByRole("button", { name: t.curated.open })).toHaveCount(0);
  await partial.scrollIntoViewIfNeeded();
  await fits(page);
  await page.screenshot({ path: "e2e-artifacts/v21-missing.png", animations: "disabled" });
  expect(issues).toEqual([]);
});

test("curated personal triple bill validates picks and survives refresh in English", async ({ page, request }) => {
  await control(request, "curated_screenings");
  const t = en.Achievements;
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/en" + hall);
  const region = page.locator("#achievement-hall");
  await region.getByRole("button", { name: t.libraryPins.more }).click();
  const dialog = page.getByRole("dialog", { name: t.libraryPins.manage });
  await dialog.getByRole("button", { name: t.curated.personal }).click();
  await dialog.getByRole("searchbox").fill("Nocturne");
  const submit = dialog.getByRole("button", { name: /Save triple bill/ });
  await dialog.getByRole("button", { name: "Select Nocturne A" }).click();
  await dialog.getByRole("button", { name: "Select Nocturne B" }).click();
  await expect(submit).toBeDisabled();
  await dialog.getByRole("button", { name: "Remove Nocturne B" }).click();
  await dialog.getByRole("button", { name: "Select Nocturne C" }).click();
  await dialog.getByRole("button", { name: "Select Nocturne D" }).click();
  await expect(submit).toBeEnabled();
  await fits(page);
  await expect(submit).toBeInViewport();
  await page.screenshot({ path: "e2e-artifacts/v21-picker.png", animations: "disabled" });
  await submit.click();
  const name = region.getByRole("heading", { name: "My triple bill · Nocturne A" });
  await expect(name).toBeVisible();
  await page.reload();
  await expect(name).toBeVisible();
  const list = region.getByRole("list", { name: t.curated.lineup });
  await expect(list.getByText("Nocturne A")).toBeVisible();
  await expect(list.getByText("Nocturne B")).toHaveCount(0);
  await expect(list.locator("img")).toHaveCount(3);
  await expect(region.getByText(/Your selection/)).toBeVisible();
  await fits(page);
});

test("curated Cinema DNA explains preferences and switches recommendations without changing tracking", async ({ page, request }) => {
  await control(request, "curated_dna");
  const t = zh.Achievements;
  const region = page.locator("#achievement-hall");
  await page.goto("/zh" + hall);
  await expect(region.getByText(t.curated.preference)).toBeVisible();
  await expect(region.getByRole("heading", { name: /录像带之夜/ })).toBeVisible();
  await region.getByText(/你评过 3 部，平均 4.7 星/).click();
  await expect(region.getByText(/依据 Cinema DNA/)).toBeVisible();
  await fits(page);
  await page.screenshot({ path: "e2e-artifacts/v21-dna.png", fullPage: true, animations: "disabled" });
  await region.getByRole("button", { name: t.curated.alternative }).click();
  await expect(region.getByText("片库有 8 部，你看过其中 0 部。")).toBeVisible();
  await expect(region.getByRole("heading", { name: /北境银幕/ })).toBeVisible();
  await region.getByRole("button", { name: t.curated.back }).click();
  await expect(region.getByRole("heading", { name: /录像带之夜/ })).toBeVisible();
  expect((await (await request.get(backend + "/profile/v2/achievements")).json()).tracked).toBeNull();
});

test("curated 5X49 keeps two progress bars and recommends only an uncovered decade", async ({ page, request }) => {
  const { ids } = await control(request, "curated_signature");
  const t = en.Achievements;
  const region = page.locator("#achievement-hall");
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/en" + hall);
  await region.locator('button[id^="badge-lib_"]').filter({ hasText: "5X49" }).click();
  await expect(region.getByRole("progressbar", { name: t.curated.filmTotal })).toHaveAttribute("value", "49");
  await expect(region.getByRole("progressbar", { name: t.curated.eraTotal })).toHaveAttribute("value", "4");
  await expect(region.getByText("One more decade to go")).toBeVisible();
  await fits(page);
  await expect.poll(() => region.locator("button[id^='film-link-'] img").evaluateAll(
    images => images.filter(img => (img as HTMLImageElement).naturalWidth > 0).length)).toBe(4);
  await page.screenshot({ path: "e2e-artifacts/v21-signature.png", fullPage: true, animations: "disabled" });
  await region.getByRole("button", { name: new RegExp(t.choose) }).click();
  await expect(region.locator('a[id^="film-link-"]')).toHaveCount(1);
  await expect(region.locator("#film-link-" + ids[50])).toBeVisible();
  await fits(page);
});

test("curated series completed on a full shelf waits for explicit replacement", async ({ page, request }) => {
  await control(request, "curated_full");
  const t = zh.Achievements;
  const region = page.locator("#achievement-hall");
  await page.setViewportSize({ width: 1280, height: 940 });
  await page.goto("/zh" + hall);
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(6);
  await region.getByRole("button", { name: t.libraryPins.more }).click();
  const dialog = page.getByRole("dialog", { name: t.libraryPins.manage });
  await dialog.getByRole("button", { name: t.curated.series }).click();
  const completed = dialog.getByRole("region", { name: "爱在三部曲" });
  await expect(completed.getByText("爱在午夜降临前")).toBeVisible();
  const adopt = completed.getByRole("button", { name: t.libraryPins.adopt });
  await expect(adopt).toBeDisabled();
  await dialog.getByRole("combobox", { name: t.libraryPins.replace }).selectOption({ index: 1 });
  await adopt.click();
  await expect(region.getByRole("heading", { name: "爱在三部曲" })).toBeVisible();
  await expect(region.getByRole("list", { name: t.curated.lineup }).getByRole("link")).toHaveCount(3);
  const catalog = await (await request.get(backend + "/profile/v2/achievements?scope=personal")).json();
  expect(catalog.items.filter((b: { shelved: boolean }) => b.shelved)).toHaveLength(1);
  await fits(page);
});

test("curated film preferences also rank classic candidates before any personal pin is available", async ({ page, request }) => {
  const { ids } = await control(request, "curated_classic");
  const region = page.locator("#achievement-hall");
  await page.goto("/zh" + hall);
  await expect(region.getByRole("heading", { name: zh.Achievements.pins.A10.name })).toBeVisible();
  await expect(region.locator('button[id^="badge-lib_"]')).toHaveCount(0);
  await expect(region.locator('a[id^="film-link-"]').first()).toHaveAttribute("href", "/library/" + ids[1]);
  await region.locator("#featured-badge").click();
  await expect(region.getByText("悬疑 · 你评过 3 部，平均 5.0 星")).toBeVisible();
  await fits(page);
});

test("unlocked personal badge supports opt-in milestone advancement and coverage diagnostics", async ({ page, request }) => {
  const { ids } = await control(request, "library_achievement_fixture");
  const api = backend + "/profile/v2/achievements";
  await expect.poll(async () => {
    const result = await request.get(api);
    return result.ok() && !(await result.json()).syncing;
  }).toBe(true);
  await request.post(api + "/notifications/claim");
  const t = zh.Achievements;
  await page.setViewportSize({ width: 1280, height: 940 });
  await page.goto("/zh" + hall);
  const region = page.locator("#achievement-hall");

  // Open More themes, verify library coverage banner, and navigate to local directors via banner CTA.
  await region.getByRole("button", { name: t.libraryPins.more }).click();
  const dialog = page.getByRole("dialog", { name: t.libraryPins.manage });
  const coverage = dialog.getByRole("complementary", { name: t.libraryPins.coverageTitle });
  await expect(coverage).toBeVisible();
  await coverage.getByRole("button", { name: t.libraryPins.coverageConfirmDirectors }).click();
  await expect(dialog.getByText("Local Filmmaker")).toBeVisible();
  await page.keyboard.press("Escape");

  // Unlock the 5-film Mystery badge via its 5th film, equip title, then test advance -> cancel -> re-advance.
  await request.put(backend + "/films/" + ids[5] + "/profile-state", { data: { watched: true } });
  await request.post(api + "/notifications/claim");
  const catalog = await (await request.get(api + "?scope=personal")).json();
  const mystery = catalog.items.find((b: { kind: string }) => b.kind === "genre");
  expect(mystery).toBeTruthy();
  await page.goto("/zh" + hall + "&badge=" + mystery.id);
  await region.getByRole("button", { name: t.wear }).click();
  await expect(page.getByRole("link", { name: "银幕侦探", exact: true })).toBeVisible();

  const advance = region.getByRole("button", { name: /开启 8 部进阶/ });
  await expect(advance).toBeVisible();
  await advance.click();
  await expect(region.getByText(/进阶进行中 · 当前 5 \/ 8 部/)).toBeVisible();
  await expect(page.getByRole("link", { name: "银幕侦探", exact: true })).toBeVisible();

  // Check narrow-screen milestone layout fits without horizontal overflow.
  await page.setViewportSize({ width: 320, height: 800 });
  await fits(page);

  // Cancel milestone and confirm offer returns cleanly, then re-advance.
  await region.getByRole("button", { name: t.libraryPins.milestoneCancel }).click();
  await expect(advance).toBeVisible();
  await advance.click();
  await expect(region.getByText(/进阶进行中 · 当前 5 \/ 8 部/)).toBeVisible();

  // Watch remaining 3 Mystery films to complete Tier II.
  for (const fid of [ids[4], ids[6], ids[7]]) {
    await request.put(backend + "/films/" + fid + "/profile-state", { data: { watched: true } });
  }
  await page.setViewportSize({ width: 1280, height: 940 });
  await page.reload();
  await expect(region.getByText("II 阶").first()).toBeVisible();
  await expect(region.locator('svg[data-pin="genre"][data-tier="2"]')).toBeVisible();
  await fits(page);
});
