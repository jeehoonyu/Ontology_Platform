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
