import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { describe, it } from "node:test";

const require = createRequire(import.meta.url);
const distDir = process.env.TEST_DIST_DIR;
if (!distDir) {
  throw new Error("TEST_DIST_DIR must be set (run via npm test)");
}

const nav = require(path.join(distDir, "navigation.js"));

const VIEWER_OPS = [
  "chat:ask",
  "dashboard:read",
  "explorer:read_registered",
  "files:upload",
  "trace:read",
];

const ANALYST_OPS = [
  ...VIEWER_OPS,
  "semantic:read",
  "semantic:manage",
  "trace:view_dev",
];

const ADMIN_OPS = [
  ...ANALYST_OPS,
  "results:export",
  "governance:manage",
  "datasources:manage",
  "explorer:browse_raw",
  "chat:unmodeled_query",
];

const SUPER_ADMIN_OPS = ["platform:manage_tenants"];

function makeUser(overrides) {
  return {
    id: "u-test",
    email: "test@example.com",
    username: "tester",
    display_name: "测试用户",
    is_active: true,
    roles: [],
    capabilities: [],
    multi_tenant_enabled: false,
    tenant_count: 1,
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
  it("defines 5 groups and removes duplicate /governance menu item", () => {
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
    const allItems = nav.NAV_GROUPS.flatMap((g) => g.items);
    assert.equal(allItems.some((i) => i.href === "/uploads"), false);
    assert.equal(allItems.some((i) => i.href === "/governance"), false);
    assert.equal(allItems.find((i) => i.href === "/users")?.label, "用户与权限");
    assert.equal(allItems.find((i) => i.href === "/traces")?.label, "智能体链路追踪");
    assert.equal(allItems.find((i) => i.href === "/datasources")?.label, "数据源");
    assert.equal(allItems.find((i) => i.href === "/semantic")?.label, "语义层");
  });
});

