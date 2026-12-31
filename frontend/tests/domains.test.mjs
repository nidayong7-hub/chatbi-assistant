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
    [{ superAdmin: true }, /当前账号暂无业务域问数权限，请使用已授权的业务租户账号登录/],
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

// Exercise the real providers and component handlers without a browser or a database.
const { act, create } = require("react-test-renderer");
const component = (name) => require(path.join(dist, "../components", name));
const { AppProvider, useApp } = component("providers/app-provider.js");
const params = new URLSearchParams("tab=business_rules");
const navigation = require("next/navigation");
require.cache[require.resolve("next/navigation")].exports = {
  ...navigation, useRouter: () => ({}), useSearchParams: () => params,
};
const dialog = component("ui/dialog-sheet.js");
dialog.Dialog = function Dialog({ open, children }) { return open ? children : null; };
dialog.DialogContent = dialog.DialogHeader = dialog.DialogTitle = function Content({ children }) { return children; };
const { SemanticLayer } = component("semantic/semantic-layer.js");
const { YamlModal } = component("semantic/yaml-modal.js");
function Switch() { return null; }
component("ui/switch.js").Switch = Switch;

async function mount(t, child = null) {
  storage(t);
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  globalThis.window = Object.assign(new EventTarget(), { setInterval, clearInterval });
  globalThis.document = { hidden: false };
  t.mock.method(client.api, "refreshSession", async () => ({ response: { access_token: "token" } }));
  t.mock.method(client.api, "getPlatformTenants", async () => ({ items: [] }));
  t.mock.method(globalThis, "fetch", async () => Response.json(admin));
  let app, tree;
  function Probe() {
    app = useApp();
    return app.user ? child : null;
  }
  t.after(async () => {
    await act(async () => tree?.unmount());
    delete globalThis.window;
    delete globalThis.document;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
  });
  await act(async () => { tree = create(h(AppProvider, null, h(Probe))); });
  return { tree, app: () => app };
}

it("focus refresh cannot supersede a switch, and a failed switch keeps the confirmed tenant", async (t) => {
  const { app } = await mount(t);
  const next = { ...tenant, id: "B" };
  const profile = (id) => Response.json({ ...admin, acting_tenant_id: id, access_revision: id });
  fetch.mock.mockImplementation(async () => profile(tenant.id));
  await act(async () => { await app().switchActiveTenant(tenant); });
  const poll = Promise.withResolvers();
  const change = Promise.withResolvers();
  fetch.mock.mockImplementation(async (_, { headers }) =>
    headers.get("X-Tenant-Id") === "B" ? change.promise : poll.promise);
  let switching;
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
    switching = app().switchActiveTenant(next);
    window.dispatchEvent(new Event("focus"));
    poll.resolve(profile("stale"));
  });
  assert.equal(client.getActiveTenantId(), tenant.id);
  assert.deepEqual(readDelegation(admin), tenant);
  await act(async () => { change.resolve(profile("B")); await switching; });
  assert.equal(app().activeTenant.id, "B");
  assert.equal(client.getActiveTenantId(), "B");
  assert.deepEqual(readDelegation(admin), next);
  fetch.mock.mockImplementation(async () => new Response("", { status: 403 }));
  await assert.rejects(app().switchActiveTenant(tenant), { status: 403 });
  assert.deepEqual(readDelegation(admin), next);
  assert.equal(client.getActiveTenantId(), "B");
  fetch.mock.mockImplementation(async (_, { headers }) => {
    assert.equal(headers.has("X-Tenant-Id"), false);
    return Response.json(admin);
  });
  await act(async () => { await app().switchActiveTenant(null); });
  assert.equal(client.getActiveTenantId(), null);
  assert.equal(readDelegation(admin), null);
});

it("business 403 preserves delegation, delegated profile 403 clears it and reloads home permissions", async (t) => {
  const { app } = await mount(t);
  fetch.mock.mockImplementation(async () => Response.json({ ...admin, acting_tenant_id: tenant.id }));
  await act(async () => { await app().switchActiveTenant(tenant); });
  fetch.mock.mockImplementation(async (_, { headers }) => headers.has("X-Tenant-Id")
    ? new Response("", { status: 403 }) : Response.json({ ...admin, roles: ["viewer"] }));
  await assert.rejects(client.api.getSemanticDomains(), { status: 403 });
  assert.deepEqual(readDelegation(admin), tenant);
  await act(async () => window.dispatchEvent(new Event("focus")));
  assert.equal(client.getActiveTenantId(), null);
  assert.equal(readDelegation(admin), null);
  assert.deepEqual(app().user.roles, ["viewer"]);
  assert.equal(app().activeTenant.id, "home");
});

