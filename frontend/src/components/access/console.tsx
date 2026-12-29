"use client";
import { useState, useEffect, useRef } from "react";
import Link from "next/link";
import {
  Users,
  Network,
  ShieldCheck,
  Tags,
  SlidersHorizontal,
  Eye,
  History,
  ChartNoAxesColumn,
} from "lucide-react";
import { apiFetch, ApiError, getSessionSignal, USE_MOCK } from "@/lib/api";
import { isAdminUser } from "@/lib/authz";
import { useApp } from "@/components/providers/app-provider";
import { UserMenu } from "@/components/layout/user-menu";
import {
  blank,
  industry,
  labels,
  operations,
  opName,
  roleName,
  changeList,
  type State,
  type Account,
  type Template,
} from "./model";
import { MemberForm } from "./account";
import { Editor } from "./policy";
import { Result } from "./preview";
import "./access.css";

const pages = [
  "用户",
  "组织",
  "角色",
  "用户属性",
  "数据权限",
  "权限预览",
  "变更审计",
];
const icons = [
  Users,
  Network,
  ShieldCheck,
  Tags,
  SlidersHorizontal,
  Eye,
  History,
];
const get = () =>
  apiFetch<State>("/access", { cache: "no-store", signal: getSessionSignal() });
function message(e: unknown) {
  return e instanceof ApiError &&
    typeof e.rawDetail === "string" &&
    e.status < 500
    ? e.rawDetail
    : "请求未完成，请检查输入和服务连接。";
}
function RoleEditor({
  state,
  name,
  save,
  go,
}: {
  state: State;
  name: string;
  save: (name: string, ops: string[], copy?: string) => void;
  go: (n: number) => void;
}) {
  const r = state.roles.find((x) => x.name === name);
  const [title, set] = useState("");
  const [ops, toggle] = useState(r?.operations ?? []);
  return (
    <section className="card">
      <div className="between">
        <h2>角色管理</h2>
        <div className="row">
          <input
            placeholder="输入角色名称"
            value={title}
            onChange={(e) => set(e.target.value)}
          />
          <button disabled={!title.trim()} onClick={() => save(title, [])}>
            ＋ 新建角色
          </button>
          <button
            disabled={
              !title.trim() || !r || name === "admin" || name === "super_admin"
            }
            onClick={() =>
              save(
                title,
                ops.filter((s) => s in operations),
                name,
              )
            }
          >
            复制当前角色
          </button>
        </div>
      </div>
      <hr />
      <h3>菜单与操作权限</h3>
      <div className="choices">
        {(r?.custom ? Object.keys(operations) : ops).map((k) => (
          <label key={k}>
            <input
              type="checkbox"
              checked={ops.includes(k)}
              disabled={!r?.custom}
              onChange={() => toggle(changeList(ops, k))}
            />
            {opName(k)}
          </label>
        ))}
      </div>
      <small>
        {!r?.custom ? "内置或迁移角色只读。" : ""}
        问数和浏览需配合数据授权。导出沿用原行列限制，研发链路还需勾选执行链路。
      </small>
      <div className="box">
        已配置 {state.policies.filter((p) => p.role === name).length} 个数据集{" "}
        <button className="link" onClick={() => go(4)}>
          配置数据权限
        </button>
      </div>
      <hr />
      <div className="row">
        <button
          className="primary"
          disabled={!r?.custom}
          onClick={() => save(name, ops)}
        >
          保存操作权限
        </button>
        <button onClick={() => go(0)}>分配给用户</button>
      </div>
    </section>
  );
}