describe("Simplified capability-based sidebar visibility and route guards", () => {
  it("hides everything and blocks protected routes for unauthenticated users", () => {
    assert.deepEqual(groupIds(null), []);
    assert.equal(nav.canAccessRoute(null, "/"), false);
    assert.equal(nav.canAccessRoute(null, "/login"), true);
  });

  it("viewer sees 分析 + 数据源(文件上传) only", () => {
    const viewer = makeUser({ roles: ["viewer"], tier: "viewer", capabilities: VIEWER_OPS });
    assert.deepEqual(groupIds(viewer), ["analysis", "data"]);
    assert.deepEqual(itemHrefs(viewer), ["/", "/dashboards", "/explorer", "/datasources"]);
    assert.equal(nav.canUploadFiles(viewer), true);
    assert.equal(nav.canManageDbDatasources(viewer), false);
    assert.equal(nav.canAccessRoute(viewer, "/semantic"), false);
    assert.equal(nav.canAccessRoute(viewer, "/users"), false);
    assert.equal(nav.canAccessRoute(viewer, "/governance"), false);
    assert.equal(nav.canAccessRoute(viewer, "/traces"), false);
    assert.equal(nav.canAccessRoute(viewer, "/evaluation"), false);
    assert.equal(nav.canAccessRoute(viewer, "/tenants"), false);
  });

  it("analyst sees 分析 + 数据管理 + 运维与质量 (aligned with trace:view_dev)", () => {
    const analyst = makeUser({
      roles: ["analyst"],
      tier: "analyst",
      capabilities: ANALYST_OPS,
    });
    assert.deepEqual(groupIds(analyst), ["analysis", "data", "ops"]);
    assert.deepEqual(itemHrefs(analyst), [
      "/",
      "/dashboards",
      "/explorer",
      "/datasources",
      "/semantic",
      "/traces",
      "/evaluation",
    ]);
    assert.equal(nav.canAccessRoute(analyst, "/users"), false);
    assert.equal(nav.canAccessRoute(analyst, "/governance"), false);
    assert.equal(nav.canAccessRoute(analyst, "/tenants"), false);
  });

  it("admin sees 分析 + 数据管理 + 系统管理 + 运维与质量 (and never /tenants)", () => {
    const admin = makeUser({
      roles: ["admin"],
      tier: "admin",
      can_export: true,
      capabilities: ADMIN_OPS,
    });
    assert.deepEqual(groupIds(admin), ["analysis", "data", "system", "ops"]);
    assert.equal(nav.canManageDbDatasources(admin), true);
    assert.equal(nav.canUploadFiles(admin), true);
    assert.equal(nav.canAccessRoute(admin, "/users"), true);
    assert.equal(nav.canAccessRoute(admin, "/governance"), true);
    assert.equal(nav.canAccessRoute(admin, "/tenants"), false);
  });

  it("super_admin hides /tenants menu in single-tenant mode but shows it when multi_tenant_enabled=true", () => {
    const single = makeUser({
      roles: ["super_admin"],
      is_super_admin: true,
      capabilities: SUPER_ADMIN_OPS,
      tenant_count: 1,
      multi_tenant_enabled: false,
    });
    assert.deepEqual(groupIds(single), []);
    // Direct URL remains accessible so super_admin can create a 2nd tenant.
    assert.equal(nav.canAccessRoute(single, "/tenants"), true);
    assert.equal(nav.canAccessRoute(single, "/"), false);

    const multi = makeUser({
      roles: ["super_admin"],
      is_super_admin: true,
      capabilities: SUPER_ADMIN_OPS,
      tenant_count: 2,
      multi_tenant_enabled: true,
    });
    assert.deepEqual(groupIds(multi), ["platform"]);
    assert.deepEqual(itemHrefs(multi), ["/tenants"]);
    assert.equal(nav.canAccessRoute(multi, "/tenants"), true);
    assert.equal(nav.canAccessRoute(multi, "/"), false);
  });

  it("normalizes trailing slashes and leaves unknown routes to Next.js 404", () => {
    const viewer = makeUser({ roles: ["viewer"], capabilities: VIEWER_OPS });
    assert.equal(nav.canAccessRoute(viewer, "/governance/"), false);
    assert.equal(nav.canAccessRoute(viewer, "/traces/tr_123"), false);
    assert.equal(nav.canAccessRoute(viewer, "/dashboards/"), true);
    assert.equal(nav.canAccessRoute(viewer, "/does-not-exist"), true);
  });
});

describe("Tenant delegation rollback, refresh preservation & menu count sync (H8/M1)", () => {
  it("rolls back X-Tenant-Id & state on failed /auth/me and preserves delegation on access refresh", () => {
    const providerSrc = fs.readFileSync(
      path.resolve(process.cwd(), "src/components/providers/app-provider.tsx"),
      "utf8"
    );
    const tenantsSrc = fs.readFileSync(
      path.resolve(process.cwd(), "src/app/tenants/page.tsx"),
      "utf8"
    );
    const shellSrc = fs.readFileSync(
      path.resolve(process.cwd(), "src/components/layout/app-shell.tsx"),
      "utf8"
    );
    assert.match(providerSrc, /confirmedTenantRef/);
    assert.match(providerSrc, /switchSeqRef/);
    assert.match(providerSrc, /const baseline = confirmedTenantRef\.current;/);
    assert.match(providerSrc, /setActiveTenantId\(baseline\.activeTenantId\)/);
    assert.match(providerSrc, /setDelegatedTenant\(baseline\.delegated\)/);
    assert.match(providerSrc, /setUser\(baseline\.user\)/);
    assert.match(providerSrc, /const reqEpoch=getSessionEpoch\(\)/);
    assert.match(providerSrc, /throw err;/);
    assert.match(providerSrc, /switchUser\(profile,\s*\{\s*preserveDelegation:\s*true\s*\}\)/);
    assert.match(tenantsSrc, /try\s*\{\s*await switchActiveTenant\(/);
    assert.match(shellSrc, /try\s*\{\s*await switchActiveTenant\(null\)/);
    assert.equal((tenantsSrc.match(/refreshCurrentUser\(\)/g) ?? []).length >= 3, true);
  });
});