it("late managed tenant lists cannot populate a different account", async (t) => {
  const { app } = await mount(t);
  const list = Promise.withResolvers();
  client.api.getPlatformTenants.mock.mockImplementation(() => list.promise);
  const request = app().refreshManagedTenants();
  await act(async () => app().switchUser({ id: "other", roles: ["viewer"] }));
  await act(async () => { list.resolve({ items: [tenant] }); await request; });
  assert.deepEqual(app().managedTenants, []);
});

it("changing workspace clears old rules, blocks stale handlers on failure and resets conflicts", async (t) => {
  const second = { code: "B", id: "d2", name: "业务域 B" };
  t.mock.method(client.api, "getSemanticDomains", async () => [...domains, second]);
  const pending = Promise.withResolvers();
  t.mock.method(client.api, "getSemanticWorkspace", async (code) => code === "B" ? pending.promise : {
    rules: [{ id: "old", priority: "P0", enabled: true, domain: domains[0].name }],
    value_conflicts: [{ term: "旧冲突", dimensions: [] }],
    metrics: [], dimensions: [], goldenSqls: [],
  });
  const update = t.mock.method(client.api, "updateSemanticRule", async () => {});
  const { tree, app } = await mount(t, h(SemanticLayer));
  const oldHandler = tree.root.findByType(Switch).props.onCheckedChange;
  const select = () => tree.root.findAllByType("select")[0];
  await act(async () => select().props.onChange({ target: { value: "B" } }));
  assert.deepEqual(app().rules, []);
  await act(async () => oldHandler(false));
  await act(async () => pending.reject(new Error("offline")));
  await act(async () => oldHandler(false));
  assert.equal(update.mock.callCount(), 0);
  assert.equal(tree.root.findAllByType(Switch).length, 0);
  await act(async () => select().props.onChange({ target: { value: domains[0].code } }));
  await act(async () => tree.root.findAllByProps({ role: "tab" })[1].props.onClick());
  assert.match(JSON.stringify(tree.toJSON()), /旧冲突/);
  client.api.getSemanticDomains.mock.mockImplementation(async () => []);
  await act(async () => select().props.onChange({ target: { value: "B" } }));
  assert.doesNotMatch(JSON.stringify(tree.toJSON()), /旧冲突/);
});

it("LIVE YAML reports export failure and hides the demo sample", async (t) => {
  t.mock.method(client.api, "exportSemanticYaml", async () => { throw new client.ApiError(403, "denied"); });
  const { tree } = await mount(t, h(YamlModal, { open: true, domains, domainCode: domains[0].code }));
  assert.match(tree.root.findByType("pre").children.join(""), /导出 YAML 失败.*无权/);
  assert.doesNotMatch(JSON.stringify(tree.toJSON()), /正在加载/);
  const button = tree.root.findAllByType("button").find((b) => b.children.includes("导入 YAML 配置"));
  await act(async () => button.props.onClick());
  assert.doesNotMatch(JSON.stringify(tree.toJSON()), /载入示例 YAML|销售分析域/);
  const { parseSemanticYaml } = require(path.join(dist, "yaml-utils.js"));
  assert.equal(parseSemanticYaml("metrics:\n  - code: amount").metrics[0].domain, undefined);
});

for (const [status, code] of [[403, "TENANT_SUSPENDED"], [404, "TENANT_NOT_FOUND"], [403, "DELEGATION_REVOKED"]]) {
  for (const oldFirst of [true, false]) {
    it(`late ${code} from A cannot revoke B when A returns ${oldFirst ? "first" : "last"}`, async (t) => {
      const { app } = await mount(t);
      const next = { ...tenant, id: "B" };
      const profile = (id) => Response.json({ ...admin, acting_tenant_id: id });
      fetch.mock.mockImplementation(async () => profile(tenant.id));
      await act(async () => { await app().switchActiveTenant(tenant); });
      const old = Promise.withResolvers();
      const target = Promise.withResolvers();
      const requests = [];
      // Deliberately deliver the old response even if its signal was cancelled.
      fetch.mock.mockImplementation(async (_, { headers }) => {
        const id = headers.get("X-Tenant-Id");
        requests.push(id);
        if (!id) return Response.json(admin);
        return id === tenant.id ? old.promise : target.promise;
      });
      window.dispatchEvent(new Event("focus"));
      const switching = app().switchActiveTenant(next);
      const invalidate = () => act(async () => old.resolve(Response.json({ code }, { status })));
      if (oldFirst) await invalidate();
      await act(async () => {
        target.resolve(profile(next.id));
        await switching;
      });
      if (!oldFirst) await invalidate();
      assert.deepEqual(requests, [tenant.id, next.id]);
      assert.equal(client.getActiveTenantId(), next.id);
      assert.deepEqual(app().activeTenant, next);
      assert.deepEqual(readDelegation(admin), next);
    });
  }
}

