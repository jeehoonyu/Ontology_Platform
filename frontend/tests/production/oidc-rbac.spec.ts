import { expect, test, type Page } from "@playwright/test";

const adminPassword = process.env.PILOT_ADMIN_PASSWORD;
const viewerPassword = process.env.PILOT_VIEWER_PASSWORD;
const productionBaseUrl = process.env.PRODUCTION_BASE_URL || "http://localhost:18000";

async function waitForReadiness() {
  await expect.poll(async () => {
    try {
      return (await fetch(`${productionBaseUrl}/health/ready`)).status;
    } catch {
      return 0;
    }
  }, { timeout: 60_000, intervals: [500, 1000, 2000] }).toBe(200);
}

async function signIn(page: Page, username: string, password: string) {
  await page.goto(`/auth/login?next=${encodeURIComponent("/workspace/command-center")}`);
  await page.locator("#username").fill(username);
  await page.locator("#password").fill(password);
  await page.locator("#kc-login").click();
  await expect(page).toHaveURL(/localhost:18000\/workspace\/command-center/);
  await expect(page.locator(".app-shell")).toBeVisible();
}

test("real OIDC login and backend RBAC enforcement", async ({ page, browser }) => {
  test.skip(!adminPassword || !viewerPassword, "Rehearsal account passwords are required.");
  await waitForReadiness();

  await signIn(page, "pilot-admin", adminPassword as string);
  const adminSession = await page.evaluate(async () => (await fetch("/auth/session")).json());
  expect(adminSession.authenticated).toBe(true);
  expect(adminSession.roles).toContain("administrator");
  expect(adminSession.organization_id).toBe("pilot");
  expect(adminSession.project_ids).toContain("default");

  const adminMutation = await page.evaluate(async () => {
    const response = await fetch("/artifacts", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        artifact_type: "workshop",
        display_name: "OIDC rehearsal workshop",
        state: { widgets: [{ id: "risk", type: "metric" }] },
        layout: {}
      })
    });
    return { status: response.status, body: await response.json() };
  });
  expect(adminMutation.status).toBe(201);

  const onboarding = await page.evaluate(async (suffix) => {
    const request = async (path: string, method = "GET", body?: unknown) => {
      const response = await fetch(path, {
        method,
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined
      });
      const payload = await response.json();
      return { status: response.status, body: payload };
    };
    const jobId = `pilot-import-${suffix}`;
    const datasetId = `pilot-assets-${suffix}`;
    const draftId = `pilot-assets-draft-${suffix}`;
    const objectTypeId = `pilot_asset_${suffix}`;
    const created = await request("/imports/csv", "POST", {
      id: jobId,
      project_id: "default",
      filename: "organization-assets.csv",
      display_name: "Organization Assets",
      content: `asset_id,name,status,latitude,longitude\norg-asset-1-${suffix},Main Pump,DEGRADED,37.79,-122.40\norg-asset-2-${suffix},Backup Pump,RUNNING,37.78,-122.41\n`
    });
    const validated = await request(`/imports/jobs/${jobId}/validate`, "POST", { template: "asset" });
    const generated = await request(`/imports/jobs/${jobId}/generate-ontology-draft`, "POST", {
      draft_id: draftId,
      object_type_id: objectTypeId,
      promote_dataset_id: datasetId,
      include_actions: true,
      create_pipeline_graph: true
    });
    const draftValidation = await request(`/ontology-generator/drafts/${draftId}/validate`, "POST");
    const applied = await request(`/ontology-generator/drafts/${draftId}/apply`, "POST", {});
    const changeSet = applied.status === 200
      ? await request("/ontology/change-sets", "POST", {
          project_id: "default",
          title: `Publish imported asset ontology ${suffix}`,
          description: "Production OIDC rehearsal ontology release.",
          capture_current: true,
          changes: []
        })
      : { status: 0, body: {} };
    const changeSetValidation = changeSet.status === 201
      ? await request(`/ontology/change-sets/${changeSet.body.id}/validate`, "POST")
      : { status: 0, body: {} };
    const changeSetDecision = changeSetValidation.status === 200
      ? await request(`/ontology/change-sets/${changeSet.body.id}/decision`, "POST", { approve: true })
      : { status: 0, body: {} };
    const ontologyPublication = changeSetDecision.status === 200
      ? await request(`/ontology/change-sets/${changeSet.body.id}/publish`, "POST", { environment: "production" })
      : { status: 0, body: {} };
    const delivered = ontologyPublication.status === 200
      ? await request(`/pipeline-builder/graphs/${applied.body.pipeline_graph_id}/deliver`, "POST", {})
      : { status: 0, body: {} };
    const objects = await request(`/objects/${objectTypeId}`);
    const detail = await request(`/imports/jobs/${jobId}`);
    const outsideProject = await request("/imports/csv", "POST", {
      project_id: "outside-project",
      content: "asset_id,name\nforbidden,Forbidden Asset\n"
    });
    const outsidePipeline = await request("/pipeline-builder/graphs", "POST", {
      project_id: "outside-project",
      display_name: "Forbidden pipeline",
      nodes: [],
      edges: []
    });
    return {
      created, validated, generated, draftValidation, applied, changeSet, changeSetValidation,
      changeSetDecision, ontologyPublication, delivered, objects, detail, outsideProject, outsidePipeline
    };
  }, adminMutation.body.id.replace(/[^a-zA-Z0-9]/g, "").slice(-12));
  expect(onboarding.created.status).toBe(201);
  expect(onboarding.created.body.project_id).toBe("default");
  expect(onboarding.validated.body.validation.status).toBe("READY");
  expect(onboarding.generated.status).toBe(200);
  expect(onboarding.generated.body.draft.draft.__project_id).toBe("default");
  expect(["PASS", "WARN"]).toContain(onboarding.draftValidation.body.status);
  expect(onboarding.applied.status).toBe(200);
  expect(onboarding.changeSet.status, JSON.stringify(onboarding.changeSet.body)).toBe(201);
  expect(onboarding.changeSetValidation.status, JSON.stringify(onboarding.changeSetValidation.body)).toBe(200);
  expect(onboarding.changeSetValidation.body.status, JSON.stringify(onboarding.changeSetValidation.body)).toBe("VALIDATED");
  expect(onboarding.changeSetDecision.status, JSON.stringify(onboarding.changeSetDecision.body)).toBe(200);
  expect(onboarding.ontologyPublication.status, JSON.stringify(onboarding.ontologyPublication.body)).toBe(200);
  expect(onboarding.delivered.status, JSON.stringify(onboarding.delivered.body)).toBe(200);
  expect(onboarding.objects.body).toHaveLength(2);
  expect(onboarding.detail.body.project_id).toBe("default");
  expect(onboarding.outsideProject.status).toBe(403);
  expect(onboarding.outsideProject.body.detail.project_id).toBe("outside-project");
  expect(onboarding.outsidePipeline.status).toBe(403);
  expect(onboarding.outsidePipeline.body.detail.project_id).toBe("outside-project");

  const workshopBoundary = await page.evaluate(async (suffix) => {
    const request = async (path: string, method = "GET", body?: unknown) => {
      const response = await fetch(path, {
        method,
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined
      });
      return { status: response.status, body: await response.json() };
    };
    const workshopId = `pilot-workshop-${suffix}`;
    const created = await request("/apps/workshop", "POST", {
      id: workshopId,
      project_id: "default",
      display_name: "Pilot reliability console",
      variables: { headline: { definition_type: "static", value: "Operational" } },
      widgets: [{ type: "metric", title: "State", variable: "headline" }]
    });
    const rendered = await request(`/apps/workshop/${workshopId}/render-live`, "POST", { state: {} });
    const published = await request(`/apps/workshop/${workshopId}/publish`, "POST", { actor: "spoofed", note: "OIDC acceptance" });
    const outside = await request("/apps/workshop", "POST", {
      project_id: "outside-project",
      display_name: "Forbidden Workshop"
    });
    return { workshopId, created, rendered, published, outside };
  }, adminMutation.body.id.replace(/[^a-zA-Z0-9]/g, "").slice(-12));
  expect(workshopBoundary.created.status).toBe(200);
  expect(workshopBoundary.created.body.project_id).toBe("default");
  expect(workshopBoundary.rendered.status).toBe(200);
  expect(workshopBoundary.rendered.body.widgets[0].value).toBe("Operational");
  expect(workshopBoundary.published.status).toBe(200);
  expect(workshopBoundary.outside.status).toBe(403);
  expect(workshopBoundary.outside.body.detail.project_id).toBe("outside-project");

  const automationBoundary = await page.evaluate(async (suffix) => {
    const request = async (path: string, method = "GET", body?: unknown) => {
      const response = await fetch(path, {
        method,
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined
      });
      return { status: response.status, body: await response.json() };
    };
    const actionId = `pilot-action-${suffix}`;
    const logicId = `pilot-logic-${suffix}`;
    const agentId = `pilot-agent-${suffix}`;
    const modelEndpointId = `pilot-model-${suffix}`;
    const evalSuiteId = `pilot-eval-${suffix}`;
    const action = await request("/action-types", "POST", {
      id: actionId, project_id: "default", display_name: "Pilot governed action", description: null,
      parameters: {}, rules: { requires_approval: true, object_mutations: [] }
    });
    const logic = await request("/logic-functions", "POST", {
      id: logicId, project_id: "default", display_name: "Pilot governed logic", description: null,
      blocks: [{ type: "propose_action", action_type_id: actionId, parameters: {} }]
    });
    const logicRun = await request(`/logic-functions/${logicId}/run`, "POST", { inputs: {}, actor: "spoofed" });
    const modelEndpoint = await request("/model-endpoints", "POST", {
      id: modelEndpointId, project_id: "default", display_name: "Pilot model", description: null,
      provider: "local", model_name: "deterministic-pilot"
    });
    const agent = await request("/agents", "POST", {
      id: agentId, project_id: "default", display_name: "Pilot governed agent", description: null,
      allowed_object_types: [], allowed_actions: [actionId], model_endpoint_id: modelEndpointId, approval_required: true
    });
    const tools = await request(`/aip/agents/${agentId}/tools`, "PUT", {
      retrieval: {}, tools: [{ name: "propose", type: "action", action_type_id: actionId, always: true }]
    });
    const job = await request(`/aip/agents/${agentId}/invoke/async`, "POST", {
      prompt: "propose", parameters: {}, idempotency_key: `pilot-agent-job-${suffix}`
    });
    const evalSuite = await request("/eval-suites", "POST", {
      id: evalSuiteId, project_id: "default", display_name: "Pilot eval", description: null,
      target_agent_id: agentId, cases: [{ prompt: "propose" }], criteria: {}
    });
    const evalRun = await request(`/eval-suites/${evalSuiteId}/run`, "POST");
    const aipGrade = await request("/aip/evals/grade-one", "POST", {
      project_id: "default", grader: "exact_match", expected: "ready", actual: "ready"
    });
    const outsideAction = await request("/action-types", "POST", {
      id: `outside-action-${suffix}`, project_id: "outside-project", display_name: "Forbidden", description: null,
      parameters: {}, rules: {}
    });
    const outsideLogic = await request("/logic-functions", "POST", {
      id: `outside-logic-${suffix}`, project_id: "outside-project", display_name: "Forbidden", description: null,
      blocks: []
    });
    const outsideAgent = await request("/agents", "POST", {
      id: `outside-agent-${suffix}`, project_id: "outside-project", display_name: "Forbidden", description: null
    });
    const outsideModel = await request("/model-endpoints", "POST", {
      id: `outside-model-${suffix}`, project_id: "outside-project", display_name: "Forbidden", description: null,
      provider: "local", model_name: "forbidden"
    });
    const outsideEval = await request("/eval-suites", "POST", {
      id: `outside-eval-${suffix}`, project_id: "outside-project", display_name: "Forbidden", description: null,
      target_agent_id: agentId
    });
    return { actionId, logicId, agentId, modelEndpointId, evalSuiteId, action, logic, logicRun, modelEndpoint, agent, tools, job, evalSuite, evalRun, aipGrade, outsideAction, outsideLogic, outsideAgent, outsideModel, outsideEval };
  }, adminMutation.body.id.replace(/[^a-zA-Z0-9]/g, "").slice(-12));
  expect(automationBoundary.action.status).toBe(200);
  expect(automationBoundary.action.body.project_id).toBe("default");
  expect(automationBoundary.logic.status).toBe(200);
  expect(automationBoundary.logicRun.body.status).toBe("ACTION_PROPOSED");
  expect(automationBoundary.modelEndpoint.status).toBe(200);
  expect(automationBoundary.modelEndpoint.body.project_id).toBe("default");
  expect(automationBoundary.agent.status).toBe(200);
  expect(automationBoundary.tools.status).toBe(200);
  expect(automationBoundary.job.status).toBe(202);
  expect(automationBoundary.job.body.project_id).toBe("default");
  expect(automationBoundary.evalSuite.status).toBe(200);
  expect(automationBoundary.evalRun.body.project_id).toBe("default");
  expect(automationBoundary.aipGrade.status).toBe(200);
  expect(automationBoundary.outsideAction.status).toBe(403);
  expect(automationBoundary.outsideLogic.status).toBe(403);
  expect(automationBoundary.outsideAgent.status).toBe(403);
  expect(automationBoundary.outsideModel.status).toBe(403);
  expect(automationBoundary.outsideEval.status).toBe(403);

  const tenantBoundary = await page.evaluate(async () => {
    const response = await fetch("/tenancy/organizations", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ id: "outside", display_name: "Outside Organization" })
    });
    return { status: response.status, body: await response.json() };
  });
  expect(tenantBoundary.status).toBe(403);
  expect(tenantBoundary.body.detail).toContain("another organization");

  const loadProbe = await page.evaluate(async (artifactId) => {
    const started = performance.now();
    const responses = await Promise.all(Array.from({ length: 50 }, () => fetch(`/artifacts/${artifactId}`)));
    const bodies = await Promise.all(responses.map((response) => response.json()));
    return {
      statuses: responses.map((response) => response.status),
      nodeCounts: bodies.map((body) => body.state?.widgets?.length ?? -1),
      elapsedMs: performance.now() - started
    };
  }, adminMutation.body.id);
  expect(loadProbe.statuses).toEqual(Array(50).fill(200));
  expect(loadProbe.nodeCounts).toEqual(Array(50).fill(1));
  expect(loadProbe.elapsedMs).toBeLessThan(15_000);

  const sharedArtifact = await page.evaluate(async () => {
    const response = await fetch("/artifacts", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        artifact_type: "pipeline",
        display_name: "Cross-replica collaboration",
        state: {
          nodes: [{ id: "source", type: "input", position: { x: 80, y: 120 }, data: { label: "Source", nodeType: "input_dataset" } }],
          edges: []
        },
        layout: {}
      })
    });
    return response.json();
  }) as { id: string; lock_version: number };
  const joinedPrimary = await page.evaluate(async (artifactId) => {
    const response = await fetch(`/artifacts/${artifactId}/collaboration/join`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ client_id: "production-primary-client" })
    });
    return response.json();
  }, sharedArtifact.id) as { event_cursor: number; participant_token: string };

  const peer = await page.context().newPage();
  await peer.goto("http://localhost:18001/workspace/pipeline");
  const peerSession = await peer.evaluate(async () => (await fetch("/auth/session")).json());
  expect(peerSession.authenticated).toBe(true);
  const joinedPeer = await peer.evaluate(async (artifactId) => {
    const response = await fetch(`/artifacts/${artifactId}/collaboration/join`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ client_id: "production-peer-client" })
    });
    return response.json();
  }, sharedArtifact.id) as { participant_token: string };

  await page.evaluate(({ artifactId, cursor }) => {
    const holder = window as unknown as {
      crossReplicaEvent?: Promise<Record<string, unknown>>;
      crossReplicaSocket?: WebSocket;
    };
    holder.crossReplicaEvent = new Promise((resolve, reject) => {
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      const socket = new WebSocket(`${protocol}//${window.location.host}/artifacts/${artifactId}/collaboration/ws?after=${cursor}`);
      holder.crossReplicaSocket = socket;
      const timeout = window.setTimeout(() => {
        socket.close();
        reject(new Error("Timed out waiting for a cross-replica collaboration event"));
      }, 15_000);
      socket.onmessage = (raw) => {
        const envelope = JSON.parse(String(raw.data)) as { type: string; event?: Record<string, unknown> };
        if (envelope.type !== "event" || envelope.event?.event_type !== "artifact.commands") return;
        window.clearTimeout(timeout);
        socket.close();
        resolve(envelope.event);
      };
      socket.onerror = () => reject(new Error("Cross-replica collaboration WebSocket disconnected"));
    });
  }, { artifactId: sharedArtifact.id, cursor: joinedPrimary.event_cursor });

  const peerEdit = await peer.evaluate(async ({ artifactId, participantToken, lockVersion }) => {
    const response = await fetch(`/artifacts/${artifactId}/collaboration/commands`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        participant_token: participantToken,
        expected_lock_version: lockVersion,
        idempotency_key: "production-cross-replica-edit",
        commands: [{
          command_id: "production-add-filter",
          command: "add_node",
          payload: { node: { id: "filter", type: "transform", position: { x: 320, y: 120 }, data: { label: "Filter", nodeType: "filter" } } }
        }],
        message: "Edit through peer API"
      })
    });
    return { status: response.status, body: await response.json() };
  }, { artifactId: sharedArtifact.id, participantToken: joinedPeer.participant_token, lockVersion: sharedArtifact.lock_version });
  expect(peerEdit.status).toBe(200);
  const crossReplicaEvent = await page.evaluate(async () => {
    const holder = window as unknown as { crossReplicaEvent?: Promise<Record<string, unknown>> };
    return holder.crossReplicaEvent;
  });
  expect(crossReplicaEvent?.artifact_id).toBe(sharedArtifact.id);
  expect(crossReplicaEvent?.lock_version).toBe(2);
  const synchronized = await page.evaluate(async (artifactId) => (await fetch(`/artifacts/${artifactId}`)).json(), sharedArtifact.id);
  expect(synchronized.lock_version).toBe(2);
  expect(synchronized.state.nodes).toHaveLength(2);
  const crossReplicaReplay = await page.evaluate(async ({ artifactId, participantToken, lockVersion }) => {
    const response = await fetch(`/artifacts/${artifactId}/collaboration/commands`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        participant_token: participantToken,
        expected_lock_version: lockVersion,
        idempotency_key: "production-cross-replica-edit",
        commands: [{
          command_id: "production-add-filter",
          command: "add_node",
          payload: { node: { id: "filter", type: "transform", position: { x: 320, y: 120 }, data: { label: "Filter", nodeType: "filter" } } }
        }],
        message: "Retry peer edit through primary API"
      })
    });
    return { status: response.status, body: await response.json() };
  }, { artifactId: sharedArtifact.id, participantToken: joinedPrimary.participant_token, lockVersion: sharedArtifact.lock_version });
  expect(crossReplicaReplay.status).toBe(200);
  expect(crossReplicaReplay.body.idempotent_replay).toBe(true);
  expect(crossReplicaReplay.body.lock_version).toBe(2);

  const durableJobRequest = {
    project_id: "default",
    job_type: "report.generate",
    subject_type: "artifact",
    subject_id: sharedArtifact.id,
    payload: { format: "markdown", artifact_id: sharedArtifact.id },
    idempotency_key: `cross-replica-job-${sharedArtifact.id}`
  };
  const [primaryJob, peerJob] = await Promise.all([
    page.evaluate(async (body) => {
      const response = await fetch("/jobs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body)
      });
      return { status: response.status, body: await response.json() };
    }, durableJobRequest),
    peer.evaluate(async (body) => {
      const response = await fetch("/jobs", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body)
      });
      return { status: response.status, body: await response.json() };
    }, durableJobRequest)
  ]);
  expect(primaryJob.status).toBe(201);
  expect(peerJob.status).toBe(201);
  expect(primaryJob.body.id).toBe(peerJob.body.id);
  expect([primaryJob.body.idempotent_replay, peerJob.body.idempotent_replay].sort()).toEqual([false, true]);
  expect(primaryJob.body.idempotency_receipt_id).toBe(peerJob.body.idempotency_receipt_id);

  const changedJobRequest = await page.evaluate(async (body) => {
    const response = await fetch("/jobs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ...body, payload: { ...body.payload, format: "json" } })
    });
    return { status: response.status, body: await response.json() };
  }, durableJobRequest);
  expect(changedJobRequest.status).toBe(409);
  expect(changedJobRequest.body.detail.message).toContain("different job request");

  const chaosJob = await page.evaluate(async (artifactId) => {
    const response = await fetch("/jobs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        project_id: "default",
        job_type: "chaos.recovery",
        subject_type: "artifact",
        subject_id: artifactId,
        payload: { rehearsal: "abandoned-worker-lease" },
        max_attempts: 2,
        timeout_seconds: 300,
        idempotency_key: `chaos-recovery-${artifactId}`
      })
    });
    return { status: response.status, body: await response.json() };
  }, sharedArtifact.id);
  expect(chaosJob.status).toBe(201);

  const abandonedClaim = await peer.evaluate(async (jobId) => {
    const response = await fetch("/jobs/claim", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        worker_id: "production-abandoned-worker",
        project_id: "default",
        supported_job_types: ["chaos.recovery"],
        job_id: jobId,
        lease_seconds: 10
      })
    });
    return { status: response.status, body: await response.json() };
  }, chaosJob.body.id);
  expect(abandonedClaim.status).toBe(200);
  expect(abandonedClaim.body.job.status).toBe("RUNNING");
  const abandonedToken = abandonedClaim.body.job.lease_token as string;

  await page.waitForTimeout(10_500);
  const [primaryRecoverySummary, peerRecoverySummary] = await Promise.all([
    page.evaluate(async () => (await fetch("/jobs/summary")).json()),
    peer.evaluate(async () => (await fetch("/jobs/summary")).json())
  ]);
  expect(primaryRecoverySummary.reaped_stale_jobs + peerRecoverySummary.reaped_stale_jobs).toBe(1);
  const requeuedJob = await page.evaluate(async (jobId) => (await fetch(`/jobs/${jobId}`)).json(), chaosJob.body.id);
  expect(requeuedJob.status).toBe("QUEUED");
  expect(requeuedJob.attempt).toBe(2);
  expect(requeuedJob.events.filter((event: { event_type: string }) => event.event_type === "job.requeued")).toHaveLength(1);

  const replacementClaim = await page.evaluate(async (jobId) => {
    const response = await fetch("/jobs/claim", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        worker_id: "production-replacement-worker",
        project_id: "default",
        supported_job_types: ["chaos.recovery"],
        job_id: jobId,
        lease_seconds: 30
      })
    });
    return { status: response.status, body: await response.json() };
  }, chaosJob.body.id);
  expect(replacementClaim.status).toBe(200);
  expect(replacementClaim.body.job.attempt).toBe(2);

  const staleCompletion = await peer.evaluate(async ({ jobId, leaseToken }) => {
    const response = await fetch(`/jobs/${jobId}/complete`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ lease_token: leaseToken, result: { invalid: true } })
    });
    return { status: response.status, body: await response.json() };
  }, { jobId: chaosJob.body.id, leaseToken: abandonedToken });
  expect(staleCompletion.status).toBe(409);

  const recoveredCompletion = await page.evaluate(async ({ jobId, leaseToken }) => {
    const response = await fetch(`/jobs/${jobId}/complete`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ lease_token: leaseToken, result: { recovered: true } })
    });
    return { status: response.status, body: await response.json() };
  }, { jobId: chaosJob.body.id, leaseToken: replacementClaim.body.job.lease_token as string });
  expect(recoveredCompletion.status).toBe(200);
  expect(recoveredCompletion.body.status).toBe("SUCCEEDED");
  expect(recoveredCompletion.body.result.recovered).toBe(true);

  const recoveryEvidence = await page.evaluate(async (jobId) => {
    const [job, observation, events] = await Promise.all([
      fetch(`/jobs/${jobId}`).then((response) => response.json()),
      fetch(`/runtime/observability/jobs/${jobId}`).then((response) => response.json()),
      fetch("/ops/events?source=runtime").then((response) => response.json())
    ]);
    return { job, observation, events };
  }, chaosJob.body.id);
  expect(recoveryEvidence.job.events.filter((event: { event_type: string }) => event.event_type === "job.claimed")).toHaveLength(2);
  expect(recoveryEvidence.job.events.filter((event: { event_type: string }) => event.event_type === "job.succeeded")).toHaveLength(1);
  expect(recoveryEvidence.observation.spans.some((span: { name: string }) => span.name === "recovery")).toBe(true);
  expect(recoveryEvidence.events.some((event: { event_type: string; subject_id: string }) => event.event_type === "job.requeued" && event.subject_id === chaosJob.body.id)).toBe(true);
  await peer.close();

  const workflow = await page.evaluate(async () => {
    const json = async (path: string, method = "GET", body?: unknown) => {
      const response = await fetch(path, {
        method,
        headers: body ? { "content-type": "application/json" } : undefined,
        body: body ? JSON.stringify(body) : undefined
      });
      return { status: response.status, body: await response.json() };
    };
    await json("/project/demo/reset", "POST", { actor: "production-rehearsal" });
    const bootstrap = await json("/scenarios/asset-reliability/bootstrap", "POST", { actor: "production-rehearsal", run_pipelines: true, run_checks: true });
    const triage = await json("/scenarios/asset-reliability/run-triage", "POST", { actor: "production-rehearsal" });
    const approval = triage.body.approval as { id: string; action_type_id: string; parameters: Record<string, unknown> };
    const decision = await json(`/approvals/${approval.id}/decision`, "POST", { actor: "pilot-admin", decision: "APPROVED", reason: "production rehearsal" });
    const action = await json("/actions/execute", "POST", {
      action_type_id: approval.action_type_id,
      parameters: approval.parameters,
      idempotency_key: `production-rehearsal-${approval.id}`,
      actor: "pilot-admin",
      approval_request_id: approval.id
    });
    const report = await json("/scenarios/asset-reliability/report");
    return { bootstrap, triage, decision, action, report };
  });
  expect(workflow.bootstrap.status).toBe(200);
  expect(workflow.triage.body.status).toBe("APPROVAL_REQUIRED");
  expect(workflow.decision.body.status).toBe("APPROVED");
  expect(workflow.action.body.status).toBe("SUCCESS");
  expect(workflow.report.status).toBe(200);

  await page.goto("/workspace/graph");
  await expect(page.locator(".platform-graph-canvas .react-flow")).toBeVisible();
  await page.goto("/workspace/ontology");
  await expect(page.locator(".ontology-relationship-canvas .react-flow")).toBeVisible();

  // GOAL_HOME H8: a notification the viewer will be shown and may not acknowledge.
  const h8Stamp = Date.now();
  const h8Seed = await page.evaluate(async (stamp) => {
    const made = await fetch("/ops/runbooks", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ id: `h8_viewer_${stamp}`, project_id: "default", display_name: "H8 viewer notice",
        steps: [{ type: "create_notification", title: `H8 viewer notice ${stamp}` }] })
    });
    const ran = await fetch(`/ops/runbooks/h8_viewer_${stamp}/execute`, {
      method: "POST", headers: { "content-type": "application/json" }, body: "{}"
    });
    return [made.status, ran.status];
  }, h8Stamp);
  expect(h8Seed).toEqual([200, 200]);
  // GOAL_HOME A10: an approval the viewer will be shown and may not decide.
  const a10Seed = await page.evaluate(async (stamp) => {
    const made = await fetch("/action-types", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ id: `a10_viewer_${stamp}`, project_id: "default", display_name: "A10 viewer approval",
        parameters: {}, rules: { requires_approval: true } })
    });
    const staged = await fetch("/actions/execute", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ action_type_id: `a10_viewer_${stamp}`, parameters: {}, idempotency_key: `a10_viewer_${stamp}` })
    });
    return [made.status, (await staged.json()).status];
  }, h8Stamp);
  expect(a10Seed).toEqual([200, "REQUIRES_APPROVAL"]);
  // GOAL_HOME H13: the admin's favorite, which the viewer below must not see as theirs. Idempotent.
  const adminStar = await page.evaluate(async () => (await fetch("/ui-state/favorites", {
    method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ kind: "app", id: "graph", starred: true }) })).status);
  expect(adminStar).toBe(200);
  // GOAL_HOME H15: a dataset the viewer below finds through AIP Assist.
  const assistProbe = await page.evaluate(async (stamp) => (await fetch("/data-assets", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ id: `h15_viewer_${stamp}`, project_id: "default", display_name: `H15 assist probe ${stamp}`, kind: "dataset", asset_schema: {}, records: [] })
  })).status, h8Stamp);
  expect(assistProbe).toBe(200);

  await page.evaluate(async () => fetch("/auth/logout", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ all_sessions: false })
  }));
  await page.context().clearCookies();

  await signIn(page, "pilot-viewer", viewerPassword as string);
  const viewerSession = await page.evaluate(async () => (await fetch("/auth/session")).json());
  expect(viewerSession.roles).toContain("viewer");
  expect(viewerSession.permissions).toEqual(["view"]);
  expect(viewerSession.project_ids).toContain("default");

  const viewerAccess = await page.evaluate(async ({ graphId, workshopId, actionId, logicId, agentId, evalSuiteId }) => {
    const read = await fetch("/artifacts");
    const edit = await fetch("/artifacts", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ artifact_type: "workshop", display_name: "Forbidden", state: { widgets: [] } })
    });
    const importAttempt = await fetch("/imports/csv", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ project_id: "default", content: "asset_id,name\nforbidden,Forbidden\n" })
    });
    const graphRead = await fetch(`/pipeline-builder/graphs/${graphId}`);
    const graphPreview = await fetch(`/pipeline-builder/graphs/${graphId}/preview`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{}"
    });
    const workshopRead = await fetch(`/apps/workshop/${workshopId}`);
    const workshopEvent = await fetch(`/apps/workshop/${workshopId}/event`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ state: {}, events: [] })
    });
    const workshopPublish = await fetch(`/apps/workshop/${workshopId}/publish`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{}"
    });
    const actionList = await fetch("/action-types");
    const actionExecute = await fetch("/actions/execute", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ action_type_id: actionId, parameters: {}, idempotency_key: "viewer-forbidden", actor: "viewer" })
    });
    const logicRun = await fetch(`/logic-functions/${logicId}/run`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ inputs: {} })
    });
    const agentInvoke = await fetch(`/aip/agents/${agentId}/invoke`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ prompt: "run", parameters: {} })
    });
    const modelList = await fetch("/model-endpoints");
    const evalList = await fetch("/eval-suites");
    const evalRun = await fetch(`/eval-suites/${evalSuiteId}/run`, { method: "POST" });
    const aipGrade = await fetch("/aip/evals/grade-one", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ project_id: "default", grader: "not_null", actual: "value" })
    });
    const scenarioTriage = await fetch("/scenarios/asset-reliability/run-triage", {
      method: "POST", headers: { "content-type": "application/json" }, body: "{}"
    });
    const scenarioReport = await fetch("/scenarios/asset-reliability/report");
    return {
      read: read.status,
      edit: edit.status,
      detail: await edit.json(),
      importStatus: importAttempt.status,
      graphReadStatus: graphRead.status,
      graphPreviewStatus: graphPreview.status,
      workshopReadStatus: workshopRead.status,
      workshopEventStatus: workshopEvent.status,
      workshopPublishStatus: workshopPublish.status,
      actionListStatus: actionList.status,
      actionExecuteStatus: actionExecute.status,
      logicRunStatus: logicRun.status,
      agentInvokeStatus: agentInvoke.status,
      modelListStatus: modelList.status,
      evalListStatus: evalList.status,
      evalRunStatus: evalRun.status,
      aipGradeStatus: aipGrade.status,
      scenarioTriageStatus: scenarioTriage.status,
      scenarioReportStatus: scenarioReport.status
    };
  }, {
    graphId: onboarding.applied.body.pipeline_graph_id,
    workshopId: workshopBoundary.workshopId,
    actionId: automationBoundary.actionId,
    logicId: automationBoundary.logicId,
    agentId: automationBoundary.agentId,
    evalSuiteId: automationBoundary.evalSuiteId
  });
  expect(viewerAccess.read).toBe(200);
  expect(viewerAccess.edit).toBe(403);
  expect(viewerAccess.importStatus).toBe(403);
  expect(viewerAccess.graphReadStatus).toBe(200);
  expect(viewerAccess.graphPreviewStatus).toBe(403);
  expect(viewerAccess.workshopReadStatus).toBe(200);
  expect(viewerAccess.workshopEventStatus).toBe(403);
  expect(viewerAccess.workshopPublishStatus).toBe(403);
  expect(viewerAccess.actionListStatus).toBe(200);
  expect(viewerAccess.actionExecuteStatus).toBe(403);
  expect(viewerAccess.logicRunStatus).toBe(403);
  expect(viewerAccess.agentInvokeStatus).toBe(403);
  expect(viewerAccess.modelListStatus).toBe(200);
  expect(viewerAccess.evalListStatus).toBe(200);
  expect(viewerAccess.evalRunStatus).toBe(403);
  expect(viewerAccess.aipGradeStatus).toBe(403);
  expect(viewerAccess.scenarioTriageStatus).toBe(403);
  expect(viewerAccess.scenarioReportStatus).toBe(403);
  expect(viewerAccess.detail.detail).toContain("Permission 'edit' is required");

  // GOAL_HOME H8: the viewer's Notifications row counts, and its popover shows the notification
  // with Acknowledge disabled and the reason given; the server refuses the acknowledge as well.
  await page.goto("/workspace/decision");
  const notifications = page.locator(".sidebar").getByRole("button", { name: /^Notifications, \d[\d,]* unacknowledged$/ });
  await expect(notifications).toBeVisible();
  await notifications.click();
  const viewerNotice = page.getByRole("group", { name: "Notifications", exact: true }).locator("li").filter({ hasText: `H8 viewer notice ${h8Stamp}` });
  const viewerAcknowledge = viewerNotice.getByRole("button", { name: "Acknowledge" });
  await expect(viewerAcknowledge).toBeDisabled();
  await expect(viewerAcknowledge).toHaveAccessibleDescription("You can read these notifications, but acknowledging one needs edit permission in its project.");
  const viewerAck = await page.evaluate(async (stamp) => {
    const inbox = await (await fetch("/ops/inbox?unacknowledged=true&limit=500")).json();
    const notice = inbox.notifications.find((row: { title: string }) => row.title === `H8 viewer notice ${stamp}`);
    return (await fetch(`/ops/inbox/${notice.id}/ack`, { method: "POST" })).status;
  }, h8Stamp);
  expect(viewerAck).toBe(403);

  // GOAL_HOME A10: the viewer's Approvals tab lists the approval with Approve and Reject disabled and
  // the reason given; the server refuses the decision as well, and Pending approvals keeps its count.
  await page.goto("/workspace/ops?tab=approvals");
  const pendingBefore = await page.locator(".ops-metrics .metric-card").filter({ hasText: "Pending approvals" }).locator("strong").textContent();
  const viewerApproval = page.getByRole("group", { name: "Open approvals" }).locator("article").filter({ hasText: `a10_viewer_${h8Stamp}` });
  for (const name of ["Approve", "Reject"]) {
    await expect(viewerApproval.getByRole("button", { name })).toBeDisabled();
    await expect(viewerApproval.getByRole("button", { name })).toHaveAccessibleDescription("Approving or rejecting needs the approve permission, both for your role and in the approval's project.");
  }
  const viewerDecision = await page.evaluate(async (stamp) => {
    const listed = await (await fetch("/approvals?status=PENDING&limit=500")).json();
    const approval = listed.approvals.find((row: { action_type_id: string }) => row.action_type_id === `a10_viewer_${stamp}`);
    return (await fetch(`/approvals/${approval.id}/decision`, { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ actor: "viewer", decision: "APPROVED" }) })).status;
  }, h8Stamp);
  expect(viewerDecision).toBe(403);
  await page.reload();
  await expect(page.locator(".ops-metrics .metric-card").filter({ hasText: "Pending approvals" }).locator("strong")).toHaveText(pendingBefore || "");

  // GOAL_HOME H12: the viewer's walkthrough offers no step the server would refuse: each Run is
  // disabled with the gate that refuses it, and the server refuses triage as well.
  await page.setViewportSize({ width: 1920, height: 1080 });
  await page.goto("/workspace/ops");
  await page.locator(".shell-walkthrough-row").click();
  const walkthrough = page.getByRole("complementary", { name: "Walkthrough" });
  await expect(walkthrough.getByRole("list", { name: "Steps" }).locator("li")).toHaveCount(8);
  for (const [name, reason] of [["Run Start with sample data", "Needs the edit permission."],
                                ["Run Run reliability triage", "Needs the execute permission."],
                                ["Run Export proof report", "Needs the export permission."]]) {
    await expect(walkthrough.getByRole("button", { name })).toBeDisabled();
    await expect(walkthrough.getByRole("button", { name })).toHaveAccessibleDescription(reason);
  }
  const viewerTriage = await page.evaluate(async () => (await fetch("/scenarios/asset-reliability/run-triage", {
    method: "POST", headers: { "content-type": "application/json" }, body: "{}" })).status);
  expect(viewerTriage).toBe(403);

  // GOAL_HOME H13: a viewer may star (decision FI); the server keeps it for them, so a second browser
  // of theirs sees it, and the admin's favorite is not theirs. Unstarred first, so a run cut short
  // before leaves nothing to trip on.
  const putMap = (starred: boolean) => page.evaluate(async (on) => (await fetch("/ui-state/favorites", {
    method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ kind: "app", id: "map", starred: on }) })).status, starred);
  expect(await putMap(false)).toBe(200);
  await page.goto("/workspace/decision");
  await page.locator(".sidebar").getByRole("button", { name: "Applications", exact: true }).click();
  const applications = page.getByRole("dialog", { name: "Applications" });
  await applications.getByRole("option", { name: "Operational Map" }).click();
  await applications.getByRole("button", { name: "Favorite" }).click();
  await expect(applications.locator(".favorite-star [role=status]")).toHaveText("Operational Map is pinned to the sidebar and Home.");
  await page.keyboard.press("Escape");
  const viewerSection = page.locator(".shell-section .shell-item");
  await expect(viewerSection.filter({ hasText: "Operational Map" })).toHaveCount(1);
  await expect(viewerSection.filter({ hasText: "Platform Graph" }), "the viewer's section shows the admin's favorite").toHaveCount(0);
  const second = await browser.newContext({ baseURL: productionBaseUrl, viewport: { width: 1920, height: 1080 } });
  try {
    const other = await second.newPage();
    await signIn(other, "pilot-viewer", viewerPassword as string);
    await other.goto("/workspace/decision");
    await expect(other.locator(".shell-section .shell-item").filter({ hasText: "Operational Map" }),
      "a second browser of the viewer does not see their favorite").toHaveCount(1);
    await other.locator(".sidebar").getByRole("button", { name: "Applications", exact: true }).click();
    const otherApplications = other.getByRole("dialog", { name: "Applications" });
    await otherApplications.getByRole("option", { name: "Operational Map" }).click();
    await otherApplications.getByRole("button", { name: "Favorite" }).click();
    await expect(otherApplications.locator(".favorite-star [role=status]")).toHaveText("Operational Map is no longer pinned.");
  } finally {
    await second.close();
  }
  await page.reload();
  // The whole section, which only the answer completes: an absence alone would hold before it lands.
  await expect(page.locator(".shell-section .shell-item"), "an unstar in the viewer's second browser did not reach this one on reload")
    .toHaveText(["Decision Intelligence", "Pipeline Builder", "Object Explorer", "Operational Control"]);
  expect(await putMap(false)).toBe(200);

  // GOAL_HOME H15: AIP Assist says where its answers come from, and a viewer finds the probe through it,
  // a link to the place search names for it.
  await page.goto("/workspace/decision");
  await page.locator(".shell-assist-row").click();
  const assist = page.getByRole("dialog", { name: "AIP Assist" });
  await expect(assist.locator(".assist-source")).toHaveText("Answers come from keyword matching over local metadata; no language model is used");
  await assist.getByRole("textbox", { name: "AIP Assist keywords" }).fill(`Where is the H15 assist probe ${h8Stamp}?`);
  await assist.getByRole("textbox", { name: "AIP Assist keywords" }).press("Enter");
  const probeLink = assist.getByRole("link").filter({ hasText: `H15 assist probe ${h8Stamp}` });
  await expect(probeLink).toHaveCount(1);
  const probeHref = await page.evaluate(async (stamp) => {
    const found = await (await fetch(`/search?q=${encodeURIComponent(`h15 assist probe ${stamp}`)}&kind=dataset`)).json();
    return found.results.find((entry: { id: string }) => entry.id === `h15_viewer_${stamp}`)?.app_url;
  }, h8Stamp);
  await expect(probeLink).toHaveAttribute("href", probeHref);
  await probeLink.click();
  await expect(page).toHaveURL(new RegExp(`dataset=h15_viewer_${h8Stamp}$`));
});
