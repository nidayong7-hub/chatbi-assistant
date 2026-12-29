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
