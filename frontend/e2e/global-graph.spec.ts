import { expect, test } from "@playwright/test";
import en from "../messages/en.json";
import zh from "../messages/zh.json";

for (const locale of ["en","zh"] as const) for (const width of [1280,390]) {
  test(`global film paths and bounded preview in ${locale} at ${width}px`,async ({page,request})=>{
    const t=(locale==="zh"?zh:en).GlobalGraph;
    const action=(action:string)=>request.post(process.env.E2E_BACKEND+"/__e2e/control",
      {headers:{"x-e2e-token":process.env.E2E_TOKEN!},data:{action}});
    await page.setViewportSize({width,height:844});
    await page.addInitScript(()=>Object.defineProperty(crypto,"randomUUID",{value:undefined,configurable:true}));
    try {
      const fixture=await action("genealogy_detail_fixture");expect(fixture.ok()).toBeTruthy();
      const {eval_hero_2002:a,eval_a_better_tomorrow_1986:b}=await fixture.json();
      await page.goto(`/${locale}/explore/graph`);
      await page.getByRole("combobox",{name:t.from,exact:true}).selectOption(a);
      await page.getByRole("combobox",{name:t.to,exact:true}).selectOption(b);
      const atlas=page.getByRole("region",{name:t.atlas});
      await expect(atlas.getByRole("heading",{name:t.list})).toBeVisible();
      await expect(page.getByText(t.noKey)).toBeVisible();
      const zoom=atlas.getByRole("button",{name:t.zoomIn});await zoom.focus();await page.keyboard.press("Enter");
      await expect(atlas.locator("svg")).not.toHaveAttribute("viewBox","0 0 660 400");
      const expand=atlas.locator("li button").first();await expand.focus();await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/seed=(con|concept)_/);
      await expect(atlas.getByRole("heading",{level:2})).toBeFocused();
      await page.getByRole("combobox",{name:t.radius}).selectOption("2");
      await page.getByRole("combobox",{name:t.depth}).selectOption("1");
      const find=page.getByRole("button",{name:t.find});await find.focus();await page.keyboard.press("Enter");
      const paths=page.getByRole("region",{name:t.paths});
      await expect(paths.getByText(t.no_path)).toBeVisible();
      await page.getByRole("combobox",{name:t.depth}).selectOption("3");
      await expect(paths.getByRole("heading",{level:3}).first()).toBeVisible();
      await expect(paths.getByText(locale==="zh"?/枢纽惩罚/:/hub \+/).first()).toBeVisible();
      await paths.getByRole("link").last().focus();await page.keyboard.press("Enter");
      await expect(page).toHaveURL(new RegExp("/library/"+b+"$"));
      await page.goBack();
      await expect(paths.getByRole("heading",{level:3}).first()).toBeVisible();
      await page.getByRole("combobox",{name:t.sources}).selectOption("facts");
      await expect(page.getByText(t.noKey)).toHaveCount(0);
      await page.getByRole("combobox",{name:t.addFilm}).selectOption(a);
      await page.getByRole("button",{name:t.add,exact:true}).click();
      await page.getByRole("button",{name:t.previewBatch,exact:true}).click();
      const dialog=page.getByRole("dialog",{name:t.previewBatch});
      await expect(dialog.getByText(t.analysis_key_missing)).toBeVisible();
      await expect(dialog.getByRole("button",{name:t.confirm})).toBeDisabled();
      await page.keyboard.press("Escape");await expect(dialog).toHaveCount(0);
      if(locale==="en" && width===1280){
        const enabled=await request.post(process.env.E2E_BACKEND+"/__e2e/control",{
          headers:{"x-e2e-token":process.env.E2E_TOKEN!}, data:{action:"graph_batch_fixture",film_id:a}});
        expect(enabled.ok()).toBeTruthy();
        await page.getByRole("button",{name:t.previewBatch,exact:true}).click();
        await expect(dialog.getByText(/offline-batch-fixture/)).toBeVisible();
        await dialog.getByRole("button",{name:t.confirm}).click();
        await page.getByRole("link",{name:t.activity}).click();
        const progress=page.getByRole("region",{name:t.activity});
        await expect(progress.getByRole("status")).toContainText(t.succeeded);
        await expect(progress.getByRole("status")).toContainText("1 / 1");
      }
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy();
    } finally { await action("graph_batch_reset"); await action("identity_cleanup"); }
  });
}
