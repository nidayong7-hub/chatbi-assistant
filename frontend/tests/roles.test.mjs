import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { it } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup as render } from "react-dom/server";
import { act, create } from "react-test-renderer";

const require = createRequire(import.meta.url);
const { RolesPanel } = require(path.join(process.env.TEST_DIST_DIR, "../components/access/roles.js"));
const state = {
  roles: [
    { name: "super_admin" },
    { name: "admin", tier: "admin", custom: false, can_export: true },
    { name: "销售", tier: "viewer", custom: true, can_export: false },
  ],
  users: [{ id: "1", roles: ["销售"] }],
  policies: [], datasets: [],
};

it("only business roles can be selected and assigned roles cannot be deleted", () => {
  const html = render(h(RolesPanel, { state, selected: "super_admin" }));
  assert.doesNotMatch(html, /平台超管|super_admin/);
  assert.match(html, /aria-pressed="true".*销售/);
  assert.match(html, /预览角色成员权限/);
  assert.match(html, /disabled="">删除角色/);
  const admin = render(h(RolesPanel, { state, selected: "admin" }));
  assert.match(admin, /内置角色只读/);
  assert.doesNotMatch(admin, /删除角色|预览角色成员权限/);
});

it("creation blocks duplicate edits and selects the new role only after save", async (t) => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  let tree, request, saved, selected;
  await act(() => {
    tree = create(h(RolesPanel, {
      state,
      save: (body, after) => { request = body; saved = after; },
      selectRole: (name) => { selected = name; },
    }), {
      createNodeMock: ({ type }) => type === "dialog" ? { showModal() {}, close() {} } : null,
    });
  });
  t.after(() => act(() => tree.unmount()));
  const buttons = () => tree.root.findAllByType("button");
  await act(() => buttons()[1].props.onClick());
  assert.equal(selected, "admin");
  await act(() => buttons()[0].props.onClick());
  const dialog = tree.root.findByType("dialog");
  const changeName = (value) => dialog.findByProps({ required: true }).props.onChange({ target: { value } });
  const submit = () => dialog.findByType("form").props.onSubmit({ preventDefault() {} });
  await act(() => changeName(" 销售 "));
  await act(submit);
  assert.equal(request, undefined);
  await act(() => changeName(" 华东销售 "));
  await act(() => dialog.findByProps({ value: "admin" }).props.onChange());
  const checkbox = dialog.findByProps({ type: "checkbox" });
  assert.ok(checkbox.props.checked && checkbox.props.disabled);
  await act(() => dialog.findByProps({ value: "analyst" }).props.onChange());
  assert.equal(checkbox.props.checked, false);
  await act(submit);
  assert.deepEqual(request, { role: { name: "华东销售", tier: "analyst", can_export: false } });
  assert.equal(selected, "admin");
  await act(saved);
  assert.equal(selected, "华东销售");
  assert.equal(tree.root.findAllByType("dialog").length, 0);
});

const dist = process.env.TEST_DIST_DIR;
const { roleLabel, labels, roleNameError } = require(path.join(dist, "../components/access/model.js"));

it("validates reserved names, Unicode duplicates and the 64 code point limit", () => {
  for (const name of [" Super_Admin ", "ＳＵＰＥＲ＿ＡＤＭＩＮ", "AdMin", "viewer", "ANALYST"]) {
    assert.match(roleNameError(name, []), /保留/);
  }
  for (const name of ["ＳＴＲＡＳＳＥ", "Straße", "STRAẞE"]) {
    assert.match(roleNameError(name, [{ name: "strasse" }]), /已存在/);
  }
  assert.equal(roleNameError("😀".repeat(64), []), "");
  assert.match(roleNameError("界".repeat(65), []), /64/);
});

it("assignment and member labels distinguish localized custom names from built-ins", () => {
  for (const [code, name] of [["admin", "企业管理员"], ["viewer", "业务用户"], ["analyst", "分析师"]]) {
    assert.equal(roleLabel(code), name + "（内置 · " + code + "）");
    assert.equal(roleLabel(name), name + "（自定义）");
    assert.equal(labels([code, name]), [roleLabel(code), roleLabel(name)].join("、"));
  }
});

