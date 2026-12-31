import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { it } from "node:test";

const require = createRequire(import.meta.url);
const dist = process.env.TEST_DIST_DIR;
process.env.NEXT_PUBLIC_USE_MOCK = "false";
const { api } = require(path.join(dist, "api.js"));
const { scheduleUrlAsk } = require(path.join(dist, "url-ask.js"));

it("StrictMode cleanup cancels the first mount without consuming the URL", async () => {
  const consumed = { current: "" };
  const calls = [];
  const mount = () => scheduleUrlAsk(consumed, "finance|收入", () => calls.push("收入"));
  mount()();
  assert.equal(consumed.current, "");
  mount();
  await Promise.resolve();
  mount(); // session creation changes the effect dependencies
  await Promise.resolve();
  assert.deepEqual(calls, ["收入"]);
});

it("unmount cancels a pending URL ask", async () => {
  const consumed = { current: "" };
  const cleanup = scheduleUrlAsk(consumed, "q", () => assert.fail("unexpected ask"));
  cleanup();
  await Promise.resolve();
  assert.equal(consumed.current, "");
});

async function ask(t, response) {
  t.mock.method(globalThis, "fetch", async () => response);
  const events = [];
  for await (const event of api.streamAsk({
    sessionId: "s", domain: "finance", question: "收入",
  })) events.push(event);
  return events;
}

it("done finishes the stream even when the server keeps the socket open", { timeout: 1500 }, async (t) => {
  let cancelled = false;
  const body = new ReadableStream({
    start(controller) {
      for (const chunk of ['event: result\ndata: {"rows":[[1]]}\n\nevent: done\r', '\ndata: {"status":"completed"}\r\n\r\n']) {
        controller.enqueue(new TextEncoder().encode(chunk));
      }
    },
    cancel() { cancelled = true; },
  });
  const events = await ask(t, new Response(body));
  assert.deepEqual(events.map(e => e.event), ["result", "done"]);
  assert.equal(cancelled, true);
});

for (const status of [401, 403, 500]) {
  it(`propagates HTTP ${status} for safe error display`, async (t) => {
    await assert.rejects(ask(t, new Response("denied", { status })), { status });
  });
}

for (const [frame, code] of [
  ['event: stage\ndata: {"stage":"plan"}\n\n', "SSE_INCOMPLETE_STREAM"],
  ['event: done\ndata: {"status":"unknown"}\n\n', "SSE_INVALID_DONE"],
  ["event: result\ndata: {", "SSE_PARSE_ERROR"],
]) {
  it(`terminates with ${code}`, async (t) => {
    const events = await ask(t, new Response(frame));
    assert.equal(events.at(-1).event, "error");
    assert.equal(events.at(-1).code, code);
  });
}

it("normalizes both arbitration spans, legacy traces and business-only views", () => {
  const { normalizeAuditTraceDetail } = require(path.join(dist, "api.js"));
  const summary = {
    catalog_available: true, preferred_route: "modeled", core_terms: ["任务"],
    arbitration_level: 3, arbitration_rule: "entity_priority",
    arbitration_reason: "主表优先", modeled_fallback: true,
    strong_bypass: [null, { type: "metric", dataset_id: "task", match_reason: "certified_synonym", score: 0.96 }],
    stage1_candidates: [{
      dataset_id: "task", table_ref: "public.entity_task", display_name: "任务主表", score: 0.94,
      coverage_ratio: 1, keyword_score: 0, fuzzy_score: 0.1, vector_score: 0.2,
      fused_score: 0.15, match_reason: "core_name", table_role: "entity",
    }],
  };
  const raw = {
    trace: { id: "demo", track: "track2_sql", execution_status: "completed" },
    steps: [
      { span_kind: "RETRIEVER", output_payload: { two_stage_retrieval: summary } },
      { stage: "table_selection", output_payload: { branch: "modeled_fallback", ...summary } },
      { span_kind: "RETRIEVER", output_payload: { two_stage_retrieval: { stage1_candidates: [{ score: 0 }] } } },
      { stage: "table_selection", output_payload: { branch: "scored_selection" } },
    ],
  };
  const spans = normalizeAuditTraceDetail(raw, { includeDevFields: true }).spans;
  const detail = spans[0].retrieverMeta.twoStageSummary;
  assert.deepEqual(detail, spans[1].selectionMeta.twoStageSummary);
  assert.equal(detail.arbitrationLevel, 3);
  assert.equal(detail.modeledFallback, true);
  assert.equal(detail.strongBypass[0].matchReason, "certified_synonym");
  assert.equal(detail.strongBypass[0].datasetId, detail.stage1Candidates[0].datasetId);
  assert.equal(detail.stage1Candidates[0].keywordScore, 0);
  assert.equal(detail.stage1Candidates[0].fusedScore, 0.15);
  assert.equal(detail.stage1Candidates[0].tableRole, "entity");
  assert.equal(spans[2].retrieverMeta.twoStageSummary.stage1Candidates[0].vectorScore, undefined);
  assert.equal(spans[3].selectionMeta.twoStageSummary, null);
  assert.ok(!JSON.stringify(normalizeAuditTraceDetail(raw)).includes("entity_task"));
});
