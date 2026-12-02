import { test, expect } from "@playwright/test";
import { readFileSync, mkdirSync } from "node:fs";
import path from "node:path";
import { authFile, outputDirectory, baseURL } from "../playwright.config.js";

const screenshotDirectory = path.join(outputDirectory, "screenshots");
mkdirSync(screenshotDirectory, { recursive: true });

test.beforeEach(async ({ page }) => {
  const auth = JSON.parse(readFileSync(authFile, "utf8"));
  await page.addInitScript((token) => {
    if (!localStorage.getItem("aoce-playwright-auth-seeded")) {
      sessionStorage.setItem("airport-access-token", token);
      localStorage.setItem("aoce-playwright-auth-seeded", "true");
    }
  }, auth.token);
});

async function mockAuthenticatedUIEndpoints(page) {
  await page.route("**/auth/me", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        user_id: "USR-SYNTHETIC-UI",
        username: "synthetic-ui",
        role: "admin",
      }),
    });
  });
  await page.route("**/api/decisions/queue*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        counters: {},
        cases: { items: [], total: 0 },
        history_runs: { items: [], total: 0 },
        latest_analysis: null,
      }),
    });
  });
}

test("renders login, rejects an incorrect password, and protects routes", async ({ browser }) => {
  const context = await browser.newContext({ baseURL });
  const page = await context.newPage();
  await page.goto("/login");
  await expect(page.getByRole("heading", { name: "Sign In" })).toBeVisible();
  await page.getByLabel("Username").fill(process.env.AOCE_ACCEPTANCE_ADMIN_USERNAME || "admin");
  await page.getByLabel("Password").fill("intentionally-incorrect-password");
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(page.getByRole("alert")).toContainText("Invalid username or password");
  await page.goto("/action-proposals");
  await expect(page).toHaveURL(/\/login$/);
  await context.close();
});

test("authenticated dashboard navigation and session survive refresh; logout works", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Live Operations Overview")).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "dashboard.png"),
    fullPage: true,
  });

  await page.reload();
  await expect(page.getByText("Live Operations Overview")).toBeVisible();
  await page.getByRole("link", { name: "Flights", exact: true }).click();
  await expect(page).toHaveURL(/\/flights$/);
  await page.getByRole("link", { name: "AI Decisions", exact: true }).click();
  await expect(page.getByRole("heading", { name: "AI Decisions" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Start Airport Workflow" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision Management Queue" })).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "ai-decisions.png"),
    fullPage: true,
  });

  await page.getByRole("link", { name: "Action Proposals", exact: true }).click();
  await expect(page).toHaveURL(/\/action-proposals$/);
  await page.getByRole("link", { name: "Resource Management", exact: true }).click();
  await expect(page).toHaveURL(/\/resource-management$/);
  await expect(page.getByText("Configured resource capacity")).toBeVisible();
  await page.getByLabel("Search airport by code, name, or city").fill("JFK");
  await page.getByRole("button", { name: "Search airports" }).click();
  await page.getByRole("button", { name: /JFK/ }).first().click();
  await expect(page.getByText("Configured resource capacity")).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "resource-management.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "Sign Out" }).first().click();
  await expect(page).toHaveURL(/\/login$/);
});

test("Flight Delay prediction validates and returns a real local prediction", async ({ page }) => {
  await page.goto("/ai-decisions");
  await page.getByRole("button", { name: "Predict Flight Delay" }).click();
  expect(
    await page.locator("#prediction-airline").evaluate((input) => input.checkValidity()),
  ).toBe(false);
  const today = new Date();
  today.setDate(today.getDate() + 1);
  const date = [
    today.getFullYear(),
    String(today.getMonth() + 1).padStart(2, "0"),
    String(today.getDate()).padStart(2, "0"),
  ].join("-");

  await page.locator("#prediction-airline").fill("DL");
  await page.locator("#prediction-origin").fill("ATL");
  await page.locator("#prediction-dest").fill("ORD");
  await page.locator("#prediction-date").fill(date);
  await page.locator("#prediction-departure-time").fill("09:00");
  await page.locator("#prediction-arrival-time").fill("11:00");
  await page.locator("#prediction-duration").fill("120");
  await page.locator("#prediction-distance").fill("606");

  const responsePromise = page.waitForResponse((response) =>
    response.url().includes("/api/analysis/predict")
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Predict Flight Delay" }).click();
  const response = await responsePromise;
  expect(response.ok()).toBeTruthy();
  await expect(page.getByText("Risk level", { exact: true })).toBeVisible();
  await expect(page.locator("#prediction-flight-number")).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "flight-delay-result.png"),
    fullPage: true,
  });
});

