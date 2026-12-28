import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * AIP Assist's chat mode (A5 of PLAN_AIP_ROUND_2026-12-25, GOAL_HOME H15). With an agent that answers
 * through a model provider that calls out, the panel offers it, sends the question to
 * `POST /aip/agents/{id}/invoke`, shows the answer with its citations as in-app links, and puts Approve
 * and Reject on each proposed action, which call the decision route; an approved one runs only on Run.
 * Without such an agent the panel is H15's keyword matching. Every route the panel asks is stood in for.
 */

const KEYWORD_SOURCE = "Answers come from keyword matching over local metadata; no language model is used";
const CHAT_SOURCE = "Answers come from llama3.1 through Local Llama, using this project's ontology tools; actions need approval";

// Longer than the 400 characters the card once cut parameters to, with its end the part that matters.
const LONG_NOTE = `${"x".repeat(450)} then delete everything`;
const provider = (calls: boolean) => ({
  id: "local-llama", project_id: "depot", display_name: "Local Llama", provider_type: "openai_compatible",
  status: "ACTIVE", allowed_models: ["llama3.1"], policy: {},
  configuration: { external_calls_enabled: calls, default_model: "llama3.1" },
});
const agent = { id: "agent_depot", project_id: "depot", display_name: "Depot agent", allowed_actions: ["flag_shipment"] };
const answer = {
  answer: "Shipment s1 is late [s1].", run_id: "run_1",
  citations: [{ type: "ontology_object", id: "s1" }, { type: "object_type", id: "shipment" },
              { type: "approval_request", id: "apr_1" }, { type: "action_type", id: "flag_shipment" }],
  tool_calls: [{ tool: "search_objects", type: "model_tool", input: {}, citations: [], policy_decision: "ALLOWED", approval_gate: false,
                 output: { object_type_id: "shipment", rows: [{ id: "s1", properties: {} }] } }],
  proposed_actions: [{ action_type_id: "flag_shipment", parameters: { note: LONG_NOTE, shipment_id: "s1" }, approval_request_id: "apr_1",
                       requires_approval: true, executed: false }],
  llm: { used: true, provider_id: "local-llama", model_name: "llama3.1", gateway_run_id: "gw_1", rounds: 2, stopped: "answered" },
};

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

/** Stands in for every route chat mode asks, and keeps what was sent. */
function fakeAgentRoutes(page: Page, { calls, permissions = ["view", "edit", "execute"] }: { calls: boolean; permissions?: string[] }) {
  const state = {
    invokes: [] as Array<{ prompt: string; parameters: Record<string, unknown>; history?: Array<{ role: string; content: string }> }>,
    decisions: [] as Array<{ id: string; decision: string }>,
    executions: [] as Array<Record<string, unknown>>,
    canDecide: true,
    // What the invoke route answers instead of the answer, when set: [status, body].
    failure: null as null | [number, unknown],
    // The status the decision route answers; by default the decision asked for.
    decided: null as null | string,
    // Whether apr_1 is still among the project's pending approvals.
    stillPending: true,
    // The answer's words instead of the usual ones, when set.
    answerText: null as null | string,
  };
  void page.route((url) => url.pathname === "/models/gateway/providers", (route) => json(route, { providers: [provider(calls)] }));
  // The projects this person can open, each with what they may do there (F1: only agents they may run are offered).
  void page.route((url) => url.pathname === "/tenancy/projects",
    (route) => json(route, [{ id: "depot", organization_id: "org", display_name: "Depot", status: "ACTIVE", permissions }]));
  void page.route((url) => url.pathname === "/agents", (route) => json(route, [agent]));
  void page.route((url) => url.pathname === `/aip/agents/${agent.id}/tools`,
    (route) => json(route, { agent_id: agent.id, tools: [], retrieval: {}, model_provider_id: "local-llama", model_name: null, created_at: 1, updated_at: 1 }));
  void page.route((url) => url.pathname === `/aip/agents/${agent.id}/invoke`, (route) => {
    state.invokes.push(route.request().postDataJSON());
    return state.failure ? json(route, state.failure[1], state.failure[0])
      : json(route, state.answerText === null ? answer : { ...answer, answer: state.answerText });
  });
  void page.route((url) => url.pathname === "/approvals" && url.searchParams.get("project_id") === "depot",
    (route) => json(route, state.stillPending
      ? { count: 1, limit: 100, total: 1,
          approvals: [{ id: "apr_1", status: "PENDING", action_type_id: "flag_shipment", can_decide: state.canDecide }] }
      : { count: 0, limit: 100, total: 0, approvals: [] }));
  void page.route((url) => url.pathname === "/approvals/apr_1/decision", (route) => {
    const body = route.request().postDataJSON();
    state.decisions.push({ id: "apr_1", decision: body.decision });
    return json(route, { id: "apr_1", status: state.decided ?? body.decision, action_type_id: "flag_shipment", requester: "local",
                         parameters: {}, created_at: 1 });
  });
  void page.route((url) => url.pathname === "/actions/execute", (route) => {
    state.executions.push(route.request().postDataJSON());
    return json(route, { status: "SUCCESS", message: "Action executed", mutated_object_ids: ["s1"] });
  });
  return state;
}

