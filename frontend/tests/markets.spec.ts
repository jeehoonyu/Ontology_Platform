import {readFileSync} from "node:fs";
const study:typeof import("../src/workspaces/factor-validation.json")=JSON.parse(
  readFileSync(new URL("../src/workspaces/factor-validation.json",import.meta.url),"utf8")
);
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
  await expect(panel.locator("article").getByRole("link")).toHaveCount(2);
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});
test("Markets uses the most probable class even when the signed score is positive", async ({page}) => {
  await page.route("**/financial/market?*", route => route.fulfill({json:{
    symbol:"AAPL", fetched:1700000000, quote:null, inference:"sentence tone active",
    stories:[{item_id:"sample", title:"Annual meeting", url:"https://example.org/",
      published:1700000000, score:0.1, method:"PhraseBank · sentence tone", modeled:true,
      probabilities:[0.1,0.7,0.2], tone:"Neutral"}]
  }}));
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel = page.getByRole("region",{name:"Financial dashboard"});
  await expect(panel.getByText(/Neutral 70.0%/)).toBeVisible();
  const filter = panel.getByRole("combobox",{name:"Sentiment"});
  await filter.selectOption("Positive");
  await expect(panel.getByText("No matching headlines.")).toBeVisible();
  await filter.selectOption("Neutral");
  await expect(panel.getByText("Annual meeting")).toBeVisible();
});

test("Company evidence and returns follow the price window", async ({page}) => {
  const points = Array.from({length:8}, (_,i)=>[1700000000+i*86400,100+i]);
  await page.route("**/financial/market?*", route=>route.fulfill({json:{
    symbol:"AAPL", fetched:1700900000, quote:{name:"Apple",currency:"USD",price:107,asof:1700800000,points},
    stories:[{item_id:"a",title:"Apple rises while Microsoft falls",url:"https://example.org/",
      published:1700000000,score:0,method:"Baseline",modeled:true,clause:"Apple rises",
      company_score:0.8,company_method:"FinBERT",company_label:"Positive"}],
    relationships:[{kind:"story_issuer",source:"a",target:"issuer:apple"}],
    history:[{time:points[1][0],score:0.8,count:1,move:0.99,evidence:["a"]},
             {time:points[7][0],score:-0.1,count:1,move:null}]
  }}));
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel=page.locator(".markets");
  await expect(panel.getByText(/FinBERT.*Apple rises/)).toBeVisible();
  await panel.getByText("Proposed ontology links").click();
  await expect(panel.getByText(/issuer:apple/)).toBeVisible();
  await expect(panel.getByRole("img",{name:"AAPL company sentiment trend"})).toBeVisible();
  await panel.getByText(/1 of 1 directions matched/).click();
  await expect(panel.getByText(/0.99%/)).toBeVisible();
  await panel.getByLabel("Price history").selectOption("5");
  await expect(panel.getByText(/No directional outcomes/)).toBeVisible();
  await expect(panel.getByText(/Pending/)).toBeVisible();
  await expect(panel.getByText(/0.99%/)).toHaveCount(0);
});

test("Saved history remains accessible when live quotes fail", async ({page})=>{
  await page.route("**/financial/market?*", route=>route.abort());
  await page.route("**/financial/archive?*", route=>route.fulfill({json:{archive:{
    listing:{issuer:"Apple",cik:"320193",security:"Common stock",exchange:"Nasdaq",
      filing:"https://www.sec.gov/",verified:1700000000},closes:30,count:1,
    recent:[{digest:"a",title:"Apple earnings",url:"https://example.org/",published:1699900000,seen:1700000000}],
    observed:{samples:0,folds:[],hits:0,majority:0},
    backfill:{samples:7,hits:1,majority:0,folds:[{time:1700000000,train:5,predicted:true,actual:true,baseline:false}]}
  }}}));
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel=page.getByRole("region",{name:"Saved financial history"});
  await expect(panel.getByText(/Waiting for five/)).toBeVisible();
  await panel.getByLabel("News timing").selectOption("published");
  await panel.getByText("Inspect predictions").click();
  await expect(panel.getByText(/Forecast up/)).toBeVisible();
  await panel.getByText(/Latest saved headlines/).click();
  await expect(panel.getByText(/First seen/)).toBeVisible();
  await panel.getByLabel("News timing").selectOption("seen");
  await expect(panel.getByText(/Forecast up/)).toHaveCount(0);
});