test("simplified planning workflow, retrieval, and evidence-supported proposal handling", async ({ page }) => {
  await page.goto("/ai-decisions");
  await page.getByLabel("Airport Code").fill("JFK");
  await page.getByLabel("Disruption Details").fill(
    "Synthetic acceptance fixture: AA101 reports a delay and a gate G1 conflict with AA202.",
  );
  await page.getByLabel("Affected Flight Numbers").fill("AA101");
  await expect(page.getByLabel("Planning Objective")).toHaveCount(0);
  await expect(page.getByText("Optional gate conflict check")).toHaveCount(0);
  await expect(page.getByText("Optional resource capacity feasibility request")).toHaveCount(0);

  const workflowResponsePromise = page.waitForResponse((response) =>
    response.url().includes("/workflows/")
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Run Planning Workflow" }).click();
  const workflowResponse = await workflowResponsePromise;
  expect(workflowResponse.ok()).toBeTruthy();
  const workflow = await workflowResponse.json();
  const workflowId = workflow.workflow_id;
  expect(workflowId).toBeTruthy();
  await expect(page.getByRole("heading", { name: "Workflow results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Research Agent Results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Rule Engine Results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Analysis Agent Results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Operational Resource Results" })).toBeVisible();
  await expect(page.getByText("Partial", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Planning Agent Results" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision Agent Context" })).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "planning-workflow-results.png"),
    fullPage: true,
  });

  await page.getByRole("textbox", { name: "Workflow ID" }).fill(workflowId);
  await page.getByRole("button", { name: "Retrieve Workflow" }).click();
  await expect(page.getByRole("status")).toContainText("Persisted workflow results");

  await page.getByRole("link", { name: "Generate Action Proposals" }).click();
  await expect(page).toHaveURL(new RegExp(`/action-proposals\\?workflow_id=${workflowId}`));
  const proposalResponsePromise = page.waitForResponse((response) =>
    response.url().includes(`/actions/proposals/generate/${workflowId}`)
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Generate Proposals" }).click();
  const proposalResponse = await proposalResponsePromise;
  expect(proposalResponse.ok()).toBeTruthy();
  const generated = await proposalResponse.json();
  expect(generated.generated_count).toBe(0);
  expect(generated.actions).toEqual([]);
  await expect(page.getByText("No evidence-supported action proposals were required.")).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "action-proposals-pending.png"),
    fullPage: true,
  });
});

test("Decision Management Queue assesses only after an explicit click", async ({ page }) => {
  await mockAuthenticatedUIEndpoints(page);
  await page.route("**/weather/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ success: true, airports: [] }),
    });
  });
  let assessmentRequests = 0;
  await page.route("**/api/decisions/analyze", async (route) => {
    assessmentRequests += 1;
    await new Promise((resolve) => setTimeout(resolve, 350));
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        airport: "JFK",
        findings: [],
        recommendations: [],
      }),
    });
  });

  await page.goto("/ai-decisions");
  await expect(page.getByRole("heading", { name: "Decision Management Queue" })).toBeVisible();
  await expect(page.getByText("Select an airport and click Assess to begin the operational assessment.")).toBeVisible();
  const airportSelect = page.getByLabel("Airport for analysis");
  const assessButton = page.getByRole("button", { name: "Assess", exact: true });
  await expect(airportSelect).toHaveValue("");
  await expect(assessButton).toBeDisabled();
  await page.waitForTimeout(500);
  expect(assessmentRequests).toBe(0);

  await airportSelect.selectOption("DEL");
  expect(assessmentRequests).toBe(0);
  await airportSelect.selectOption("HYD");
  expect(assessmentRequests).toBe(0);

  await page.getByRole("link", { name: "Weather & Alerts", exact: true }).click();
  await expect(page).toHaveURL(/\/weather$/);
  await page.getByRole("link", { name: "AI Decisions", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Decision Management Queue" })).toBeVisible();
  await expect(page.getByLabel("Airport for analysis")).toHaveValue("");
  expect(assessmentRequests).toBe(0);

  await page.getByLabel("Airport for analysis").selectOption("OTHER");
  await page.getByLabel("Other airport code").fill("jfk");
  expect(assessmentRequests).toBe(0);
  const assessmentResponse = page.waitForResponse((response) =>
    response.url().includes("/api/decisions/analyze")
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Assess", exact: true }).click();
  await expect(page.getByRole("button", { name: "Assessing…" })).toBeDisabled();

  const queueForm = page.locator("form").filter({
    has: page.getByRole("button", { name: "Assessing…" }),
  });
  await queueForm.evaluate((form) => form.requestSubmit());
  const response = await assessmentResponse;
  expect(response.ok()).toBeTruthy();
  expect(assessmentRequests).toBe(1);

  await page.getByRole("link", { name: "Weather & Alerts", exact: true }).click();
  await page.getByRole("link", { name: "AI Decisions", exact: true }).click();
  await page.waitForTimeout(400);
  expect(assessmentRequests).toBe(1);
});

test("Decision Management Queue displays errors and re-enables Assess", async ({ page }) => {
  await mockAuthenticatedUIEndpoints(page);
  let assessmentRequests = 0;
  await page.route("**/api/decisions/analyze", async (route) => {
    assessmentRequests += 1;
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "Synthetic assessment service unavailable." }),
    });
  });

  await page.goto("/ai-decisions");
  await page.getByLabel("Airport for analysis").selectOption("DEL");
  await page.getByRole("button", { name: "Assess", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("Synthetic assessment service unavailable.");
  await expect(page.getByRole("button", { name: "Assess", exact: true })).toBeEnabled();
  expect(assessmentRequests).toBe(1);
});

