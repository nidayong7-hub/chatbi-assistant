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

const { createElement } = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const { TwoStageSummaryPanel } = require(path.join(dist, "../components/shared/langfuse-span-inspector.js"));
const { ClarificationChoices } = require(path.join(dist, "../components/chat/clarification-choices.js"));

it("renders planned, blocked, executed and legacy summaries without losing repeated spans", () => {
  const { normalizeAuditTraceDetail } = require(path.join(dist, "api.js"));
  const states = ["planned", "blocked", "executed", undefined, "unknown", "submitted", "failed"];
  const raw = {
    trace: { id: "demo", track: "track2_sql", execution_status: "completed" },
    steps: states.map((status, i) => ({
      id: String(i), stage: "table_selection", output_payload: {
        branch: "modeled_fallback", stage1_candidates: [], arbitration_level: 3,
        modeled_fallback_status: status, modeled_fallback: i !== 4,
        strong_bypass: [{ type: "golden_sql", match_reason: "verified_similar_question" }],
      },
    })),
  };
  const spans = normalizeAuditTraceDetail(raw, { includeDevFields: true }).spans;
  assert.equal(spans.length, states.length);
  for (const [i, text] of ["已计划", "已拦截", "已执行", "已进入", "未进入", "已提交，待完成", "执行失败"].entries()) {
    const summary = spans[i].selectionMeta.twoStageSummary;
    const html = renderToStaticMarkup(createElement(TwoStageSummaryPanel, { summary }));
    assert.ok(html.includes(text) && html.includes("高置信相似标准问答"), html);
    if (i < 3) assert.ok(!html.includes("已进入"));
  }
});

it("clarification choices show business labels only and pass the selected opaque anchor intact", () => {
  const id = "a05b539b-884c-4410-b44e-9b45d7e00508";
  const options = [
    { label: "任务主表", value: id, anchored_table: id },
    { label: "案件 public.entity_case", value: "entity_case", anchored_table: "entity_case" },
  ];
  let clicked;
  const props = { options, onChoose: o => { clicked = o; } };
  const html = renderToStaticMarkup(createElement(ClarificationChoices, props));
  assert.ok(html.includes("任务主表") && html.includes("业务数据集 2"));
  assert.ok(!html.includes(id) && !html.includes("entity_case"));
  ClarificationChoices(props).props.children[0].props.onClick();
  assert.equal(clicked.anchored_table, id);
  assert.equal(ClarificationChoices({ ...props, options: [] }), null);
});

it("posts distinct metric UUIDs from the two same-name workbench buttons", async t => {
  const { act, create } = require("react-test-renderer");
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  // Next Link schedules intersection work using the browser's self timer.
  globalThis.self = globalThis;
  let tree;
  const storage = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true, value: { getItem: () => null },
  });
  const question = "本月任务数";
  const params = new URLSearchParams({ q: question });
  const navigation = require("next/navigation");
  require.cache[require.resolve("next/navigation")].exports = {
    ...navigation, useSearchParams: () => params,
  };
  t.after(async () => {
    if (tree) await act(async () => tree.unmount());
    delete globalThis.self;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    require.cache[require.resolve("next/navigation")].exports = navigation;
    if (storage) Object.defineProperty(globalThis, "sessionStorage", storage);
    else delete globalThis.sessionStorage;
  });
  const provider = require(path.join(dist, "../components/providers/app-provider.js"));
  t.mock.method(provider, "useApp", () => ({
    user: { id: "1", tier: "admin" }, dimensions: [], datasources: [],
  }));
  t.mock.method(api, "getSemanticDomains", async () => [{ code: "work", name: "业务" }]);
  t.mock.method(api, "createChatSession", async () => ({ id: "session" }));
  const options = ["记录总数", "去重计数"].map((desc, i) => {
    const id = `a05b539b-884c-4410-b44e-9b45d7e0050${i}`;
    return { label: `任务数（${desc}）`, value: id, metric_id: id };
  });
  const requests = [];
  t.mock.method(globalThis, "fetch", async (_url, init) => {
    requests.push(JSON.parse(init.body));
    if (requests.length === 1) {
      const card = JSON.stringify({ question: "请选择口径", options });
      return new Response(`event: clarification\ndata: ${card}\n\nevent: done\ndata: {"status":"clarification_required"}\n\n`);
    }
    return new Response('event: done\ndata: {"status":"completed"}\n\n');
  });
  const { ChatWorkbench } = require(path.join(dist, "../components/chat/chat-workbench.js"));
  await act(async () => { tree = create(createElement(ChatWorkbench)); });
  for (const opt of options) {
    const button = tree.root.findAllByType("button").find(b => b.children.includes(opt.label));
    assert.ok(button && !button.children.join("").includes(opt.metric_id));
    await act(async () => button.props.onClick());
  }
  assert.deepEqual(requests.map(r => r.selected_metric_id), [undefined, ...options.map(o => o.metric_id)]);
  assert.ok(requests.slice(1).every(r => r.question === question && r.clarification_selected));
});