test("Coverage separates observed outcomes from backfill and navigates rivals", async ({page})=>{
  const totals={forecasts:2,covered:1,finbert:1,price:0,combined:2,majority:1};
  await page.route("**/financial/coverage",route=>route.fulfill({json:{
    universe:{NVDA:{issuer:"Nvidia"},AMD:{issuer:"AMD"},AAPL:{issuer:"Apple"}},
    summary:{companies:{NVDA:{}},updated:1700000000,backfill:totals,observed:{forecasts:0,covered:0}}
  }}));
  await page.route("**/financial/market?*", route=>route.fulfill({json:{quote:null,stories:[],fetched:1700000000}}));
  await page.route("**/financial/archive?*",route=>route.fulfill({json:{archive:{
    listing:{issuer:"Nvidia",cik:"1045810"},count:1,closes:2,recent:[],
    relationships:{sector:"Technology",industry:"Chips",competitors:{AMD:"https://www.sec.gov/"},peers:[]},
    observed:{samples:0,folds:[]},backfill:{samples:0,folds:[],comparison:{hits:totals,folds:[]}}
  }}}));
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel=page.locator(".markets");
  await panel.getByText("Company coverage and model comparison").click();
  await expect(panel.getByText("No matched forecasts yet.")).toBeVisible();
  await panel.getByLabel("Benchmark timing").selectOption("backfill");
  await expect(panel.getByText("100.0%")).toBeVisible();
  await panel.getByLabel("Tracked company").selectOption("NVDA");
  await expect(panel.getByText("Saved history · NVDA")).toBeVisible();
  await panel.getByRole("button",{name:"AMD",exact:true}).click();
  await expect(panel.getByLabel("Symbol")).toHaveValue("AMD");
});