test("workflow results render structured agent findings without primary raw JSON", async ({ page }) => {
  await mockAuthenticatedUIEndpoints(page);
  const workflow = {
    workflow_id: "synthetic-ui-workflow",
    status: "planning_completed_pending_review",
    input_data: {
      airport: "JFK",
      affected_flights: ["AA101"],
      disruption: "Synthetic reported delay; not independently verified.",
    },
    research_result: {
      status: "success",
      airport_code: "JFK",
      data_mode: "synthetic",
      sources: [{
        source_id: "synthetic-source",
        provider: "synthetic-fixture",
        data_type: "synthetic",
        retrieved_at: "2026-12-01T10:00:00Z",
      }],
      airport_snapshot: {
        airport_code: "JFK",
        snapshot_status: "fresh",
        stale: false,
        provider_retrieved_at: "2026-12-01T10:00:00Z",
        rows: [],
      },
      affected_flight_matches: [{
        flight_number: "AA101",
        direction: "departure",
        row: {
          source_id: "synthetic-source",
          operational_data: {
            flight_number: "AA101",
            origin_airport: "JFK",
            destination_airport: "LAX",
            scheduled_departure: "2026-12-02T10:00:00Z",
            estimated_departure: "2026-12-02T10:20:00Z",
            departure_delay_minutes: 20,
            status: "delayed",
          },
        },
      }],
      missing_information: ["Weather evidence is not included in this fixture."],
    },
    resource_result: {
      assessment_status: "partial",
      gate_assessments: [{ flight_number: "AA101", status: "UNKNOWN" }],
      capacity_assessments: [{
        category: "gate",
        resource_id: "G2",
        status: "INSUFFICIENT_EVIDENCE",
        verification_status: "UNVERIFIED",
        freshness: "unknown",
        total_capacity: 1,
        available_capacity: 1,
        requested_capacity: 1,
        reasons: ["Capacity provenance was not verified."],
      }],
      missing_information: ["No verified resource inventory is available."],
    },
    gate_result: { available: null, status: "not_evaluated" },
    planning_result: {
      status: "fallback_planning_used_pending_review",
      planning_objective: "Coordinate a safe synthetic response.",
      airport: "JFK",
      research_requirements: ["Confirm flight evidence."],
      analysis_requirements: ["Review delay estimate limitations."],
      resource_requirements: ["Verify resource capacity."],
      resource_constraints: ["No verified resource inventory is available."],
      proposed_steps: ["Confirm current flight evidence.", "Escalate to an authorized operations lead."],
      alternative_recommendations: ["Continue monitoring pending verification."],
      human_review_requirements: ["Human review is required."],
    },
    analysis_result: {
      status: "disabled",
      model_loading_status: "not_attempted",
      assessments: [],
      airport_summary: {
        total_flight_instances_received: 1,
        successful_predictions: 0,
        high_risk_flights: 0,
        medium_risk_flights: 0,
        low_risk_flights: 0,
      },
      resource_context: {
        flight_instances: [{ flight_number: "AA101" }],
        data_freshness: { snapshot_status: "fresh" },
      },
      notes: ["Analysis Agent is disabled."],
    },
    rule_results: [{
      flight_number: "AA101",
      results: [{
        rule_id: "RULE-001",
        rule_name: "Synthetic rule",
        evaluation_status: "NOT_EVALUATED",
        triggered: false,
        severity: "UNKNOWN",
        message: "Required evidence is unavailable.",
      }],
    }],
    decision_context: {
      research_status: "success",
      analysis_status: "disabled",
      planning_status: "fallback_planning_used_pending_review",
      gate_status: "not_evaluated",
      runway_status: "unknown",
      staff_availability_status: "not_evaluated",
      permission_status: "not_evaluated",
      missing_information: ["No live operational evidence is included."],
    },
    decision_recommendations: [{
      decision_title: "Hold for verification",
      proposed_action: "Request human review before operational action.",
      explanation: "Evidence is incomplete.",
      severity: "medium",
      human_approval_required: true,
    }],
    decision: "completed_pending_review",
  };

  await page.route("**/workflows/**", async (route) => {
    if (route.request().method() === "POST") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(workflow),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(workflow),
    });
  });
  await page.route("**/actions/proposals*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    });
  });

  await page.goto("/ai-decisions");
  await page.getByLabel("Airport Code").fill("JFK");
  await page.getByLabel("Disruption Details").fill("Synthetic reported delay.");
  await page.getByLabel("Affected Flight Numbers").fill("AA101");
  await page.getByRole("button", { name: "Run Planning Workflow" }).click();

  await expect(page.getByRole("heading", { name: "Research Agent Results" })).toBeVisible();
  await expect(page.getByText("synthetic-fixture", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Operational Resource Results" })).toBeVisible();
  await expect(page.getByText("Planning origin", { exact: true })).toBeVisible();
  await expect(page.getByText("Deterministic fallback · not Gemini-generated")).toBeVisible();
  await expect(page.getByText("1", { exact: true }).first()).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision Agent Context" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Analysis Agent Results" })).toBeVisible();
  await expect(page.getByText("Analysis status", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("Analysis Agent is disabled.", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Rule Engine Results" })).toBeVisible();
  await expect(page.getByText("Not evaluated · no pass inferred")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Final AI Decision" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Action Proposal Summary" })).toBeVisible();
  await expect(page.getByRole("link", { name: "View Action Proposals" })).toHaveAttribute(
    "href",
    "/action-proposals?workflow_id=synthetic-ui-workflow",
  );
  await expect(page.locator("pre")).toHaveCount(0);
  await page.screenshot({
    path: path.join(screenshotDirectory, "planning-workflow-structured-results.png"),
    fullPage: true,
  });
});