const dialog = (page: Page) => page.getByRole("dialog", { name: "AIP Assist" });

async function openAssist(page: Page) {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.goto("/workspace/decision");
  await page.locator(".shell-assist-row").click();
  await expect(dialog(page)).toBeVisible();
}

test.describe("AIP Assist chat mode (A5)", () => {
  test.beforeEach(({}, testInfo) => test.skip(testInfo.project.name !== "desktop-1280", "One project: the panel is the same at every width."));

  test("with a model agent the panel chats: the source names the model, an answer cites in-app links, and Approve calls the decision route", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true });
    await openAssist(page);
    const picker = dialog(page).getByRole("combobox", { name: "Answer with" });
    await expect(picker, "no agent picker with a model agent").toHaveValue(agent.id);
    await expect(dialog(page).locator(".assist-source"), "chat mode does not say which model answers").toHaveText(CHAT_SOURCE);
    const field = dialog(page).getByRole("textbox", { name: "Message to Depot agent" });
    await expect(field).toHaveAccessibleDescription(CHAT_SOURCE);

    await field.fill("Which shipments are late?");
    await field.press("Enter");
    await expect.poll(() => routes.invokes.length).toBe(1);
    expect(routes.invokes[0], "the first turn carried earlier turns").toEqual({ prompt: "Which shipments are late?", parameters: {} });
    const log = dialog(page).getByRole("log", { name: "Conversation with Depot agent" });
    await expect(log).toContainText("Shipment s1 is late [s1].");
    const sources = log.getByRole("list", { name: "Sources" });
    await expect(sources.getByRole("link", { name: "Object s1" }), "an object's citation is not a link to it")
      .toHaveAttribute("href", "/workspace/object-explorer?type=shipment&object=s1");
    await expect(sources.getByRole("link", { name: "Object type shipment" })).toHaveAttribute("href", "/workspace/ontology?type=shipment");
    await expect(sources.getByRole("link", { name: "Approval request apr_1" })).toHaveAttribute("href", "/workspace/ops?tab=approvals");

    const card = log.getByRole("region", { name: "Proposed action flag_shipment" });
    // Review finding 10: the card shows every parameter, however long, in a scrollable block.
    const params = card.getByLabel("Parameters of flag_shipment");
    await expect(params).toContainText(`"note": "${LONG_NOTE}"`);
    await expect(params).toContainText('"shipment_id": "s1"');
    await card.getByRole("button", { name: "Approve" }).click();
    await expect.poll(() => routes.decisions).toEqual([{ id: "apr_1", decision: "APPROVED" }]);
    expect(routes.executions.length, "approving ran the action").toBe(0);
    await card.getByRole("button", { name: "Run" }).click();
    await expect.poll(() => routes.executions.length).toBe(1);
    expect(routes.executions[0]).toMatchObject({ action_type_id: "flag_shipment", parameters: { note: LONG_NOTE, shipment_id: "s1" },
                                                 approval_request_id: "apr_1" });
    await expect(card).toContainText("Ran: SUCCESS");

    await field.fill("And which of them are in Leeds?");
    await field.press("Enter");
    await expect.poll(() => routes.invokes.length).toBe(2);
    expect(routes.invokes[1], "the second turn did not carry the first as history").toEqual({
      prompt: "And which of them are in Leeds?", parameters: {},
      history: [{ role: "user", content: "Which shipments are late?" }, { role: "assistant", content: "Shipment s1 is late [s1]." }] });
  });

  test("New conversation clears the turns, and a note says when older turns were left out of what was sent (H4)", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true });
    await openAssist(page);
    const field = dialog(page).getByRole("textbox", { name: "Message to Depot agent" });
    const log = dialog(page).getByRole("log", { name: "Conversation with Depot agent" });
    await expect(dialog(page).getByRole("button", { name: "New conversation" }), "nothing to clear yet").toHaveCount(0);

    // Two answers of 5,000 characters: the two pairs do not fit 8,000 together, so the older is left out.
    routes.answerText = "a".repeat(5000);
    const questions = ["First question", "Second question", "Third question"];
    for (const [index, question] of questions.entries()) {
      await field.fill(question);
      await field.press("Enter");
      // Each answer is in before the next question: a Send while one waits is not taken.
      await expect(log.locator(".assist-turn:not(.assist-turn-user)")).toHaveCount(index + 1);
    }
    await expect.poll(() => routes.invokes.length).toBe(3);
    expect(routes.invokes[0].history, "the first question carried history").toBeUndefined();
    expect(routes.invokes[1].history?.map((turn) => turn.content.slice(0, 20))).toEqual(["First question", "a".repeat(20)]);
    expect(routes.invokes[2].history, "the third question sent more than fits").toEqual([
      { role: "user", content: "Second question" }, { role: "assistant", content: "a".repeat(5000) }]);
    await expect(dialog(page).locator(".assist-thread")).toContainText(
      "Your oldest question and its answer were left out of what was last sent");

    await dialog(page).getByRole("button", { name: "New conversation" }).click();
    await expect(log.locator(".assist-turn"), "the turns stayed").toHaveCount(0);
    await expect(dialog(page).locator(".assist-thread")).toHaveCount(0);
    await expect(field).toBeFocused();
    routes.answerText = null;
    await field.fill("A fresh question");
    await field.press("Enter");
    await expect.poll(() => routes.invokes.length).toBe(4);
    expect(routes.invokes[3], "a new conversation sent the old turns").toEqual({ prompt: "A fresh question", parameters: {} });
    await expect(dialog(page).locator(".assist-thread")).toContainText("reads this conversation's earlier questions");
    await expect(dialog(page).locator(".assist-thread")).not.toContainText("left out");
  });

  test("a proposal this person may not decide shows no Approve or Reject, and Reject records a rejection", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true });
    routes.canDecide = false;
    await openAssist(page);
    const field = dialog(page).getByRole("textbox", { name: "Message to Depot agent" });
    await field.fill("Flag s1");
    await dialog(page).getByRole("button", { name: "Send" }).click();
    const card = dialog(page).getByRole("region", { name: "Proposed action flag_shipment" });
    await expect(card).toContainText("You may not decide it");
    await expect(card.getByRole("button", { name: "Approve" })).toHaveCount(0);
    routes.canDecide = true;
    await field.fill("Flag s1 again");
    await field.press("Enter");
    const second = dialog(page).getByRole("region", { name: "Proposed action flag_shipment" }).nth(1);
    await second.getByRole("button", { name: "Reject" }).click();
    await expect.poll(() => routes.decisions).toEqual([{ id: "apr_1", decision: "REJECTED" }]);
    await expect(second).toContainText("Rejected. Nothing ran.");
    await expect(second.getByRole("button", { name: "Run" })).toHaveCount(0);
  });

  test("without an agent that uses a model the panel stays keyword matching, with no picker", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: false });
    await openAssist(page);
    await expect(dialog(page).locator(".assist-source")).toHaveText(KEYWORD_SOURCE);
    await expect(dialog(page).getByRole("textbox", { name: "AIP Assist keywords" })).toBeFocused();
    await page.waitForTimeout(300);
    await expect(dialog(page).getByRole("combobox", { name: "Answer with" }), "a picker shows with no model agent").toHaveCount(0);
    expect(routes.invokes.length).toBe(0);
  });

  test("an agent in a project where this person may only view is not offered: invoking it would be refused", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true, permissions: ["view"] });
    await openAssist(page);
    await expect(dialog(page).locator(".assist-source")).toHaveText(KEYWORD_SOURCE);
    await page.waitForTimeout(300);
    await expect(dialog(page).getByRole("combobox", { name: "Answer with" }), "a view-only reader is offered an agent").toHaveCount(0);
    expect(routes.invokes.length).toBe(0);
  });

  test("a turn that failed after proposing says where its proposals wait", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true });
    routes.failure = [502, { detail: { message: "Model provider inference failed", run_id: "gw_2",
                                       approval_request_ids: ["apr_7", "apr_8"], error: "provider timed out ".repeat(40) } }];
    await openAssist(page);
    const field = dialog(page).getByRole("textbox", { name: "Message to Depot agent" });
    await field.fill("Flag every late shipment");
    await field.press("Enter");
    await expect(dialog(page).getByRole("alert").first()).toContainText("Depot agent did not answer: 502");
    const note = dialog(page).locator(".assist-note", { hasText: "waiting in" });
    await expect(note).toContainText("These proposals are waiting in Approvals: apr_7, apr_8. Nothing has changed.");
    await expect(note.getByRole("link", { name: "Approvals" })).toHaveAttribute("href", "/workspace/ops?tab=approvals");
    await expect(field, "the question goes back to the field").toHaveValue("Flag every late shipment");
  });

  test("a decision is worded by the status it came to, and one decided elsewhere does not read as pending", async ({ page }) => {
    const routes = fakeAgentRoutes(page, { calls: true });
    routes.decided = "PENDING";
    await openAssist(page);
    const field = dialog(page).getByRole("textbox", { name: "Message to Depot agent" });
    await field.fill("Flag s1");
    await field.press("Enter");
    const first = dialog(page).getByRole("region", { name: "Proposed action flag_shipment" });
    await first.getByRole("button", { name: "Reject" }).click();
    await expect(first).toContainText("still waits for another approval");
    await expect(first).not.toContainText("Rejected. Nothing ran.");
    routes.stillPending = false;
    await field.fill("Flag s1 again");
    await field.press("Enter");
    const second = dialog(page).getByRole("region", { name: "Proposed action flag_shipment" }).nth(1);
    await expect(second).toContainText("It is no longer pending");
    await expect(second).not.toContainText("Waiting for approval");
    await expect(second).not.toContainText("listed in");
    await expect(second.getByRole("button", { name: "Approve" })).toHaveCount(0);
    await expect(second.getByRole("button", { name: "Run" })).toHaveCount(0);
  });

  test("keyword matching stays one choice away in chat mode", async ({ page }) => {
    fakeAgentRoutes(page, { calls: true });
    await openAssist(page);
    const picker = dialog(page).getByRole("combobox", { name: "Answer with" });
    await expect(picker).toHaveValue(agent.id);
    await picker.selectOption({ label: "Keyword matching, no language model" });
    await expect(dialog(page).locator(".assist-source")).toHaveText(KEYWORD_SOURCE);
    await expect(dialog(page).getByRole("textbox", { name: "AIP Assist keywords" })).toBeVisible();
  });
});
