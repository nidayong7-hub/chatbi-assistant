"use client";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { History, ShieldCheck, Tags, Users, X } from "lucide-react";
import { ApiError, USE_MOCK, apiFetch, getSessionSignal } from "@/lib/api";
import { isAdminUser } from "@/lib/authz";
import { useApp } from "@/components/providers/app-provider";
import {
  type Account,
  type State,
  blank,
  labels,
} from "./model";
import { MemberForm } from "./account";
import { RolesPanel } from "./roles";
import { PreviewResult } from "./preview";
import "./access.css";

type TabId = "users" | "roles" | "attributes" | "audit";

const TABS: { id: TabId; label: string; icon: typeof Users }[] = [
  { id: "users", label: "用户", icon: Users },
  { id: "roles", label: "角色与数据权限", icon: ShieldCheck },
  { id: "attributes", label: "用户属性", icon: Tags },
  { id: "audit", label: "审计日志", icon: History },
];

const get = () =>
  apiFetch<State>("/access", { cache: "no-store", signal: getSessionSignal() });

function errorMessage(e: unknown) {
  return e instanceof ApiError &&
    typeof e.rawDetail === "string" &&
    e.status < 500
    ? e.rawDetail
    : "请求未完成，请检查输入和服务连接。";
}

function parseTab(raw: string | null): TabId {
  if (raw === "roles" || raw === "attributes" || raw === "audit") return raw;
  return "users";
}