test("Weather page omits sample flight operations while the Flights page remains available", async ({ page }) => {
  await mockAuthenticatedUIEndpoints(page);
  await page.route("**/weather/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ success: true, airports: [] }),
    });
  });
  await page.route("**/api/airport-board/**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        airport: { code: "DEL", timezone: "Asia/Kolkata" },
        rows: [],
        sources: [],
        snapshot_status: "SYNTHETIC",
        data_mode: "synthetic",
      }),
    });
  });

  await page.goto("/weather");
  await expect(page.getByRole("heading", { name: "Weather Alerts" })).toBeVisible();
  await expect(page.getByText("Flight Operations", { exact: true })).toHaveCount(0);
  await expect(page.getByText("OPERATIONAL COORDINATION", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Airport weather mapping", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Sample flight records", { exact: true })).toHaveCount(0);
  await expect(page.getByText("Weather: Open-Meteo via FastAPI", { exact: false })).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "weather-no-sample-flights.png"),
    fullPage: true,
  });

  await page.getByRole("link", { name: "Flights", exact: true }).click();
  await expect(page).toHaveURL(/\/flights$/);
  await expect(page.getByText("Flight Operations Control Deck")).toBeVisible();
  await page.screenshot({
    path: path.join(screenshotDirectory, "flight-operations-page-preserved.png"),
    fullPage: true,
  });
});