for (const role of [state.roles[1], { name: "运营主管", tier: "admin", custom: true }, state.roles[2]]) {
  it(role.name + " distinguishes explicit rules from access before and after removal", async (t) => {
    const admin = role.tier === "admin";
    const panel = (policies, save) => h(RolesPanel, {
      save,
      selected: role.name, dataset: "d",
      state: {
        ...state, roles: [role], policies,
        datasets: [{ id: "d", domain: "销售", name: "订单", fields: ["地区"] }],
        attributes: [{ name: "region" }],
      },
    });
    const view = (policies) => render(panel(policies));
    const restricted = {
      role: role.name, dataset: "d", mode: "by_attributes",
      filters: [{ column: "地区", attribute: "region" }], columns: {},
    };
    const initial = view([]);
    assert.match(initial, /已配置 0 条显式规则/);
    assert.match(initial, admin ? /<option[^>]+>管理员默认访问 ·/ : /<option[^>]+>未授权 ·/);
    assert.match(initial, admin ? />管理员默认访问<\/span>/ : />未授权<\/span>/);
    assert.doesNotMatch(initial, /取消此数据集授权|清除显式限制/);
    const html = view([restricted]);
    assert.match(html, /已配置 1 条显式规则/);
    assert.match(html, /<option[^>]+>✓ 已配置规则 ·/);
    assert.match(html, />✓ 已配置规则<\/span>/);
    if (admin) {
      assert.doesNotMatch(initial + html, /未授权|取消此数据集授权/);
      assert.match(html, /清除显式限制（恢复管理员默认访问）/);
      assert.match(html, /恢复访问全部行和已分类列/);
    } else {
      assert.match(html, /取消此数据集授权/);
      assert.doesNotMatch(html, /管理员默认访问/);
    }
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
    let tree;
    const remove = (body) => {
      assert.deepEqual(body, { delete_policy: { role: role.name, dataset: "d" } });
      tree.update(panel([]));
    };
    await act(() => { tree = create(panel([restricted], remove)); });
    t.after(() => act(() => tree.unmount()));
    const button = tree.root.findAllByType("button").find((b) =>
      b.props.children === (admin ? "清除显式限制（恢复管理员默认访问）" : "取消此数据集授权")
    );
    await act(() => button.props.onClick());
    const options = tree.root.findByProps({ "aria-label": "选择数据集" }).findAllByType("option");
    assert.equal(options[0].props.children[0], admin ? "管理员默认访问" : "未授权");
  });
}

it("distinguishes rejected PUT from failed refresh and retries GET alone inside the dialog", async (t) => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  process.env.NEXT_PUBLIC_USE_MOCK = "false";
  const api = require(path.join(dist, "api.js"));
  const provider = require(path.join(dist, "../components/providers/app-provider.js"));
  t.mock.method(provider, "useApp", () => ({ user: { id: "1", tier: "admin" } }));
  const navigation = require("next/navigation");
  require.cache[require.resolve("next/navigation")].exports = {
    ...navigation, useSearchParams: () => new URLSearchParams("tab=roles"),
  };
  t.after(() => { require.cache[require.resolve("next/navigation")].exports = navigation; });
  const { AccessConsole } = require(path.join(dist, "../components/access/console.js"));
  const calls = [];
  t.mock.method(api, "apiFetch", async (url, options) => {
    calls.push(options.method ?? "GET");
    if (calls.length === 1) return { ...state, revision: 1 };
    if ([2, 4, 5].includes(calls.length)) throw Error("offline");
    if (options.method === "PUT") return {};
    return { ...state, revision: 2, roles: [...state.roles, { name: "新角色", tier: "viewer", custom: true }] };
  });
  let tree;
  await act(async () => {
    tree = create(h(AccessConsole), {
      createNodeMock: ({ type }) => type === "dialog" ? { showModal() {}, close() {} } : null,
    });
  });
  t.after(() => act(() => tree.unmount()));
  const click = (root, text) => act(async () => {
    await root.findAllByType("button").find((b) => b.props.children === text).props.onClick();
  });
  await click(tree.root, "＋ 新建角色");
  const dialog = tree.root.findByType("dialog");
  await act(() => dialog.findByProps({ required: true }).props.onChange({ target: { value: "新角色" } }));
  const submit = () => act(async () => dialog.findByType("form").props.onSubmit({ preventDefault() {} }));
  await submit();
  assert.match(dialog.findByProps({ role: "alert" }).props.children, /请求未完成/);
  await submit();
  const alerts = tree.root.findAllByProps({ role: "alert" });
  assert.equal(alerts.length, 2);
  for (const alert of alerts) assert.match(alert.props.children[0], /变更已保存.*勿重复提交/);
  assert.equal(dialog.findByProps({ type: "submit" }).props.disabled, true);
  await submit();
  await click(dialog, "仅重新加载");
  await click(dialog, "仅重新加载");
  assert.deepEqual(calls, ["GET", "PUT", "PUT", "GET", "GET", "GET"]);
  assert.equal(tree.root.findAllByType("dialog").length, 0);
  assert.equal(tree.root.findAllByProps({ role: "alert" }).length, 0);
  assert.equal(tree.root.findByProps({ "aria-pressed": true }).findByType("b").props.children, "新角色");
});
