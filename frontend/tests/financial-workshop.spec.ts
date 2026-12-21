import { expect, test } from "@playwright/test";

test("financial template saves independent bindings and publishes an isolated revision",async({page},info)=>{
  const draft=await page.request.post("/artifacts",{data:{artifact_type:"workshop",display_name:"Market study "+crypto.randomUUID(),
    state:{nodes:[],edges:[],widgets:[]},layout:{}}});
  expect(draft.ok()).toBeTruthy();
  const id=(await draft.json()).id;
  await page.route("**/financial/coverage",route=>route.fulfill({json:{universe:{AAPL:{issuer:"Apple"},MSFT:{issuer:"Microsoft"},NVDA:{issuer:"Nvidia"}}}}));
  await page.route("**/financial/workshop?*",route=>{
    const params=new URL(route.request().url()).searchParams;
    return route.fulfill({json:{issuer:params.get("symbol"),prices:[[20000,10],[20001,15]],sentiment:[[20000,.3]],news:11,
      stories:[{title:"Story "+params.get("page"),url:"https://example.org",published:1700000000,seen:1700000100,score:.3}],
      comparison:{folds:[{time:1700000000}],hits:{price:1,combined:0}}}});
  });
  await page.goto("/workspace/workshop?artifact="+id);
  const click=(name:string)=>page.getByRole("button",{name,exact:true}).click({timeout:6000});
  const dialog=page.getByRole("dialog");
  const settings=async()=>{
    if(["mobile-375","tablet-768"].includes(info.project.name))await dialog.getByText("Widget settings",{exact:true}).click();
  };
  await click("Add financial template");
  await settings();
  await expect(dialog.locator(".market-widget")).toHaveCount(6);
  await dialog.getByLabel("Widget company").selectOption("MSFT");
  await expect(dialog.getByText(/MSFT · Pinned/)).toBeVisible();
  await dialog.getByLabel("Widget width",{exact:true}).press("ArrowLeft");
  await dialog.getByLabel("Widget section").selectOption({label:"Evidence"});
  await click("Apply changes");
  await click("Undo");
  await click("Live Studio");
  await settings();
  await expect(dialog.getByLabel("Widget company")).toHaveValue("");
  await click("Cancel");
  await click("Redo");
  await click("Preview");
  await expect(dialog.getByText(/MSFT · Pinned/)).toBeVisible();
  await click("Back to editor");
  await page.reload();
  await click("Live Studio");
  await settings();
  await expect(dialog.getByLabel("Widget width",{exact:true})).toHaveValue("5");
  await expect(dialog.getByLabel("Widget company")).toHaveValue("MSFT");
  await click("Cancel");
  await click("Publish");
  const link=page.getByRole("link",{name:"Open published"});
  await expect(link).toBeVisible();
  const href=await link.getAttribute("href");
  await click("Live Studio");
  await settings();
  await dialog.getByLabel("Widget company").selectOption("NVDA");
  await click("Apply changes");
  await click("Save");
  await expect(page.locator(".operation-message")).toContainText("Saved revision");
  await page.goto(href!);
  const view=page.locator(".ws-published");
  await expect(view.getByText(/MSFT · Pinned/)).toBeVisible();
  await view.getByLabel("Dashboard company").selectOption("NVDA");
  await view.getByLabel("History window").selectOption("365");
  await view.getByLabel("Data timing").selectOption("published");
  await page.reload();
  await expect(view.getByText(/NVDA · Linked · 365 days · Retrospective/).first()).toBeVisible();
  await expect(view.getByText(/MSFT · Pinned/)).toBeVisible();
  await click("Older");
  await expect(view.getByText("Story 1")).toBeVisible();
  await click("Reset filters");
  await expect(view.getByLabel("Dashboard company")).toHaveValue("AAPL");
  expect(await view.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("financial widgets recover from access denial and preserve edits on conflict",async({page})=>{
  const draft=await page.request.post("/artifacts",{data:{artifact_type:"workshop",display_name:"Recovery "+crypto.randomUUID(),
    state:{nodes:[],edges:[],widgets:[]},layout:{}}});
  const id=(await draft.json()).id;
  await page.route("**/financial/coverage",route=>route.fulfill({json:{universe:{AAPL:{issuer:"Apple"},MSFT:{issuer:"Microsoft"}}}}));
  let failure=403;
  await page.route("**/financial/workshop?*",route=>failure?route.fulfill({status:failure,body:"Unavailable"}):
    route.fulfill({json:{issuer:"Apple",prices:[[20000,10],[20001,15]],sentiment:[],stories:[],news:0,comparison:{folds:[],hits:{}}}}));
  await page.goto("/workspace/workshop?artifact="+id);
  const click=(name:string)=>page.getByRole("button",{name,exact:true}).click({timeout:6000});
  await click("Add financial template");
  const dialog=page.getByRole("dialog");
  await expect(dialog.getByText(/Access denied/).first()).toBeVisible();
  failure=503;
  await dialog.getByText("Retry widget").first().click();
  await expect(dialog.getByText(/Archive unavailable/).first()).toBeVisible();
  failure=0;
  await dialog.getByText("Retry widget").first().click();
  await expect(dialog.getByRole("img",{name:"Closing prices"})).toBeVisible();
  if(await dialog.getByText("Widget settings",{exact:true}).isVisible() && page.viewportSize()!.width<800)
    await dialog.getByText("Widget settings",{exact:true}).click();
  await dialog.getByLabel("Widget company").selectOption("MSFT");
  await page.route("**/artifacts/"+id+"/**/commands",route=>route.fulfill({status:409,body:"Revision conflict"}));
  await page.route("**/artifacts/"+id+"/commands",route=>route.fulfill({status:409,body:"Revision conflict"}));
  await click("Apply changes");
  await click("Save");
  await expect(page.locator(".operation-message")).toContainText("409");
  await click("Live Studio");
  await expect(dialog.getByText(/MSFT · Pinned/)).toBeVisible();
});
