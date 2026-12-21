import {expect,test} from "@playwright/test";

test("document evidence, analytics and reviewed ontology drafts",async({page})=>{
  test.setTimeout(120000);
  const text="Northstar supplies Meridian. Meridian acquired Harbor Labs. Harbor Labs operates in Boston.";
  if(!process.env.REAL_DOCUMENT_AI){
    await page.route("**/ontology-generator/documents/extract",route=>route.fulfill({json:{
      model:"fixture",excluded:0,entities:["Northstar","Meridian","Harbor Labs","Boston"].map((name,i)=>({name,kind:i===3?"Location":"Company"})),
      links:[{source:"Northstar",target:"Meridian",predicate:"supplies",evidence:"Northstar supplies Meridian."},
        {source:"Meridian",target:"Harbor Labs",predicate:"acquired",evidence:"Meridian acquired Harbor Labs."},
        {source:"Harbor Labs",target:"Boston",predicate:"operates in",evidence:"Harbor Labs operates in Boston."}]
    }}));
  }
  await page.goto("/workspace/ontology");
  await page.getByRole("button",{name:"Document AI",exact:true}).click();
  const d=page.getByRole("dialog",{name:"Document AI"});
  await d.getByLabel("Choose document").setInputFiles({name:"sample.txt",mimeType:"text/plain",buffer:Buffer.from(text)});
  await expect(d.getByLabel(/Source text/)).toHaveValue(text);
  await d.getByText("Extract entities and links").click();
  await expect(d.getByText("Entities (4)",{exact:true})).toBeVisible({timeout:60000});
  await expect(d.getByText("Relationships (3)",{exact:true})).toBeVisible();
  await d.getByLabel("Question",{exact:true}).fill("How many companies are mentioned?");
  await d.getByText("Ask document").click();
  await expect(d.getByText("3 matching entities")).toBeVisible({timeout:30000});
  await d.getByLabel("Question",{exact:true}).fill("Who supplies Meridian?");
  await d.getByText("Ask document").click();
  await expect(d.getByText(/Northstar → supplies → Meridian/)).toBeVisible();
  await d.getByText("Count entities by type").click();
  await expect(d.getByText("Company · 3",{exact:true})).toBeVisible();
  await expect(d.getByText("Location · 1",{exact:true})).toBeVisible();
  await d.getByText("Remove link 3").click();
  await expect(d.getByText("4 matching entities")).toHaveCount(0);
  const create=d.getByText("Create ontology drafts");
  await expect(create).toBeDisabled();
  await d.getByLabel(/I reviewed/).check();
  await create.click();
  await expect(d.getByText("Review Relationships (2)")).toBeVisible();
  expect(await d.evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(2);
  const apply=d.getByText("Apply reviewed graph");
  await expect(apply).toBeDisabled();
  await d.getByLabel(/Create these object types/).check();
  await apply.click();
  await expect(d.getByText(/Created 4 entities and 2 links/)).toBeVisible();
  await d.getByText("Review Entities (4)").click();
  await expect(page.getByRole("group",{name:/Review draft/})).toBeVisible();
});

test("trace applied documents and query the project catalog",async({page})=>{
  const suffix=Date.now().toString()+Math.floor(Math.random()*1000);
  const [a,b,c]=["Aster","Beacon","Cedar"].map(name=>name+suffix);
  for(const [source,target,name] of [[a,b,"first.txt"],[b,c,"second.txt"]]){
    const text=source+" supplies "+target+".";
    const draft=await page.request.post("/ontology-generator/documents/drafts",{data:{
      confirmed:true,document:{name,text},entities:[source,target].map(name=>({name,kind:"Company"})),
      links:[{source,target,predicate:"supplies",evidence:text}]
    }});
    expect(draft.ok(),await draft.text()).toBeTruthy();
    const applied=await page.request.post("/ontology-generator/documents/apply",{data:{
      confirmed:true,drafts:(await draft.json()).drafts.map((d:{id:string})=>d.id)
    }});
    expect(applied.ok(),await applied.text()).toBeTruthy();
  }
  await page.goto("/workspace/ontology");
  await page.getByRole("button",{name:"Document AI",exact:true}).click();
  await page.getByText("Ask across documents and projects").click();
  const input=page.getByLabel("Platform question");
  const result=page.getByRole("region",{name:"Platform answer"});
  await input.fill("How is "+a+" connected to "+c+"?");
  await page.getByText("Ask platform",{exact:true}).click();
  for(const text of ["first.txt","second.txt","Possible match",a+" supplies "+b,b+" supplies "+c])
    await expect(result).toContainText(text);
  await page.getByText("Count objects by project",{exact:true}).click();
  await input.press("Enter");
  await expect(result).toContainText("default");
  await input.fill("List datasets");
  await input.press("Enter");
  await expect(result.locator("li").first()).toContainText("/");
  await input.fill("path from "+a+" to Missing"+suffix);
  await input.press("Enter");
  await expect(result).toContainText("No visible path");
});

test("review OCR from images and scanned PDFs",async({page})=>{
  const fixtures=process.env.OCR_FIXTURE_DIR;
  if(!fixtures)await page.route("**/ontology-generator/documents/read",route=>route.fulfill({
    json:{name:"scan",text:"Northstar supplies Meridian",ocrPages:[1]}
  }));
  await page.goto("/workspace/ontology");
  await page.getByRole("button",{name:"Document AI",exact:true}).click();
  for(const ext of ["png","pdf"]){
    await page.getByLabel("Choose document").setInputFiles(fixtures?fixtures+"/ocr-check."+ext:
      {name:"scan."+ext,mimeType:ext==="pdf"?"application/pdf":"image/png",buffer:Buffer.from("fixture")});
    await expect(page.getByLabel("Source text", {exact:false})).toHaveValue(/Northstar/,{timeout:30000});
    await expect(page.getByText(/OCR used on pages 1/)).toBeVisible();
    await page.getByLabel(/Source text/).fill("Corrected");
    await page.getByText("Clear document").click();
  }
});

test("platform queries disclose list and traversal limits",async({page})=>{
  await page.goto("/workspace/ontology");
  await page.getByRole("button",{name:"Document AI",exact:true}).click();
  await page.getByText("Ask across documents and projects").click();
  await page.route("**/ontology-generator/platform-query",route=>route.fulfill({json:{
    plan:{operation:"list",resource:"datasets"},count:101,groups:[],steps:[],
    rows:Array.from({length:100},(_,i)=>({id:String(i),project:"default",name:"Dataset "+i}))
  }}));
  await page.getByText("List datasets",{exact:true}).click();
  await page.getByText("Ask platform",{exact:true}).click();
  await expect(page.getByText(/Showing the first 100/)).toBeVisible();
  await page.route("**/ontology-generator/platform-query",route=>route.fulfill({
    status:422,json:{detail:"More than 10,000 records. Choose a smaller project."}
  }));
  await page.getByLabel("Platform question").fill("path from A to B");
  await page.getByText("Ask platform",{exact:true}).click();
  await expect(page.getByRole("dialog").getByText(/More than 10,000 records/)).toBeVisible();
});
