import { expect, test, type APIRequestContext } from "@playwright/test";
import en from "../messages/en.json";
import zh from "../messages/zh.json";

async function expectFactualGraph(request: APIRequestContext, filmId: string) {
  const response = await request.get(`${process.env.E2E_BACKEND}/films/${filmId}/graph`);
  expect(response.ok()).toBeTruthy();
  const { edges } = await response.json() as { edges: { relation: string }[] };
  expect(edges.length).toBeGreaterThan(0);
  expect(edges.every(edge => edge.relation === "HAS_GENRE")).toBeTruthy();
}

for (const locale of ["zh", "en"] as const) {
  for (const width of [390, 1280]) {
    test(`genealogy details in ${locale} at ${width}px`, async ({ page, request }) => {
      const copy = (locale === "zh" ? zh : en).AnalysisReview;
      const graphCopy = (locale === "zh" ? zh : en).FilmGraph;
      const control = (action: string) => request.post(`${process.env.E2E_BACKEND}/__e2e/control`, {
        headers: { "x-e2e-token": process.env.E2E_TOKEN! }, data: { action },
      });
      await page.setViewportSize({ width, height: 844 });
      try {
        const seeded = await control("genealogy_detail_fixture");
        expect(seeded.ok()).toBeTruthy();
        const films = await seeded.json();
        const detail = page.locator("#film-analysis");
        const graph = page.locator('section[aria-labelledby="film-graph-title"]');
        const preview = page.getByRole("checkbox", { name: graphCopy.previewGenealogy });
        const visit = async (filmId: string) => {
          await page.goto(`/${locale}/library/${filmId}`);
          await detail.scrollIntoViewIfNeeded();
          await expect(preview).not.toBeChecked();
          await preview.check();
        };
        const checkWidth = async () => {
          expect(await detail.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
          expect(await graph.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
        };

        const libraryPath = locale === "zh" ? "/library" : "/en/library";
        const originalTitle = locale === "zh" ? "英雄本色（1986）" : "英雄本色 (1986)";
        const laterTitle = locale === "zh" ? "A Better Tomorrow（2010）" : "A Better Tomorrow (2010)";
        await visit(films.remake_2010);
        const originalLink = detail.getByRole("heading").getByRole("link", { name: originalTitle, exact: true });
        await expect(detail.getByText(copy.fromFilm.replace("{film}", originalTitle), { exact: true })).toBeVisible();
        await expect(detail.getByText("Fixture analysis for the film detail page.", { exact: true })).toBeVisible();
        await expect(detail.getByText("Catalog note for this relationship.", { exact: true })).toBeVisible();
        expect(await (await request.get(`${process.env.E2E_BACKEND}/films/${films.remake_2010}/analysis`)).json()).toBeNull();
        await expect(originalLink).toHaveAttribute("href", `${libraryPath}/${films.eval_a_better_tomorrow_1986}`);
        const remakeV2 = await request.get(`${process.env.E2E_BACKEND}/films/${films.remake_2010}/graph?include_genealogy=true`);
        expect(remakeV2.ok()).toBeTruthy();
        expect((await remakeV2.json()).visibility_policy).toBe("graph-visibility.v2");
        await expect(graph.getByText(graphCopy.relationsMap.REMAKE_OF, { exact: true })).toBeVisible();
        await expect(graph.getByText(graphCopy.tiers.inferred, { exact: true }).first()).toBeVisible();
        await expect(graph.getByText(graphCopy.genealogyOnlyPolicy, { exact: true })).toBeVisible();
        await checkWidth();
        await originalLink.focus();
        await page.keyboard.press("Enter");
        await expect(page).toHaveURL(url => url.pathname === `${libraryPath}/${films.eval_a_better_tomorrow_1986}`);
        await expect(page.getByRole("heading", { level: 1, name: "英雄本色", exact: true })).toBeVisible();
        await page.goBack();
        await expect(originalLink).toBeInViewport();
        await expect(originalLink).toBeFocused();
        await page.goto(libraryPath);
        await page.locator(`.library-card-title[href="${libraryPath}/${films.remake_2010}"]`).click();
        const overlay = page.getByRole("dialog");
        const overlayLink = overlay.getByRole("heading").getByRole("link", { name: originalTitle, exact: true });
        await overlayLink.click();
        await expect(overlay.getByRole("heading", { level: 1, name: "英雄本色", exact: true })).toBeInViewport();
        await overlay.locator("[data-dialog-initial-focus]").click();
        await expect(overlayLink).toBeInViewport();
        await expect(overlayLink).toBeFocused();
        await visit(films.eval_a_better_tomorrow_1986);
        const remakeTitle = locale === "zh"
          ? "英雄本色（1986）后来被翻拍为A Better Tomorrow（2010）"
          : "英雄本色 (1986) was later remade as A Better Tomorrow (2010)";
        const remake = detail.getByRole("article").filter({ has: page.locator("h4", { hasText: remakeTitle }) });
        await expect(remake.getByRole("heading").getByRole("link", { name: laterTitle, exact: true }))
          .toHaveAttribute("href", `${libraryPath}/${films.remake_2010}`);
        await expect(detail.getByRole("heading", { name: copy.title, exact: true })).toBeVisible();
        await expect(remake.getByText(copy.genealogyLead, { exact: true })).toBeVisible();
        await expect(remake.getByRole("button", { name: copy.accept, exact: true })).toHaveCount(0);
        await expect(remake.getByRole("button", { name: copy.correct, exact: true })).toHaveCount(0);
        await expect(remake.getByRole("link", { name: "Fixture catalog" })).toHaveAttribute("href", "https://example.org/catalog");
        await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toBeVisible();
        const graphFilters = graph.getByRole("group", { name: graphCopy.layerFilterLabel });
        await graphFilters.getByRole("button").nth(1).click();
        await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toBeVisible();
        await expect(graph.getByText(graphCopy.relationsMap.HAS_GENRE, { exact: true })).toHaveCount(0);
        await graphFilters.getByRole("button").nth(2).click();
        await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toHaveCount(0);
        await expect(graph.getByText(graphCopy.relationsMap.HAS_GENRE, { exact: true }).first()).toBeVisible();
        await graphFilters.getByRole("button").nth(0).click();
        await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toBeVisible();
        const filmApi = `${process.env.E2E_BACKEND}/films/${films.eval_a_better_tomorrow_1986}`;
        const rows = (await (await request.get(filmApi + "/analysis-review")).json()).relations;
        const original = rows.find((row: { predicate: string }) => row.predicate === "REMAKE_OF");
        expect(original.review_status).toBe("proposed");
        // Simulate a decision that was saved before the reading-first UI.
        expect((await request.put(`${filmApi}/assertions/${original.id}/review`, {
          data: { revision: original.revision, decision: "accepted" },
        })).ok()).toBeTruthy();
        await page.reload();
        await expect(remake.getByText(copy.states.accepted, { exact: false })).toBeVisible();
        await expect(preview).not.toBeChecked();
        await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toHaveCount(0);
        await preview.check();
        await expect(graph.getByText(graphCopy.tiers.accepted, { exact: true })).toBeVisible();
        const more = remake.getByRole("button", { name: copy.relationActions.replace("{relation}", remakeTitle) });
        await more.focus();
        await page.keyboard.press("ArrowDown");
        await expect(remake.getByRole("button", { name: copy.correct })).toBeFocused();
        await page.keyboard.press("Escape");
        await expect(more).toBeFocused();
        await more.click();
        await remake.getByRole("button", { name: copy.correct }).click();
        await expect(page.getByRole("dialog", { name: copy.correct })).toBeVisible();
        await page.getByRole("button", { name: copy.cancel, exact: true }).last().click();
        if (locale === "zh" && width === 1280) {
          await more.click();
          await remake.getByRole("button", { name: copy.correct }).click();
          const editor = page.getByRole("dialog", { name: copy.correct });
          await editor.getByLabel(copy.predicate).selectOption("INFLUENCED_BY");
          await editor.getByPlaceholder(copy.targetPlaceholder).fill("A Better Tomorrow");
          await editor.getByRole("button", { name: /A Better Tomorrow.*2010/ }).click();
          await editor.getByRole("button", { name: copy.saveCorrection }).click();
          await expect(detail.getByText(copy.yourCorrection, { exact: true })).toBeVisible();
          await page.reload();
          await preview.check();
          await expect(detail.getByText(copy.yourCorrection, { exact: true })).toBeVisible();
          await expect(remake).toHaveCount(0);
          await detail.getByText(copy.rejectedHistory, { exact: true }).click();
          await expect(remake).toBeVisible();
          await expect(graph.getByText(graphCopy.tiers.curated, { exact: true })).toBeVisible();
          await expect(graph.getByText(graphCopy.incomingRelationsMap.REMAKE_OF, { exact: true })).toHaveCount(0);
        }
        await expectFactualGraph(request, films.eval_a_better_tomorrow_1986);
        await checkWidth();

        await visit(films.eval_hero_2002);
        const theme = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /Conflicting testimony/ }) });
        const style = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /Color-coded wuxia formalism/ }) });
        await expect(theme.getByRole("link", { name: "Fixture catalog" })).toHaveAttribute("href", "https://example.org/catalog");
        await expect(theme.getByText("Catalog note for this relationship.")).toBeVisible();
        await expect(theme.getByText(copy.interpretation, { exact: true })).toBeVisible();
        await expect(theme.getByText(copy.stances.supports, { exact: true })).toBeVisible();
        await expect(style.getByText(copy.noSource, { exact: true })).toBeVisible();
        await expect(style.getByRole("link")).toHaveCount(0);
        const question = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /Hero.*2002.*[?？]/ }) });
        await expect(question.getByRole("link")).toHaveCount(0);
        await expect(question.getByRole("button", { name: copy.resolve })).toBeVisible();
        await expect(detail.getByText("Unmatched style", { exact: true })).toBeHidden();
        await question.getByRole("button", { name: copy.skip }).click();
        await expect(question).toHaveCount(0);
        await detail.getByText(copy.analysisNotes, { exact: true }).click();
        const skipped = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /^Hero[（ (]+2002/ }) });
        await skipped.getByRole("button", { name: copy.reopen }).click();
        await expect(question).toBeVisible();
        await checkWidth();

        await visit(films.eval_infernal_affairs_2002);
        const summary = detail.getByText("Detail fixture for 无间道.", { exact: true });
        await expect(summary).toBeVisible();
        const infernalApi = `${process.env.E2E_BACKEND}/films/${films.eval_infernal_affairs_2002}/analysis-review`;
        const before = (await (await request.get(infernalApi)).json()).relations[0];
        const relation = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /The Departed/ }) });
        await expect(relation.getByRole("heading").getByRole("link")).toHaveCount(0);
        await expect(graph.getByText(/The Departed/).first()).toBeVisible();
        await expect(graph.getByText(graphCopy.notInLibrary, { exact: false }).first()).toBeVisible();
        await relation.getByRole("button").click();
        await relation.getByRole("button", { name: copy.hide, exact: true }).click();
        const zero = locale === "zh" ? "当前有 0 条可见关系" : "0 visible relationships";
        await expect(detail.getByText(zero, { exact: true })).toBeVisible();
        await expect(graph.getByText(/The Departed/)).toHaveCount(0);
        await page.reload();
        await preview.check();
        await expect(summary).toBeVisible();
        await expect(detail.getByText(zero, { exact: true })).toBeVisible();
        await expect(detail.getByRole("article")).toHaveCount(0);
        await expect(graph.getByText(/The Departed/)).toHaveCount(0);
        expect((await (await request.get(infernalApi)).json()).relations[0]).toEqual({ ...before, hidden: true });
        await detail.getByText(copy.hiddenHistory, { exact: true }).click();
        await relation.getByRole("button", { name: copy.showAgain }).click();
        await expect(detail.getByText(zero, { exact: true })).toHaveCount(0);
        await expect(graph.getByText(/The Departed/).first()).toBeVisible();
        expect((await (await request.get(infernalApi)).json()).relations[0]).toEqual(before);
        await expectFactualGraph(request, films.eval_infernal_affairs_2002);
        await checkWidth();
      } finally {
        await control("identity_cleanup");
      }
    });
  }
}
