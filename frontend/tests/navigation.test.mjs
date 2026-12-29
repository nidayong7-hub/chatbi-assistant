import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { describe, it } from "node:test";

const require = createRequire(import.meta.url);
const distDir = process.env.TEST_DIST_DIR;
if (!distDir) {
  throw new Error("TEST_DIST_DIR must be set (run via npm test)");
}

const nav = require(path.join(distDir, "navigation.js"));

const LEGACY_OPS = [
  "chat:ask",
  "explorer:read_registered",
  "dashboard:read",
  "results:export",
  "semantic:read",
  "files:upload",
  "trace:read",
];

const MANAGEMENT_OPS = [
  "governance:manage",
  "datasources:manage",
  "semantic:manage",
];

const SUPER_ADMIN_OPS = [
  "platform:manage_tenants",
  ...MANAGEMENT_OPS,
  "chat:ask",
  "chat:unmodeled_query",
  "explorer:read_registered",
  "explorer:browse_raw",
  "dashboard:read",
  "results:export",
  "semantic:read",
  "files:upload",
  "trace:read",
  "trace:view_dev",
];

function makeUser(overrides) {
  return {
    id: "u-test",
    email: "test@example.com",
    username: "tester",
    display_name: "测试用户",
    is_active: true,
    roles: [],
    attributes_json: {},
    last_login_at: null,
    ...overrides,
  };
}

function groupIds(user) {
  return nav.getVisibleNavGroups(user).map((g) => g.id);
}

function itemHrefs(user) {
  return nav.getAccessibleNavItems(user).map((i) => i.href);
}

describe("NAV_GROUPS structure & label hygiene", () => {
  it("defines exactly 5 groups in required order", () => {
    assert.deepEqual(
      nav.NAV_GROUPS.map((g) => [g.id, g.label]),
      [
        ["analysis", "分析"],
        ["data", "数据管理"],
        ["system", "系统管理"],
        ["ops", "运维与质量"],
        ["platform", "平台"],
      ]
    );
  });

  it("removes /uploads and renames /governance to 审计日志, with /traces added", () => {
    const allItems = nav.NAV_GROUPS.flatMap((g) => g.items);
    assert.equal(
      allItems.some((i) => i.href === "/uploads"),
      false
    );
    assert.equal(
      allItems.some((i) => i.label.includes("Excel 上传")),
      false
    );
    assert.equal(
      allItems.find((i) => i.href === "/governance")?.label,
      "审计日志"
    );
    assert.equal(
      allItems.find((i) => i.href === "/traces")?.label,
      "智能体链路追踪"
    );
    assert.equal(
      allItems.find((i) => i.href === "/datasources")?.label,
      "数据源"
    );
    assert.equal(
      allItems.find((i) => i.href === "/semantic")?.label,
      "语义层"
    );
  });
});