export function AccessConsole({ initial }: { initial?: TabId }) {
  const { user, activeTenant } = useApp();
  const searchParams = useSearchParams();
  const queryTab = searchParams.get("tab");
  const [state, set] = useState<State>();
  const [tab, setTab] = useState<TabId>(initial ?? parseTab(queryTab));
  const [member, setMember] = useState<Account>();
  const [roleNameSel, setRoleNameSel] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [attrName, setAttrName] = useState("");
  const [attrOptions, setAttrOptions] = useState("");
  const [search, setSearch] = useState("");
  const [pending, setPending] = useState<{ after?: (next: State) => void }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [previewUserId, setPreviewUserId] = useState<string | null>(null);
  const [previewDatasetId, setPreviewDatasetId] = useState("");
  const top = useRef<HTMLDivElement>(null);

  const admin = isAdminUser(user);

  useEffect(() => {
    if (queryTab) setTab(parseTab(queryTab));
  }, [queryTab]);

  useEffect(() => {
    if (!admin || USE_MOCK) return;
    let alive = true;
    set(undefined);
    setPending(undefined);
    setError("");
    setNote("");
    setMember(undefined);
    setRoleNameSel("");
    setDatasetId("");
    get()
      .then((v) => {
        if (alive) set(v);
      })
      .catch((e) => {
        if (alive) setError(errorMessage(e));
      });
    return () => {
      alive = false;
    };
  }, [admin, user?.id, activeTenant?.id]);

  if (USE_MOCK || !admin) {
    return (
      <div className="p-8">
        {USE_MOCK
          ? "请在连接后端的环境配置用户与权限。"
          : "需要企业管理员权限。"}
      </div>
    );
  }
  if (!state) {
    return <div className="p-8">{error || "正在加载用户与权限…"}</div>;
  }

  const s = state;
  const activeDatasetId =
    s.datasets.find((d) => d.id === datasetId)?.id ?? s.datasets[0]?.id ?? "";

  function go(next: TabId) {
    setTab(next);
    setMember(undefined);
    setError("");
    setNote("");
    top.current?.scrollTo(0, 0);
  }

  async function save(
    body: object,
    after?: (next: State) => void,
    onError?: (message: string) => void
  ) {
    if (busy || pending) return;
    setBusy(true);
    setError("");
    setNote("");
    try {
      await apiFetch("/access", {
        method: "PUT",
        body: JSON.stringify({ ...body, revision: s.revision }),
        signal: getSessionSignal(),
      });
    } catch (e) {
      setBusy(false);
      if (onError) return onError(errorMessage(e));
      setError(errorMessage(e));
      top.current?.scrollTo(0, 0);
      return;
    }
    await refreshSaved(after);
  }

  async function refreshSaved(after?: (next: State) => void) {
    setBusy(true);
    const signal = getSessionSignal();
    let next: State;
    try {
      next = await get();
    } catch {
      if (signal.aborted) return;
      setPending({ after });
      top.current?.scrollTo(0, 0);
      return;
    } finally {
      setBusy(false);
    }
    if (signal.aborted) return;
    setPending(undefined);
    set(next);
    after?.(next);
    setNote(`已保存 · 配置版本 ${next.revision}`);
  }

  const recovery = pending && (
    <div role="alert" className="notice error">
      变更已保存，但刷新最新权限状态失败，请点击重新加载，勿重复提交
      <button
        type="button"
        className="link"
        disabled={busy}
        onClick={() => refreshSaved(pending.after)}
      >
        仅重新加载
      </button>
    </div>
  );

  function openPreview(uid: string, preferredDs?: string) {
    setPreviewUserId(uid);
    setPreviewDatasetId(preferredDs ?? activeDatasetId);
  }

  const previewUser = s.users.find((u) => u.id === previewUserId) ?? null;

  return (
    <div className="access-v2" ref={top}>
      <div className="layout">
        <aside>
          <div className="eyebrow">系统管理</div>
          <nav>
            {TABS.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.id}
                  disabled={busy || !!pending}
                  className={tab === item.id ? "on" : ""}
                  onClick={() => go(item.id)}
                >
                  <Icon />
                  {item.label}
                </button>
              );
            })}
          </nav>
        </aside>

        <main>
          {recovery}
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

          <div className="between">
            <h1>
              {member
                ? member.id
                  ? "编辑用户"
                  : "新建用户"
                : TABS.find((t) => t.id === tab)?.label}
            </h1>
            {tab === "users" && !member && (
              <button className="primary" disabled={!!pending || busy} onClick={() => setMember(blank)}>
                ＋ 新建用户
              </button>
            )}
          </div>

          {/* RolesPanel disables its own fields so the dialog can still reload. */}
          <fieldset
            disabled={busy || (!!pending && tab !== "roles")}
            style={{ minWidth: 0 }}
          >
            {/* TAB 1: 用户 */}
            {tab === "users" &&
              (member ? (
                <MemberForm
                  state={s}
                  initial={member}
                  cancel={() => setMember(undefined)}
                  save={(account, previewAfter) =>
                    save({ account }, (next) => {
                      const saved = next.users.find(
                        (u) => u.username === account.username
                      );
                      setMember(undefined);
                      if (previewAfter && saved?.id) openPreview(saved.id);
                    })
                  }
                />
              ) : (
                <section className="card">
                  <input
                    className="space"
                    placeholder="搜索姓名、账号或角色"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                  />
                  <div className="scroll space">
                    <table>
                      <thead>
                        <tr>
                          <th>姓名 / 账号</th>
                          <th>角色</th>
                          <th>用户属性</th>
                          <th>状态</th>
                          <th>操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        {s.users
                          .filter((a) =>
                            [a.display_name, a.username, ...a.roles]
                              .join(" ")
                              .toLowerCase()
                              .includes(search.toLowerCase())
                          )
                          .map((a) => (
                            <tr key={a.id}>
                              <td>
                                <b>{a.display_name}</b>
                                <small>{a.username}</small>
                              </td>
                              <td>{labels(a.roles)}</td>
                              <td>
                                {Object.entries(a.values ?? {})
                                  .map(([k, vs]) => `${k}=${vs.join("/")}`)
                                  .join("，") || "—"}
                              </td>
                              <td>
                                <span
                                  className={
                                    "tag " + (a.active ? "green" : "red")
                                  }
                                >
                                  {a.active ? "启用" : "停用"}
                                </span>
                              </td>
                              <td>
                                <button
                                  disabled={a.id === user?.id}
                                  className="link"
                                  onClick={() => setMember(a)}
                                >
                                  编辑
                                </button>
                                {a.id && (
                                  <button
                                    className="link"
                                    onClick={() => openPreview(a.id!)}
                                  >
                                    权限预览
                                  </button>
                                )}
                              </td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              ))}

            {/* TAB 2: 角色与数据权限 */}
            {tab === "roles" && (
              <RolesPanel
                state={s}
                selected={roleNameSel}
                selectRole={setRoleNameSel}
                dataset={activeDatasetId}
                selectDataset={setDatasetId}
                preview={openPreview}
                save={save}
                busy={busy}
                recovery={recovery}
              />
            )}

            {/* TAB 3: 用户属性 */}
            {tab === "attributes" && (
              <section className="card">
                <div className="row">
                  <input
                    value={attrName}
                    onChange={(e) => setAttrName(e.target.value)}
                    placeholder="属性名称（如：region）"
                  />
                  <input
                    value={attrOptions}
                    onChange={(e) => setAttrOptions(e.target.value)}
                    placeholder="字典值用逗号分隔，留空为自由文本"
                    style={{ flex: 1, minWidth: 220 }}
                  />
                  <button
                    disabled={!attrName.trim()}
                    onClick={() =>
                      save(
                        {
                          attribute: {
                            name: attrName.trim(),
                            options: attrOptions
                              .split(/[,，]/)
                              .map((x) => x.trim())
                              .filter(Boolean),
                          },
                        },
                        () => {
                          setAttrName("");
                          setAttrOptions("");
                        }
                      )
                    }
                  >
                    {s.attributes.some((a) => a.name === attrName.trim())
                      ? "保存字典"
                      : "＋ 新建属性"}
                  </button>
                </div>
                <p className="muted space">
                  行级过滤唯一来源是用户属性（支持多值，便于将来对接 OIDC 自动同步）。
                </p>
                <div className="scroll space">
                  <table>
                    <thead>
                      <tr>
                        <th>属性名称</th>
                        <th>类型</th>
                        <th>已赋值人数</th>
                        <th>引用字段</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.attributes.map((a) => (
                        <tr key={a.name}>
                          <td>{a.name}</td>
                          <td>
                            {a.options.length
                              ? `字典（${a.options.join("、")}）`
                              : "自由文本"}
                          </td>
                          <td>
                            {
                              s.users.filter(
                                (u) => (u.values?.[a.name] ?? []).length > 0
                              ).length
                            }{" "}
                            / {s.users.length}
                          </td>
                          <td>
                            {s.policies
                              .flatMap((p) =>
                                p.filters
                                  .filter((f) => f.attribute === a.name)
                                  .map((f) => f.column)
                              )
                              .join("、") || "未引用"}
                          </td>
                          <td>
                            <button
                              className="link"
                              onClick={() => {
                                setAttrName(a.name);
                                setAttrOptions(a.options.join("，"));
                              }}
                            >
                              编辑字典
                            </button>
                            <button
                              className="link"
                              onClick={() => go("users")}
                            >
                              分配用户值
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* TAB 4: 审计日志 */}
            {tab === "audit" && (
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
            配置版本 {s.revision}
            {busy ? pending ? " · 正在重新加载…" : " · 正在保存…" : ""}
          </small>
        </main>
      </div>

      {/* 权限预览 Modal */}
      {previewUser && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="权限预览"
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 50,
            background: "rgba(15, 23, 42, 0.45)",
            display: "grid",
            placeItems: "center",
            padding: 20,
          }}
          onClick={() => setPreviewUserId(null)}
        >
          <div
            className="card"
            style={{
              width: "min(960px, 100%)",
              maxHeight: "88vh",
              overflow: "auto",
            }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="between">
              <div className="row">
                <h2>权限预览 · {previewUser.display_name}</h2>
                <select
                  aria-label="选择预览数据集"
                  value={previewDatasetId}
                  onChange={(e) => setPreviewDatasetId(e.target.value)}
                >
                  {!s.datasets.length && (
                    <option value="">暂无已登记数据集</option>
                  )}
                  {s.datasets.map((d) => (
                    <option value={d.id} key={d.id}>
                      {d.domain} / {d.name}
                    </option>
                  ))}
                </select>
              </div>
              <button
                type="button"
                className="link"
                onClick={() => setPreviewUserId(null)}
                aria-label="关闭预览"
              >
                <X />
              </button>
            </div>
            <PreviewResult
              key={`${previewUser.id}-${previewDatasetId}-${s.revision}`}
              id={previewUser.id!}
              dataset={previewDatasetId}
            />
          </div>
        </div>
      )}
    </div>
  );
}