test("Collection health keeps saved history available during recovery", async ({page})=>{
  let failed = true;
  let retries = 0;
  await page.route("**/financial/market?*",route=>route.fulfill({json:{quote:null,stories:[],fetched:1700000000}}));
  await page.route("**/financial/health",route=>route.fulfill({json:{health:{
    last:1700000000, missed:true, expected:20802, forecasts:3, settled:1,
    runs:[{id:1,kind:"scheduled",stage:"finished",heartbeat:1700000060,state:"partial",symbols:100,started:1700000000,finished:1700000060,
      prices:1,news:12,duplicates:20,retries:1,backup:"backup.sqlite"}],
    failures:failed?[{symbol:"NVDA",issues:"Google news",latest:20802,checked:1700000060}]:[]
  }}}));
  await page.route("**/financial/retry?symbol=NVDA",route=>{
    expect(route.request().method()).toBe("POST");
    if (++retries===1) return route.fulfill({status:403,body:"Forbidden"});
    failed=false;
    return route.fulfill({json:{complete:true}});
  });
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const panel=page.getByRole("region",{name:"Collection monitoring"});
  await expect(panel.getByText(/Scheduled collection overdue/)).toBeVisible();
  await panel.locator("summary").click();
  await expect(panel.getByText(/Last progress/)).toBeVisible();
  await expect(panel.getByText(/Backup verified/)).toBeVisible();
  const retry=panel.getByRole("button",{name:"Retry NVDA"});
  await retry.click();
  await expect(panel.getByText(/Operator permission required/)).toBeVisible();
  await retry.click();
  await expect(panel.getByText("NVDA recovered.")).toBeVisible();
  await expect(retry).toHaveCount(0);
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

async function openGraph(page:import("@playwright/test").Page){
  const root="cik:1";
  const common={revision:1,reviewer:"catalog",seen:1700000000,effective:1699900000,changed:1700000000,
    url:"https://www.sec.gov/",details:{},source:root,status:"verified"};
  const edges=[
    {...common,id:"a",target:"cik:2",kind:"competitor",label:"Competition"},
    {...common,id:"b",target:"edgar:3",kind:"filing",label:"Form 8-K"},
    {...common,id:"c",source:"edgar:3",target:"earnings:4",kind:"earnings",label:"Q1 · $5B",details:{sales:5}},
    {...common,id:"d",source:"news:5",target:root,kind:"mentions",label:"Unverified story",status:"pending"}
  ];
  await page.route("**/financial/market?*",route=>route.fulfill({json:{symbol:"AAPL",fetched:1700000000,
    quote:{name:"Apple",currency:"USD",price:101,asof:1700000000,points:[[1699900000,99],[1700000000,101]]},stories:[]}}));
  await page.route("**/financial/graph?*",route=>{
    const params=new URL(route.request().url()).searchParams;
    return route.fulfill({json:{root:params.get("symbol")==="AMD"?"cik:2":root,
      names:{[root]:{name:"Apple",symbol:"AAPL"},"cik:2":{name:"AMD",symbol:"AMD"}},
      canReview:false,verified:10,pending:90,conflicts:0,edges:params.has("at")?[]:edges}});
  });
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  const m=page.locator(".markets");
  await m.getByLabel("Price history").selectOption("5");
  await m.getByText(/Financial ontology ·/).click();
  const g=m.getByRole("region",{name:"Financial ontology"});
  return {m,g};
}

test("Financial graph preserves chart context and separates candidates from evidence",async ({page})=>{
  const {m,g}=await openGraph(page);
  await g.getByText("Explore AMD").click();
  await g.getByText("Back to AAPL").click();
  await expect(m.getByLabel("Price history")).toHaveValue("5");
  await g.getByLabel(/Relationship \(/).selectOption("c");
  await expect(g.getByRole("heading",{name:/Earnings/})).toBeVisible();
  await expect(g.locator(".react-flow__node")).toHaveCount(4);
  await g.getByLabel("Show links").selectOption("Review queue");
  await expect(g.getByRole("heading",{name:/Unverified story/})).toBeVisible();
  await expect(g.getByText("Approve link")).toHaveCount(0);
  await g.getByLabel("As of (UTC)").fill("2025-01-01T00:00");
  await expect(g.getByText("No evidence recorded by this date.")).toBeVisible();
  await g.getByText("Return to current").click();
  await expect(g.getByRole("heading",{name:/Unverified story/})).toBeVisible();
  expect(await m.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("financial graph handles Escape, undo and keyboard movement", async ({page})=>{
  const {g}=await openGraph(page);
  const node=g.locator(".react-flow__node").first();
  await expect(node).toBeVisible();
  await expect(node).toHaveAttribute("tabindex","0");
  await node.scrollIntoViewIfNeeded();
  const position=()=>node.evaluate(el=>el.style.transform);
  const start=await position();
  async function drag(){
    const box=(await node.boundingBox())!;
    await page.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await page.mouse.down();
    await page.mouse.move(box.x+box.width/2+42,box.y+box.height/2+22,{steps:8});
    await expect.poll(position,{timeout:2000}).not.toBe(start);
  }
  await drag();
  await page.keyboard.press("Escape");
  await page.mouse.up();
  await expect.poll(position,{timeout:2000}).toBe(start);
  await drag();
  await page.mouse.up();
  const undo=g.getByText("Undo move");
  await undo.click();
  await expect.poll(position,{timeout:2000}).toBe(start);
  await expect(node).toBeFocused();
  await node.press("ArrowRight");
  await expect.poll(position,{timeout:2000}).not.toBe(start);
  await undo.click();
  await expect.poll(position,{timeout:2000}).toBe(start);
});

test("Forecast validation separates live outcomes and recalculates costs",async({page})=>{
  const metrics={accuracy:.55,balanced:.52,up:.6,down:.44,trades:4,opportunities:8,gross:.02,turnover:1,brier:.24};
  const horizons=Object.fromEntries([1,5,20].map(h=>[h,{training:55,recorded:8,observed:{n:0},all_prices:{n:0},
    backfill:{n:h*10,issuers:5,dates:3,models:{LightGBM:metrics,"Logistic regression":metrics},month:{},sector:{}}}]));
  await page.route("**/financial/forecasts",route=>route.fulfill({json:{report:{generated:1700000000,sessions:60,missing:0,horizons}}}));
  await page.route("**/financial/market?*",route=>route.fulfill({json:{fetched:1700000000,quote:null,stories:[]}}));
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Forecast validation ·/).click();
  const panel=page.getByRole("region",{name:"Forecast validation",exact:true});
  const model=panel.getByRole("region",{name:"LightGBM results"});
  await expect(model.getByText("Net 1.90%")).toBeVisible();
  await panel.getByLabel("Cost per side (bps)").fill("25");
  await expect(model.getByText("Net 1.75%")).toBeVisible();
  for(const days of [1,5,20]){
    await panel.getByLabel("Forecast horizon").selectOption(String(days));
    await expect(panel.getByText(new RegExp("^"+days*10+" matched forecasts"))).toBeVisible();
  }
  await model.getByText("Model diagnostics").click();
  await expect(model.getByText(/Too few date blocks/)).toBeVisible();
  await panel.getByLabel("Evaluation sample").selectOption("observed");
  await expect(panel.getByText("No settled forecasts in this sample.")).toBeVisible();
  await expect(model).toHaveCount(0);
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("Factor comparison uses matched horizons and two-sided costs", async ({page})=>{

  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Forecast validation ·/).click();
  await page.getByText(/Factor comparison ·/).click();
  const panel=page.getByRole("region",{name:"Factor comparison",exact:true});
  await expect(panel.getByText(/EPS available/)).toBeVisible();
  for(const h of ["1","5","20"] as const){
    await panel.getByLabel("Factor horizon").selectOption(h);
    const sample=study.horizons[h];
    await expect(panel.getByText(new RegExp("^"+sample.models.Momentum.n+" matched"))).toBeVisible();
    for(const cost of [10,0,25]){
      await panel.getByLabel(/Factor cost/).fill(String(cost));
      for(const [name,m] of Object.entries(sample.models)){
        const card=panel.getByRole("region",{name:name+" comparison",exact:true});
        await expect(card.getByText("Net "+((m.gross-cost*m.turnover/10000)*100).toFixed(2)+"%")).toBeVisible();
      }
    }
  }
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("Portfolio comparison updates costs, horizons and earnings coverage",async({page})=>{
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Forecast validation ·/).click();
  await page.getByText(/Portfolio backtest ·/).click();
  const panel=page.getByRole("region",{name:"Portfolio backtest"});
  await expect(panel.getByRole("img")).toHaveCount(4);
  for(const h of ["1","5","20"]){
    await panel.getByLabel("Rebalance interval").selectOption(h);
    const value=panel.getByRole("group",{name:"SPY portfolio"}).locator("strong");
    let previous=Infinity;
    for(const cost of ["0","10","25"]){
      await panel.getByLabel("Trading cost per side").selectOption(cost);
      const current=parseFloat((await value.innerText()).replace("Net return ",""));
      expect(current).toBeLessThan(previous);
      previous=current;
    }
  }
  await panel.getByText("Historical earnings coverage").click();
  await expect(panel.getByText(/^2023 ·/)).toBeVisible();
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("Historical quality separates verified coverage from exploratory EPS",async({page})=>{
  if(!process.env.REAL_HISTORY_QUALITY){
    const year={NVDA:{eligible:4,verified:0,fresh:20,days:100,sector:"Information Technology"}};
    const result={"1":{LightGBM:.1},"5":{LightGBM:.2},"20":{LightGBM:.3}};
    await page.route("**/financial/history-quality",route=>route.fulfill({json:{report:{
      first:"2021-12-20",last:"2026-12-18",sessions:1255,version:"fixture",cohort:["NVDA"],
      discrepancies:{FDX:1},years:{"2023":year},pilot:{NVDA:{rows:1,reason:"No consensus timestamp"}},
      quarantined:0,studies:{full:result,restricted:result,control:result}
    }}}));
  }
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Forecast validation ·/).click();
  await page.getByText("Historical data quality and matched studies").click();
  const panel=page.getByRole("region",{name:"Historical data quality"});
  await expect(panel.getByText(/1255 exchange sessions/)).toBeVisible();
  await panel.getByLabel("Coverage year").selectOption("2023");
  await panel.getByLabel("Coverage sector").selectOption("Information Technology");
  await panel.getByLabel("Coverage company").selectOption("NVDA");
  await expect(panel.getByText(/0 of 4 completed/)).toBeVisible();
  await panel.getByText(/Consensus pilot/).click();
  await expect(panel.getByText(/No consensus timestamp/).first()).toBeVisible();
  for(const sample of ["full","restricted","control"]){
    await panel.getByLabel("Research universe").selectOption(sample);
    for(const h of ["1","5","20"]){
      await panel.getByLabel("Research horizon").selectOption(h);
      await expect(panel.getByText(/^LightGBM/)).toContainText("%");
    }
  }
  expect(await panel.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
});

test("Review a suggestion, replay and reverse it",async({page})=>{
  if(!process.env.REAL_REVIEW){
    let status="pending",revision=1;
    await page.route("**/financial/graph?*",route=>{
      const past=route.request().url().includes("at=");
      return route.fulfill({json:{root:"a",names:{a:{symbol:"AAPL",name:"Apple"},b:{symbol:"META",name:"Meta"}},
        edges:[{id:"s",source:"a",target:"b",kind:"competitor",status:past?"pending":status,revision:past?1:revision,
          label:"Possible competition",seen:1,changed:2,effective:1,url:"https://example.org",check:"archive match",
          details:{suggestion:"Headline comparison",excerpt:"Apple to rival Meta"},
          history:revision>1&&!past?[{revision:1,changed:1,status:"pending"}]:[]}],canReview:!past,verified:0,pending:1,conflicts:0}});
    });
    await page.route("**/financial/graph/review",route=>{
      status=route.request().postDataJSON().status;
      return route.fulfill({json:{id:"s",status,revision:++revision}});
    });
  }
  await page.goto("/workspace/decision");
  await page.getByText("Markets",{exact:true}).click();
  await page.getByText(/Financial ontology ·/).click();
  const g=page.getByRole("region",{name:"Financial ontology"});
  await g.getByLabel("Show links").selectOption("Suggestions");
  await expect(g.getByText(/Source check/)).toBeVisible();
  const relationship=g.getByLabel(/Relationship \(/);
  const id=await relationship.inputValue();
  await g.getByText("Save layout").click();
  await expect(g.getByText(/Layout saved/)).toBeVisible();
  await expect(g.getByText("Approve link")).toBeDisabled();
  await g.getByLabel("Decision reason").fill("Isolated test of source confirmation");
  await g.getByLabel(/I checked the source/).check();
  await g.getByText("Approve link").click();
  await expect(g.getByText(/Saved revision/)).toBeVisible();
  await g.getByText("Replay v1",{exact:true}).click();
  await expect(g.getByText("Approve link")).toHaveCount(0);
  await g.getByText("Return to current").click();
  await expect(relationship).toHaveValue(id);
  await g.getByLabel("Decision reason").fill("Reversed in isolated test");
  await g.getByText("Reject link").click();
  await expect(g.getByText(/Saved revision 3 .*rejected/)).toBeVisible();
  await expect(relationship).toHaveValue(id);
});