export function AccessConsole({ initial = 0 }: { initial?: number }) {
  const { user, activeTenant } = useApp();
  const [state, set] = useState<State>();
  const [page, selectPage] = useState(initial);
  const [member, edit] = useState<Account>();
  const [uid, selectUser] = useState("");
  const [rid, selectRole] = useState("");
  const [did, selectDataset] = useState("");
  const [org, selectOrg] = useState("");
  const [name, rename] = useState("");
  const [value, change] = useState("");
  const [parent, setParent] = useState("");
  const [query, find] = useState("");
  const [pending, loadTemplate] = useState<Template>();
  const [busy, lock] = useState(false);
  const [error, fail] = useState("");
  const [note, notify] = useState("");
  const top = useRef<HTMLDivElement>(null);
  const admin = isAdminUser(user);
  useEffect(() => {
    if (!admin || USE_MOCK) return;
    let alive = true;
    set(undefined);
    fail("");
    notify("");
    edit(undefined);
    selectUser("");
    selectRole("");
    selectDataset("");
    selectOrg("");
    get()
      .then((v) => {
        if (alive) set(v);
      })
      .catch((e) => {
        if (alive) fail(message(e));
      });
    return () => {
      alive = false;
    };
  }, [admin, user?.id, activeTenant?.id]);
  if (USE_MOCK || !admin)
    return (
      <div className="p-8">
        {USE_MOCK
          ? "请在连接后端的环境配置用户与权限。"
          : "需要系统管理员权限。"}
      </div>
    );
  if (!state)
    return <div className="p-8">{error || "正在加载用户与权限…"}</div>;
  const s = state;
  const selected = s.users.find((a) => a.id === uid) ?? s.users[0];
  const role =
    s.roles.find((r) => r.name === rid)?.name ??
    s.roles.find((r) => r.custom)?.name ??
    s.roles[0]?.name ??
    "";
  const dataset =
    s.datasets.find((d) => d.id === did)?.id ?? s.datasets[0]?.id ?? "";
  const orgName = org || s.organizations[0]?.name;
  function go(n: number) {
    selectPage(n);
    edit(undefined);
    rename("");
    change("");
    setParent("");
    fail("");
    notify("");
    loadTemplate(undefined);
    top.current?.scrollTo(0, 0);
  }
  function focus(a: Account, n: number) {
    selectUser(a.id ?? "");
    selectRole(
      a.roles.find((r) => s.policies.some((p) => p.role === r)) ??
        a.roles.find((r) => r !== "admin") ??
        "admin",
    );
    go(n);
  }
  function start(a: Account) {
    go(0);
    edit(a);
  }
  async function save(body: object, after: (next: State) => void) {
    if (busy) return;
    lock(true);
    fail("");
    notify("");
    try {
      await apiFetch("/access", {
        method: "PUT",
        body: JSON.stringify({ ...body, revision: s.revision }),
        signal: getSessionSignal(),
      });
      const next = await get();
      set(next);
      after(next);
      notify("已保存 · 配置版本 " + next.revision);
    } catch (e) {
      fail(message(e));
      top.current?.scrollTo(0, 0);
    } finally {
      lock(false);
    }
  }
  async function download() {
    try {
      const data = await apiFetch<Template>("/access/template", {
        signal: getSessionSignal(),
      });
      const url = URL.createObjectURL(
        new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
      );
      const a = document.createElement("a");
      a.href = url;
      a.download = "用户与权限模板.json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      fail(message(e));
    }
  }
  async function readFile(f?: File) {
    if (!f) return;
    try {
      if (f.size > 1000000) throw Error();
      const t = JSON.parse(await f.text());
      if (
        t?.version !== 2 ||
        !["roles", "attributes", "organizations", "drafts"].every((k) =>
          Array.isArray(t[k]),
        )
      )
        throw Error();
      loadTemplate(t);
    } catch {
      fail("请选择小于 1 MB 的二版配置模板。");
    }
  }
  const rolePicker = (
    <div className="row">
      <b>配置角色</b>
      <select value={role} onChange={(e) => selectRole(e.target.value)}>
        {s.roles.map((r) => (
          <option key={r.name} value={r.name}>
            {roleName(r.name)}
          </option>
        ))}
      </select>
      <span className="tag gray">
        {s.users.filter((a) => a.roles.includes(role)).length} 名成员
      </span>
    </div>
  );
  const resources = (
    <select
      aria-label="选择数据集"
      value={dataset}
      onChange={(e) => selectDataset(e.target.value)}
    >
      {!s.datasets.length && <option value="">暂无已登记资源</option>}
      {s.datasets.map((d) => (
        <option value={d.id} key={d.id}>
          {d.domain} / {d.name}
        </option>
      ))}
    </select>
  );
  function tree(parentName: string | null): React.ReactNode {
    const children = s.organizations.filter(
      (o) => (o.parent ?? null) === parentName,
    );
    return children.length ? (
      <div className="tree">
        {children.map((o) => (
          <div key={o.name}>
            <button
              className={orgName === o.name ? "active" : ""}
              onClick={() => selectOrg(o.name)}
            >
              {o.name}　{s.users.filter((a) => a.orgs.includes(o.name)).length}
            </button>
            {tree(o.name)}
          </div>
        ))}
      </div>
    ) : null;
  }
  return (
    <div className="access-v2" ref={top}>
      <header>
        <div className="row">
          <Link className="brand" href="/">
            <span className="logo">
              <ChartNoAxesColumn />
            </span>
            智能问数
          </Link>
          <span className="hide muted"> / 系统管理</span>
        </div>
        <div className="row">
          <small>可选模板</small>
          <div className="seg">
            <button
              className={!pending ? "on" : ""}
              onClick={() => loadTemplate(undefined)}
            >
              空白企业
            </button>
            <button onClick={() => loadTemplate(industry(false))}>
              公安示例
            </button>
            <button onClick={() => loadTemplate(industry(true))}>
              医疗示例
            </button>
          </div>
          <button
            onClick={() => document.getElementById("access-template")?.click()}
          >
            导入
          </button>
          <input
            id="access-template"
            hidden
            type="file"
            accept=".json"
            onChange={(e) => {
              void readFile(e.target.files?.[0]);
              e.target.value = "";
            }}
          />
          <button onClick={download}>导出模板</button>
          <UserMenu />
        </div>
      </header>
      <div className="layout">
        <aside>
          <div className="eyebrow">我的企业</div>
          <nav>
            {pages.map((p, i) => {
              const Icon = icons[i];
              return (
                <button
                  key={p}
                  className={page === i ? "on" : ""}
                  onClick={() => go(i)}
                >
                  <Icon />
                  {p}
                </button>
              );
            })}
          </nav>
          <hr />
          <Link href="/" className="link">
            ← 返回工作台
          </Link>
        </aside>
        <main>
          {error && (
            <div role="alert" className="notice error">
              {error}{" "}
              <button className="link" onClick={() => location.reload()}>
                刷新
              </button>
            </div>
          )}
          {note && (
            <div role="status" className="notice">
              {note}
            </div>
          )}
          {pending && (
            <section className="card">
              <h2>导入前确认</h2>
              <p>
                {pending.organizations.length} 个组织 ·{" "}
                {pending.attributes.length} 个属性 · {pending.roles.length}{" "}
                个角色 · {pending.drafts.length} 条待映射规则
              </p>
              <small>
                仅添加配置，不导入用户、凭据或业务记录。名称冲突时整批取消，请在导入后逐项核对映射。
              </small>
              <div className="row space">
                <button onClick={() => loadTemplate(undefined)}>取消</button>
                <button
                  className="primary"
                  onClick={() =>
                    save({ template: pending }, () => {
                      selectRole(pending.roles[0]?.name ?? "");
                      go(4);
                    })
                  }
                >
                  确认导入
                </button>
              </div>
              <hr />
            </section>
          )}
          <div className="between">
            <h1>
              {member ? (member.id ? "编辑用户" : "新建用户") : pages[page]}
            </h1>
            {page === 0 && !member && (
              <button className="primary" onClick={() => start(blank)}>
                ＋ 新建用户
              </button>
            )}
            {page === 5 && selected && (
              <div className="row">
                <button onClick={() => start(selected)}>编辑用户</button>
                <button className="primary" onClick={() => focus(selected, 4)}>
                  配置数据权限
                </button>
              </div>
            )}
          </div>
          <fieldset disabled={busy} style={{ minWidth: 0 }}>
            {page === 0 &&
              (member ? (
                <MemberForm
                  state={s}
                  initial={member}
                  cancel={() => go(0)}
                  save={(account, n) =>
                    save({ account }, (next) =>
                      focus(
                        next.users.find(
                          (a) => a.username === account.username,
                        )!,
                        n,
                      ),
                    )
                  }
                />
              ) : (
                <>
                  <p className="muted">
                    分配组织与角色后，按用户核对最终可见范围。
                  </p>
                  <section className="card">
                    {s.users.length <= 1 && (
                      <div className="box">
                        <b>从第一个成员开始</b>
                        <p>无需选择行业，可稍后再分配组织和角色。</p>
                        <button className="link" onClick={() => go(1)}>
                          新建组织
                        </button>
                        <button className="link" onClick={() => go(3)}>
                          自定义属性
                        </button>
                      </div>
                    )}
                    <input
                      className="space"
                      placeholder="搜索姓名、账号或组织"
                      value={query}
                      onChange={(e) => find(e.target.value)}
                    />
                    <div className="scroll space">
                      <table>
                        <thead>
                          <tr>
                            {[
                              "姓名 / 账号",
                              "主组织 · 兼职",
                              "角色",
                              "状态",
                              "操作",
                            ].map((k) => (
                              <th key={k}>{k}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {s.users
                            .filter((a) =>
                              [a.display_name, a.username, ...a.orgs]
                                .join(" ")
                                .includes(query),
                            )
                            .map((a) => (
                              <tr key={a.id}>
                                <td>
                                  <b>{a.display_name}</b>
                                  <small>{a.username}</small>
                                </td>
                                <td>
                                  {a.orgs[0] || "未分配"}
                                  <small>{a.orgs.slice(1).join("、")}</small>
                                </td>
                                <td>{labels(a.roles)}</td>
                                <td>
                                  <span
                                    className={
                                      "tag " + (a.active ? "green" : "red")
                                    }
                                  >
                                    {a.active ? "启用" : "停用"}
                                  </span>
                                  {a.legacy && (
                                    <span className="tag gray">原有账号</span>
                                  )}
                                </td>
                                <td>
                                  <button
                                    disabled={a.id === user?.id}
                                    className="link"
                                    onClick={() => start(a)}
                                  >
                                    编辑
                                  </button>
                                  <button
                                    className="link"
                                    onClick={() => focus(a, 5)}
                                  >
                                    权限预览
                                  </button>
                                </td>
                              </tr>
                            ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </>
              ))}
            {page === 1 && (
              <section className="card">
                <div className="between">
                  <h2>组织架构</h2>
                  <div className="row">
                    <select
                      aria-label="上级组织"
                      value={parent}
                      onChange={(e) => setParent(e.target.value)}
                    >
                      <option value="">我的企业</option>
                      {s.organizations.map((o) => (
                        <option key={o.name}>{o.name}</option>
                      ))}
                    </select>
                    <input
                      value={name}
                      onChange={(e) => rename(e.target.value)}
                      placeholder="组织名称"
                    />
                    <input
                      value={value}
                      onChange={(e) => change(e.target.value)}
                      placeholder="组织业务编码"
                    />
                    <button
                      disabled={!name.trim() || !value.trim()}
                      onClick={() =>
                        save(
                          {
                            organization: {
                              name,
                              code: value,
                              parent: parent || null,
                            },
                          },
                          () => {
                            selectOrg(name.trim());
                            go(1);
                          },
                        )
                      }
                    >
                      {s.organizations.some(o=>o.name===name.trim())?"保存组织映射":"＋ 新建组织"}
                    </button>
                  </div>
                </div>
                <hr />
                <div className="grid">
                  <div>
                    <b>我的企业</b>
                    {tree(null)}
                  </div>
                  <div>
                    <h2>{orgName || "暂无组织"}</h2>
                    {orgName&&<button className="link" onClick={()=>{
                      const o=s.organizations.find(x=>x.name===orgName)
                      if(o){rename(o.name);change(o.code??"");setParent(o.parent??"")}
                    }}>修改上级与业务编码</button>}
                    <small>
                      业务编码　
                      {s.organizations.find((o) => o.name === orgName)?.code ||
                        "未映射"}
                    </small>
                    <button className="link" onClick={() => go(4)}>
                      进入数据权限
                    </button>
                    {s.users
                      .filter((a) => a.orgs.includes(orgName))
                      .map((a) => (
                        <div className="between space" key={a.id}>
                          {a.display_name}
                          <span className="tag">
                            {a.orgs[0] === orgName ? "主组织" : "兼职"}
                          </span>
                          <button className="link" onClick={() => start(a)}>
                            编辑成员
                          </button>
                        </div>
                      ))}
                    <hr />
                    <button onClick={() => go(0)}>管理用户</button>
                  </div>
                </div>
              </section>
            )}
            {page === 2 && (
              <>
                <div className="space">{rolePicker}</div>
                <RoleEditor
                  state={s}
                  key={role + s.revision}
                  name={role}
                  go={go}
                  save={(n, ops, copy) =>
                    save(
                      { role: { name: n, operations: ops, copy_from: copy } },
                      () => selectRole(n.trim()),
                    )
                  }
                />
              </>
            )}
            {page === 3 && (
              <section className="card">
                <div className="row">
                  <input
                    value={name}
                    onChange={(e) => rename(e.target.value)}
                    placeholder="属性名称"
                  />
                  <input
                    value={value}
                    onChange={(e) => change(e.target.value)}
                    placeholder="字典值用逗号分隔，留空为文本"
                    style={{ flex: 1, minWidth: 200 }}
                  />
                  <button
                    disabled={!name.trim()}
                    onClick={() =>
                      save(
                        {
                          attribute: {
                            name,
                            options: value
                              .split(/[,，]/)
                              .map((x) => x.trim())
                              .filter(Boolean),
                          },
                        },
                        () => go(3),
                      )
                    }
                  >
                    {s.attributes.some((a) => a.name === name)
                      ? "保存字典"
                      : "＋ 新建属性"}
                  </button>
                </div>
                <p className="muted">
                  在用户页填写属性，再到数据权限中映射业务字段。
                </p>
                <div className="scroll space">
                  <table>
                    <thead>
                      <tr>
                        <th>属性名称</th>
                        <th>类型</th>
                        <th>已填写</th>
                        <th>映射字段</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.attributes.map((a) => (
                        <tr key={a.name}>
                          <td>{a.name}</td>
                          <td>{a.options.length ? "字典" : "文本"}</td>
                          <td>
                            {s.users.filter((u) => u.values[a.name]).length} /{" "}
                            {s.users.length}
                          </td>
                          <td>
                            {s.policies
                              .flatMap((p) =>
                                [...p.allow, ...p.deny]
                                  .flat()
                                  .filter(
                                    (c) =>
                                      c.source === "attribute" &&
                                      c.key === a.name,
                                  )
                                  .map((c) => c.column),
                              )
                              .join("、") || "未映射"}
                          </td>
                          <td>
                            <button
                              className="link"
                              onClick={() => {
                                rename(a.name);
                                change(a.options.join("，"));
                              }}
                            >
                              编辑字典
                            </button>
                            <button className="link" onClick={() => go(0)}>
                              填写属性
                            </button>
                            <button className="link" onClick={() => go(4)}>
                              设置映射
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
            {page === 4 && (
              <section className="card">
                <div className="between">
                  {rolePicker}
                  {resources}
                </div>
                <p className="muted">
                  修改对该角色的所有成员生效。
                  {selected &&
                    selected.display_name +
                      (selected.roles.includes(role) ? " 已分配" : " 未分配") +
                      "该角色。"}
                </p>
                <Editor
                  key={JSON.stringify([role, dataset, s.revision])}
                  state={s}
                  role={role}
                  dataset={dataset}
                  save={(policy, preview) =>
                    save({ policy }, () => go(preview ? 5 : 4))
                  }
                />
                <button className="link space" onClick={() => go(2)}>
                  返回角色
                </button>
              </section>
            )}
            {page === 5 && selected && (
              <>
                <section className="card person">
                  <div className="between">
                    <div className="row">
                      <span className="avatar">{selected.display_name[0]}</span>
                      <div>
                        <div className="row">
                          <small>预览身份</small>
                          <select
                            value={selected.id}
                            onChange={(e) => selectUser(e.target.value)}
                          >
                            {s.users.map((a) => (
                              <option value={a.id} key={a.id}>
                                {a.display_name} · {a.username}
                              </option>
                            ))}
                          </select>
                        </div>
                        <small>
                          {selected.orgs.join("、") || "未分配组织"}
                        </small>
                      </div>
                    </div>
                    <div className="chips">
                      {selected.roles.map((r) => (
                        <span className="tag" key={r}>
                          {roleName(r)}
                        </span>
                      ))}
                      <button
                        className="link"
                        onClick={() => focus(selected, 2)}
                      >
                        管理角色
                      </button>
                    </div>
                    {resources}
                  </div>
                </section>
                <Result
                  key={selected.id! + dataset + s.revision}
                  id={selected.id!}
                  dataset={dataset}
                />
              </>
            )}
            {page === 6 && (
              <section className="card">
                <h2>最近 100 次权限变更</h2>
                <div className="scroll space">
                  <table>
                    <thead>
                      <tr>
                        <th>版本</th>
                        <th>时间</th>
                        <th>操作人</th>
                        <th>动作</th>
                        <th>对象</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.changes.map((c) => (
                        <tr key={c.revision}>
                          <td>{c.revision}</td>
                          <td>{new Date(c.at).toLocaleString()}</td>
                          <td>{c.actor}</td>
                          <td>{c.action}</td>
                          <td>{c.target}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}
          </fieldset>
          <small className="space">
            我的企业 · 配置版本 {s.revision}
            {busy ? " · 正在保存…" : ""}
          </small>
        </main>
      </div>
    </div>
  );
}
