import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { it } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup as render } from "react-dom/server";

process.env.NEXT_PUBLIC_USE_MOCK = "false";
const require = createRequire(import.meta.url);
const dist = process.env.TEST_DIST_DIR;
const client = require(path.join(dist, "api.js"));
const { readDelegation, saveDelegation } = require(path.join(dist, "delegation.js"));
const { DomainGate } = require(path.join(dist, "../components/chat/domain-gate.js"));
const { DomainOptions } = require(path.join(dist, "../components/semantic/domain-options.js"));

const domains = [{ id: "d1", code: "omni_retail", name: "全渠道零售域" }];
const admin = { id: "admin", tenant_id: "home", roles: ["super_admin"] };
const tenant = { id: "t1", code: "retail", name: "零售集团", isDelegated: true };

it("LIVE only mounts the chat session after receiving real domains", () => {
  const view = (props) => render(h(DomainGate, { domains: [], ...props },
    h("textarea", { placeholder: "提问" })));
  for (const [props, expected] of [
    [{ loading: true }, /加载主题域/],
    [{ error: true }, /重试/],
    [{}, /暂无可用主题域.*联系管理员/],
    [{ superAdmin: true }, /暂无可用主题域.*顶部租户切换器/],
  ]) {
    const html = view(props);
    assert.match(html, expected);
    assert.doesNotMatch(html, /textarea|销售分析域|财务域|Excel 沙箱|RLS|推荐问法/);
  }
  assert.match(view({ domains }), /textarea/);
});

it("semantic filters use domain names and YAML exports use actual codes", () => {
  assert.equal(render(h(DomainOptions, { domains: [] })), "");
  assert.equal(render(h(DomainOptions, { domains })), '<option value="全渠道零售域">全渠道零售域</option>');
  assert.match(render(h(DomainOptions, { domains, byCode: true })), /value="omni_retail">全渠道零售域/);
});

function storage(t) {
  const data = new Map();
  const original = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: (k) => data.get(k) ?? null,
    setItem: (k, v) => data.set(k, v),
    removeItem: (k) => data.delete(k),
  } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, "sessionStorage", original);
    else delete globalThis.sessionStorage;
    client.setActiveTenantId(null);
  });
  return data;
}

it("delegation survives reload only for the same super admin", (t) => {
  const data = storage(t);
  saveDelegation(admin, tenant);
  assert.deepEqual(readDelegation({ ...admin }), tenant);
  for (const profile of [{ ...admin, id: "other" }, { ...admin, roles: ["admin"] }]) {
    saveDelegation(admin, tenant);
    assert.equal(readDelegation(profile), null);
    assert.equal(data.size, 0);
  }
  saveDelegation(admin, tenant);
  saveDelegation(admin, null);
  assert.equal(data.size, 0);
});

it("logout clears both delegation storage and the tenant header", async (t) => {
  const data = storage(t);
  saveDelegation(admin, tenant);
  client.setActiveTenantId(tenant.id);
  t.mock.method(globalThis, "fetch", async (_, options) => {
    assert.equal(options.headers.has("X-Tenant-Id"), false);
    return Response.json({ ok: true });
  });
  await client.api.logoutRequest(client.getSessionEpoch());
  assert.equal(data.size, 0);
  assert.equal(client.getActiveTenantId(), null);
});

it("401 clears delegation only for the current session", async (t) => {
  const data = storage(t);
  saveDelegation(admin, tenant);
  client.setActiveTenantId(tenant.id);
  t.mock.method(globalThis, "fetch", async () => new Response("", { status: 401 }));
  const stale = client.api.getSemanticDomains();
  client.advanceSessionEpoch();
  await assert.rejects(stale, { status: 401 });
  assert.deepEqual(readDelegation(admin), tenant);
  await assert.rejects(client.api.getSemanticDomains(), { status: 401 });
  assert.equal(data.size, 0);
  assert.equal(client.getActiveTenantId(), null);
});

it("a new login never sends the previous account's delegated tenant", async (t) => {
  const data = storage(t);
  saveDelegation(admin, tenant);
  client.setActiveTenantId(tenant.id);
  client.setAccessToken("previous");
  t.mock.method(globalThis, "fetch", async (_, { headers }) => {
    assert.equal(headers.has("X-Tenant-Id"), false);
    assert.equal(headers.has("Authorization"), false);
    return Response.json({ user: { id: "other", roles: ["admin"] } });
  });
  await client.api.login({ username: "other", password: "test" });
  assert.equal(data.size, 0);
});

it("restore verifies the tenant with a request-scoped header before activating it", async (t) => {
  storage(t);
  saveDelegation(admin, tenant);
  const headers = [];
  t.mock.method(globalThis, "fetch", async (_, options) => {
    headers.push(options.headers.get("X-Tenant-Id"));
    return Response.json(admin);
  });
  const home = await client.api.getMe(undefined, "refreshed");
  await client.api.getMe(undefined, "refreshed", readDelegation(home).id);
  assert.deepEqual(headers, [null, tenant.id]);
  assert.equal(client.getActiveTenantId(), null);
});
