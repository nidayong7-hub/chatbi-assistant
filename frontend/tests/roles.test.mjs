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
