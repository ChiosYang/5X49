import { expect, test } from "@playwright/test";

test("existing film analysis translates on demand, retries and stays cached across locales", async ({ page, request }) => {
  const backend = process.env.E2E_BACKEND!;
  async function control(action: string, mode?: string) {
    const response = await request.post(backend + "/__e2e/control", {
      headers: { "x-e2e-token": process.env.E2E_TOKEN! }, data: { action, mode },
    });
    expect(response.ok()).toBeTruthy();
    return response.json();
  }
  try {
    const films = await control("genealogy_detail_fixture");
    const id = films.eval_hero_2002;
    const source = await (await request.get(`${backend}/films/${id}/analysis`)).json();
    const original = "Detail fixture for 英雄.";
    const translated = "测试译文 " + original;
    await control("translation_fixture", "limited");
    await page.goto(`/zh/library/${id}`);
    const panel = page.locator("#film-analysis");
    await expect(panel.getByText(original, { exact: true })).toBeVisible();
    await expect(panel.getByText("翻译暂不可用，当前显示原文。")).toBeVisible();
    expect((await control("translation_stats")).calls).toBe(1);
    await control("translation_fixture", "ok");
    await panel.getByRole("button", { name: "重试翻译" }).click();
    await expect(panel.getByText(translated, { exact: true })).toBeVisible();
    await expect(panel.getByText("机器翻译", { exact: true })).toBeVisible();
    const theme = panel.getByRole("article").filter({ has: page.getByRole("heading", { name: /Conflicting testimony/ }) });
    await expect(theme.getByRole("heading")).toContainText("测试译文 Conflicting testimony（Conflicting testimony）");
    await expect(theme.getByText("测试译文 The story gives competing accounts.")).toBeVisible();
    await expect(theme.getByText("测试译文 Catalog note for this relationship.")).toBeVisible();
    await expect(theme.getByRole("link", { name: "Fixture catalog" })).toHaveAttribute("href", "https://example.org/catalog");
    await panel.getByRole("button", { name: "查看原文" }).click();
    await expect(panel.getByText(original, { exact: true })).toBeVisible();
    await expect(theme.getByText("Catalog note for this relationship.", { exact: true })).toBeVisible();
    await panel.getByRole("button", { name: "查看译文" }).click();
    await expect(panel.getByText(translated, { exact: true })).toBeVisible();
    await page.goto(`/en/library/${id}`);
    await expect(panel.getByText(original, { exact: true })).toBeVisible();
    await expect(panel.getByText("Machine translation", { exact: true })).toHaveCount(0);
    await page.goto(`/zh/library/${id}`);
    await page.reload();
    await expect(panel.getByText(translated, { exact: true })).toBeVisible();
    expect((await control("translation_stats")).calls).toBe(2);
    expect(await (await request.get(`${backend}/films/${id}/analysis`)).json()).toEqual(source);
  } finally {
    await control("translation_fixture", "reset");
    await control("identity_cleanup");
  }
});
