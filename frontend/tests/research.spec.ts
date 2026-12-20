import {test,expect} from "@playwright/test";

test.beforeEach(async({page})=>{
  if(process.env.REAL_RESEARCH)return;
  const names=["Logistic","LightGBM","Momentum","Equal weight","SPY","Scaled LightGBM"];
  const books=Object.fromEntries(["0","10","25","50"].map(k=>[k,Object.fromEntries(names.map(n=>[n,{total:.2,volatility:.1,drawdown:-.1,turnover:5}]))]));
  const trial={n:100,books,regimes:{"Rising / low":{dates:2,accuracy:.52}},scores:{Logistic:{accuracy:.51},LightGBM:{accuracy:.52}}};
  const variants={Price:trial,Sector:trial,"Market indicators":trial};
  const target={Absolute:variants,"Market relative":variants,"Sector relative":variants};
  const version="a".repeat(64);
  await page.route("**/financial/research**",route=>{
    const url=new URL(route.request().url());
    if(url.searchParams.has("version"))expect(url.searchParams.get("version")).toBe(version);
    return route.fulfill({json:url.pathname.endsWith("/position")?
      {count:2,weights:{LightGBM:.05},model:version,day:19418,cutoff:19416,trainEnd:19415,state:"Rising",score:[0,0,0,0,.4,.5]}:
      {version,first:"2023-03-02",last:"2026-11-30",issuers:99,results:{1:target,5:target,20:target}}});
  });
  await page.route("**/financial/graph?*",route=>route.fulfill({json:{root:"a",names:{a:{name:"Apple"}},edges:[],verified:0,pending:0,conflicts:0}}));
});

test("relative forecasts and portfolio evidence",async({page})=>{
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Forecast validation ·/).click();
  await page.getByText("Relative forecasts and portfolio risk").click();
  const r=page.getByRole("region",{name:"Relative forecast study"});
  for(const target of ["Absolute","Market relative","Sector relative"]){
    await r.getByLabel("Prediction target").selectOption(target);
    for(const h of ["1","5","20"]){
      await r.getByLabel("Holding sessions").selectOption(h);
      await r.getByLabel("Execution cost").selectOption("50");
      await expect(r.getByText(/Feature cutoff/)).toBeVisible();
      await expect(r.getByText(/Net /)).toHaveCount(6);
    }
  }
  await r.getByText(/Feature and regime/).click();
  await expect(r.getByText(/matched forecasts/)).toBeVisible();
  await r.getByLabel("Entry number").selectOption("0");
  await expect(r.getByText(/Entry 2023-03-02/)).toBeVisible();
  await r.getByText(/Financial ontology/).click();
  await expect(r.getByText(/No evidence recorded/)).toBeVisible();
  expect(await r.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("Workshop research revision survives publication",async({page})=>{
  const draft=await page.request.post("/artifacts",{data:{artifact_type:"workshop",display_name:"Research "+crypto.randomUUID(),
    state:{nodes:[],edges:[],widgets:[]},layout:{}}});
  await page.goto("/workspace/workshop?artifact="+(await draft.json()).id);
  const click=(name:string)=>page.getByRole("button",{name,exact:true}).click();
  await click("Add research widgets");
  const dialog=page.getByRole("dialog");
  await expect(dialog.getByText(/Research revision/)).toHaveCount(2);
  await expect(dialog.getByText(/Feature cutoff/)).toBeVisible();
  await click("Apply changes");
  await click("Save");
  await expect(page.locator(".operation-message")).toContainText("Saved revision");
  await click("Publish");
  const link=page.getByRole("link",{name:"Open published"});
  await expect(link).toBeVisible();
  await page.goto((await link.getAttribute("href"))!);
  await expect(page.locator(".ws-published").getByText(/Research revision/)).toHaveCount(2);
});
