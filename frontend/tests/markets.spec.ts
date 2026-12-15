import { expect, test } from "@playwright/test";

test("Markets filters sentiment and recovers from unavailable feeds", async ({page}) => {
  let requests = 0;
  await page.route("**/financial/market?*", route => {
    const symbol = new URL(route.request().url()).searchParams.get("symbol");
    const failed = ++requests === 2;
    return route.fulfill({json:{symbol, fetched:1700000000,
      quote:failed ? null : {name:"Example",currency:"USD",price:101,asof:1700000000,points:[[1699900000,99],[1700000000,101]]},
      stories:failed ? null : [1,-1].map(score=>({title:score>0?"Profit rises":"Revenue falls", score, method:"Example model",
        url:"https://example.org/story",item_id:String(score),modeled:true,published:1700000000}))}});
  });
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel=page.getByRole("region",{name:"Financial dashboard"});
  await expect(panel.getByText(/2 model scores/)).toBeVisible();
  await panel.getByRole("combobox",{name:"Sentiment"}).selectOption("Negative");
  await expect(panel.getByText("Profit rises")).toHaveCount(0);
  await expect(panel.getByText("Revenue falls")).toBeVisible();
  await panel.getByLabel("Symbol").fill("msft");
  await panel.getByText("Load symbol").click();
  await expect(panel.getByText(/MSFT · Quote unavailable/)).toBeVisible();
  await panel.getByText("Refresh",{exact:true}).click();
  await expect(panel.getByRole("img",{name:"MSFT daily prices"})).toBeVisible();
  await panel.getByLabel("Price history").selectOption("5");
  await panel.getByLabel("Refresh every minute").uncheck();
  await expect(panel.getByRole("link")).toHaveCount(2);
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});