it("keeps selected_metric_id through follow-up entity clarification and clears on new question", async t => {
  const { act, create } = require("react-test-renderer");
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.self = globalThis;
  let tree;
  const storage = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true, value: { getItem: () => null },
  });
  const question = "华东苹果任务数";
  const params = new URLSearchParams({ q: question });
  const navigation = require("next/navigation");
  require.cache[require.resolve("next/navigation")].exports = {
    ...navigation, useSearchParams: () => params,
  };
  t.after(async () => {
    if (tree) await act(async () => tree.unmount());
    delete globalThis.self;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    require.cache[require.resolve("next/navigation")].exports = navigation;
    if (storage) Object.defineProperty(globalThis, "sessionStorage", storage);
    else delete globalThis.sessionStorage;
  });
  const provider = require(path.join(dist, "../components/providers/app-provider.js"));
  t.mock.method(provider, "useApp", () => ({
    user: { id: "1", tier: "admin" }, dimensions: [], datasources: [],
  }));
  t.mock.method(api, "getSemanticDomains", async () => [{ code: "work", name: "业务" }]);
  t.mock.method(api, "createChatSession", async () => ({ id: "session-multi" }));
  const metricId = "a05b539b-884c-4410-b44e-9b45d7e00509";
  const otherMetricId = "b05b539b-884c-4410-b44e-9b45d7e00510";
  const binding = { dimension: "product", term: "苹果", canonical_value: "苹果手机" };
  const requests = [];
  t.mock.method(globalThis, "fetch", async (_url, init) => {
    const body = JSON.parse(init.body);
    requests.push(body);
    if (requests.length === 1) {
      const card = JSON.stringify({
        question: "命中多个口径，请选择指标",
        options: [
          { label: "任务数（口径1）", value: otherMetricId, metric_id: otherMetricId },
          { label: "任务数（口径2）", value: metricId, metric_id: metricId },
        ],
      });
      return new Response(`event: clarification\ndata: ${card}\n\nevent: done\ndata: {"status":"clarification_required"}\n\n`);
    }
    if (requests.length === 2) {
      const card = JSON.stringify({
        question: "请选择实体",
        options: [
          { label: "苹果手机", value: "苹果手机", binding },
        ],
      });
      return new Response(`event: clarification\ndata: ${card}\n\nevent: done\ndata: {"status":"clarification_required"}\n\n`);
    }
    return new Response('event: done\ndata: {"status":"completed"}\n\n');
  });
  const { ChatWorkbench } = require(path.join(dist, "../components/chat/chat-workbench.js"));
  await act(async () => { tree = create(createElement(ChatWorkbench)); });

  // Turn 2: choose second metric UUID -> server returns entity clarification.
  const metricBtn = tree.root.findAllByType("button").find(b => b.children.includes("任务数（口径2）"));
  assert.ok(metricBtn);
  await act(async () => metricBtn.props.onClick());

  // Turn 3: choose entity option -> selected_metric_id MUST still be sent with bindings.
  const entityBtn = tree.root.findAllByType("button").find(b => b.children.includes("苹果手机"));
  assert.ok(entityBtn);
  await act(async () => entityBtn.props.onClick());

  // Turn 4: submit a brand new question via composer -> old selected_metric_id & bindings MUST clear.
  const textarea = tree.root.findByType("textarea");
  await act(async () => textarea.props.onChange({ target: { value: "全新问题订单金额" } }));
  const sendBtn = tree.root.findAllByType("button").find(b => b.children.some(c => c === "发送"));
  assert.ok(sendBtn);
  await act(async () => sendBtn.props.onClick());

  assert.equal(requests.length, 4);
  assert.equal(requests[0].selected_metric_id, undefined);
  assert.equal(requests[1].selected_metric_id, metricId);
  assert.equal(requests[1].clarification_selected, true);
  assert.equal(requests[2].selected_metric_id, metricId);
  assert.equal(requests[2].clarification_selected, true);
  assert.deepEqual(requests[2].bindings, [binding]);
  assert.equal(requests[3].question, "全新问题订单金额");
  assert.equal(requests[3].selected_metric_id, undefined);
  assert.equal(requests[3].bindings, undefined);
});
