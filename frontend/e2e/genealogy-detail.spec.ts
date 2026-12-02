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
      const control = (action: string) => request.post(`${process.env.E2E_BACKEND}/__e2e/control`, {
        headers: { "x-e2e-token": process.env.E2E_TOKEN! }, data: { action },
      });
      await page.setViewportSize({ width, height: 844 });
      try {
        const seeded = await control("genealogy_detail_fixture");
        expect(seeded.ok()).toBeTruthy();
        const films = await seeded.json();
        const detail = page.locator("#film-analysis");
        const visit = async (filmId: string) => {
          await page.goto(`/${locale}/library/${filmId}`);
          await detail.scrollIntoViewIfNeeded();
        };
        const checkWidth = async () => {
          expect(await detail.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
        };

        await visit(films.eval_a_better_tomorrow_1986);
        const remakeTitle = locale === "zh"
          ? "A Better Tomorrow（2010）翻拍自英雄本色（1986）"
          : "A Better Tomorrow (2010) is a remake of 英雄本色 (1986)";
        const remake = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: remakeTitle, exact: true }) });
        await expect(remake.getByText(copy.states.proposed, { exact: true })).toBeVisible();
        await expect(remake.getByRole("link", { name: "Fixture catalog" })).toHaveAttribute("href", "https://example.org/catalog");
        await remake.getByRole("button", { name: copy.accept, exact: true }).click();
        await expect(remake.getByText(copy.states.accepted, { exact: true })).toBeVisible();
        await page.reload();
        await expect(remake.getByText(copy.states.accepted, { exact: true })).toBeVisible();
        await expectFactualGraph(request, films.eval_a_better_tomorrow_1986);
        await checkWidth();

        await visit(films.eval_hero_2002);
        const theme = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /Conflicting testimony/ }) });
        const style = detail.getByRole("article").filter({ has: page.getByRole("heading", { name: /Color-coded wuxia formalism/ }) });
        await expect(theme.getByRole("link", { name: "Fixture catalog" })).toHaveAttribute("href", "https://example.org/catalog");
        await expect(theme.getByText("Catalog note for this relationship.")).toBeVisible();
        await expect(style.getByText(copy.noSource, { exact: true })).toBeVisible();
        await expect(style.getByRole("link")).toHaveCount(0);
        await checkWidth();

        await visit(films.eval_infernal_affairs_2002);
        const summary = detail.getByText("Detail fixture for 无间道.", { exact: true });
        await expect(summary).toBeVisible();
        await detail.getByRole("button", { name: copy.reject, exact: true }).click();
        const zero = locale === "zh" ? "当前有 0 条可见关系" : "0 visible relationships";
        await expect(detail.getByText(zero, { exact: true })).toBeVisible();
        await page.reload();
        await expect(summary).toBeVisible();
        await expect(detail.getByText(zero, { exact: true })).toBeVisible();
        await expect(detail.getByRole("article")).toHaveCount(0);
        await detail.getByText(copy.rejectedHistory, { exact: true }).click();
        await expect(detail.getByRole("article").getByText(copy.states.rejected, { exact: true })).toBeVisible();
        await expectFactualGraph(request, films.eval_infernal_affairs_2002);
        await checkWidth();
      } finally {
        await control("identity_cleanup");
      }
    });
  }
}