describe("Role-based sidebar visibility and direct route guards", () => {
  it("hides everything and blocks protected routes for unauthenticated users", () => {
    assert.deepEqual(groupIds(null), []);
    assert.equal(nav.canAccessRoute(null, "/"), false);
    assert.equal(nav.canAccessRoute(null, "/datasources"), false);
    assert.equal(nav.canAccessRoute(null, "/uploads"), false);
    assert.equal(nav.canAccessRoute(null, "/login"), true);
  });

  it("shows ONLY 分析 group to business users (viewer / analyst / regional_manager / data_steward)", () => {
    for (const roles of [
      ["viewer"],
      ["analyst"],
      ["regional_manager", "analyst"],
      ["data_steward"],
    ]) {
      const user = makeUser({
        roles,
        capabilities: roles.includes("analyst") || roles.includes("data_steward")
          ? [...LEGACY_OPS, "semantic:edit_authorized"]
          : [...LEGACY_OPS],
      });
      assert.deepEqual(groupIds(user), ["analysis"]);
      assert.deepEqual(itemHrefs(user), ["/", "/dashboards", "/explorer"]);

      for (const blocked of [
        "/datasources",
        "/datasources/123",
        "/uploads",
        "/semantic",
        "/users",
        "/governance",
        "/traces",
        "/evaluation",
        "/tenants",
      ]) {
        assert.equal(
          nav.canAccessRoute(user, blocked),
          false,
          `expected ${roles.join(",")} to be blocked from ${blocked}`
        );
      }
    }
  });

  it("shows 分析 + 数据管理 + 运维与质量 to developer", () => {
    const dev = makeUser({
      roles: ["developer"],
      capabilities: [...LEGACY_OPS, "trace:view_dev"],
    });
    assert.deepEqual(groupIds(dev), ["analysis", "data", "ops"]);
    assert.deepEqual(itemHrefs(dev), [
      "/",
      "/dashboards",
      "/explorer",
      "/datasources",
      "/semantic",
      "/traces",
      "/evaluation",
    ]);
    assert.equal(nav.canAccessRoute(dev, "/uploads"), true);
    assert.equal(nav.canUploadFiles(dev), true);
    assert.equal(nav.canManageDbDatasources(dev), false);
    assert.equal(nav.canAccessRoute(dev, "/users"), false);
    assert.equal(nav.canAccessRoute(dev, "/governance"), false);
    assert.equal(nav.canAccessRoute(dev, "/tenants"), false);
  });

  it("shows 数据管理(数据源) + 系统管理 to pure access-v2 tenant admin", () => {
    const admin = makeUser({
      roles: ["admin"],
      capabilities: [...MANAGEMENT_OPS],
    });
    assert.deepEqual(groupIds(admin), ["data", "system"]);
    assert.deepEqual(itemHrefs(admin), [
      "/datasources",
      "/users",
      "/governance",
    ]);
    assert.equal(nav.canManageDbDatasources(admin), true);
    assert.equal(nav.canUploadFiles(admin), false);
    assert.equal(nav.canAccessRoute(admin, "/"), false);
    assert.equal(nav.canAccessRoute(admin, "/semantic"), false);
    assert.equal(nav.canAccessRoute(admin, "/traces"), false);
    assert.equal(nav.canAccessRoute(admin, "/evaluation"), false);
    assert.equal(nav.canAccessRoute(admin, "/tenants"), false);
  });

  it("shows 分析 + 数据管理 + 系统管理 + 运维与质量 to seeded admin+developer", () => {
    const seededAdmin = makeUser({
      roles: ["admin", "developer"],
      capabilities: [...MANAGEMENT_OPS, ...LEGACY_OPS, "trace:view_dev"],
    });
    assert.deepEqual(groupIds(seededAdmin), ["analysis", "data", "system", "ops"]);
    assert.equal(nav.canAccessRoute(seededAdmin, "/semantic"), true);
    assert.equal(nav.canAccessRoute(seededAdmin, "/traces"), true);
    assert.equal(nav.canAccessRoute(seededAdmin, "/tenants"), false);
  });

  it("shows ALL 5 groups and grants all routes to super_admin", () => {
    const sa = makeUser({
      roles: ["super_admin"],
      is_super_admin: true,
      capabilities: [...SUPER_ADMIN_OPS],
    });
    assert.deepEqual(groupIds(sa), [
      "analysis",
      "data",
      "system",
      "ops",
      "platform",
    ]);
    assert.deepEqual(itemHrefs(sa), [
      "/",
      "/dashboards",
      "/explorer",
      "/datasources",
      "/semantic",
      "/users",
      "/governance",
      "/traces",
      "/evaluation",
      "/tenants",
    ]);
    assert.equal(nav.canManageDbDatasources(sa), true);
    assert.equal(nav.canUploadFiles(sa), true);
    assert.equal(nav.canAccessRoute(sa, "/tenants"), true);
    assert.equal(nav.canAccessRoute(sa, "/uploads"), true);
  });

  it("supports custom v2 roles strictly by capabilities", () => {
    const askOnly = makeUser({
      roles: ["v2_guest"],
      capabilities: ["chat:ask"],
    });
    assert.deepEqual(groupIds(askOnly), ["analysis"]);
    assert.deepEqual(itemHrefs(askOnly), ["/"]);
    assert.equal(nav.canAccessRoute(askOnly, "/dashboards"), false);
    assert.equal(nav.canAccessRoute(askOnly, "/explorer"), false);
    assert.equal(nav.canAccessRoute(askOnly, "/datasources"), false);

    const devCustom = makeUser({
      roles: ["v2_sre"],
      capabilities: ["chat:ask", "trace:read", "trace:view_dev"],
    });
    assert.deepEqual(groupIds(devCustom), ["analysis", "ops"]);
    assert.deepEqual(itemHrefs(devCustom), ["/", "/traces", "/evaluation"]);
  });

  it("works in mock/legacy mode when capabilities is omitted", () => {
    const mockBiz = makeUser({
      roles: ["regional_manager", "analyst"],
    });
    assert.deepEqual(groupIds(mockBiz), ["analysis"]);
    assert.equal(nav.canAccessRoute(mockBiz, "/datasources"), false);

    const mockSuper = makeUser({
      roles: ["super_admin", "developer", "admin"],
      is_super_admin: true,
    });
    assert.deepEqual(groupIds(mockSuper), [
      "analysis",
      "data",
      "system",
      "ops",
      "platform",
    ]);
  });

  it("normalizes trailing slashes and leaves unknown routes to Next.js 404", () => {
    const viewer = makeUser({ roles: ["viewer"], capabilities: [...LEGACY_OPS] });
    assert.equal(nav.canAccessRoute(viewer, "/governance/"), false);
    assert.equal(nav.canAccessRoute(viewer, "/traces/tr_123"), false);
    assert.equal(nav.canAccessRoute(viewer, "/dashboards/"), true);
    assert.equal(nav.canAccessRoute(viewer, "/does-not-exist"), true);
  });
});