it("changing accounts and signing out immediately clear queued toasts", async (t) => {
  const { app, tree } = await mount(t);
  for (const user of [{ id: "other", roles: ["viewer"] }, null]) {
    await act(async () => app().toast("旧租户提示"));
    assert.match(JSON.stringify(tree.toJSON()), /旧租户提示/);
    await act(async () => app().switchUser(user));
    assert.doesNotMatch(JSON.stringify(tree.toJSON()), /旧租户提示/);
  }
});

const { DimensionDialog } = component("semantic/dimensions.js");
function button(tree, text) {
  const result = tree.root.findAllByType("button").find((node) =>
    node.children.some((child) => typeof child === "string" && child.includes(text)));
  assert.ok(result, `missing button ${text}`);
  return result;
}

async function mountWorkspace(t) {
  const second = { id: "d2", code: "B", name: "域 B" };
  t.mock.method(client.api, "getSemanticDomains", async () => [{ ...domains[0] }, { ...second }]);
  t.mock.method(client.api, "getSemanticWorkspace", async () => ({
    rules: [], metrics: [], dimensions: [], goldenSqls: [],
  }));
  t.mock.method(client.api, "getMetricDatasets", async () => [
    { id: "ds", name: "数据集", source_table: "orders", columns_json: [] },
  ]);
  const { tree } = await mount(t, h(SemanticLayer));
  await act(async () => tree.root.findAllByProps({ role: "tab" })[1].props.onClick());
  return {
    tree,
    click: (label) => act(async () => button(tree, label).props.onClick()),
    switchDomain: () => act(async () =>
      tree.root.findAllByType("select")[0].props.onChange({ target: { value: "B" } })),
  };
}

it("same-domain save and sample preserves the dimension draft, errors and samples until domain changes", async (t) => {
  const { tree, click, switchDomain } = await mountWorkspace(t);
  const save = t.mock.method(client.api, "saveDimension", async () => ({ id: "saved" }));
  t.mock.method(client.api, "syncDimension", async () => ({ sample: ["自提"], truncated: false }));
  await click("新建维度");
  const editor = tree.root.findByType(DimensionDialog);
  const fields = editor.findAllByType("input");
  await act(async () => {
    for (const [index, value] of ["渠道草稿", "channel", "channel_col"].entries()) {
      fields[index].props.onChange({ target: { value } });
    }
  });
  await click("从表采样");
  assert.equal(tree.root.findByType(DimensionDialog), editor);
  assert.equal(client.api.getSemanticWorkspace.mock.callCount(), 2);
  assert.match(JSON.stringify(tree.toJSON()), /自提/);
  await click("确认追加");
  save.mock.mockImplementation(async () => { throw new client.ApiError(403, "denied"); });
  await click("保存维度");
  await click("刷新语义索引");
  assert.equal(tree.root.findByType(DimensionDialog), editor);
  assert.equal(editor.findAllByType("input")[0].props.value, "渠道草稿");
  assert.equal(editor.findByProps({ placeholder: "存储值" }).props.value, "自提");
  assert.match(editor.findByProps({ role: "alert" }).children.join(""), /无权/);
  await switchDomain();
  assert.equal(tree.root.findAllByType(DimensionDialog).length, 0);
});

it("closing YAML import before switching domains discards the late A import callback", async (t) => {
  const { tree, click, switchDomain } = await mountWorkspace(t);
  const pending = Promise.withResolvers();
  t.mock.method(client.api, "exportSemanticYaml", async () => ({ yaml_content: "metrics: []" }));
  const importer = t.mock.method(client.api, "importSemanticYaml", () => pending.promise);
  await click("YAML 导入");
  await click("导入 YAML 配置");
  await act(async () => tree.root.findByType("textarea").props.onChange({ target: { value: "metrics: []" } }));
  await click("解析并预览变更");
  await click("确认合并并生效");
  assert.equal(importer.mock.callCount(), 1);
  await act(async () => tree.root.findByType(YamlModal).findByType(dialog.Dialog).props.onOpenChange(false));
  await switchDomain();
  await click("新建维度");
  await act(async () => pending.resolve({ domain_code: domains[0].code, created: {}, updated: {} }));
  assert.equal(tree.root.findByType(DimensionDialog).props.domain.code, "B");
  assert.equal(client.api.getSemanticWorkspace.mock.callCount(), 2);
  assert.doesNotMatch(JSON.stringify(tree.toJSON()), /已导入域/);
});
