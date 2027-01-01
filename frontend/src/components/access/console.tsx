"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { Eye, ShieldCheck, Tags, Users, X } from "lucide-react";
import { ApiError, USE_MOCK, apiFetch, getSessionSignal } from "@/lib/api";
import { isAdminUser } from "@/lib/authz";
import { useApp } from "@/components/providers/app-provider";
import {
  type Account,
  type State,
  attrDisplayName,
  blankAccount,
  identityLabel,
} from "./model";
import { MemberDialog } from "./account";
import { DataGroupsPanel } from "./groups";
import { PreviewResult } from "./preview";
import "./access.css";

type TabId = "users" | "groups" | "settings";

const TABS: { id: TabId; label: string; icon: typeof Users }[] = [
  { id: "users", label: "成员管理", icon: Users },
  { id: "groups", label: "数据权限组", icon: ShieldCheck },
  { id: "settings", label: "标签字典与日志", icon: Tags },
];

const getAccessState = () =>
  apiFetch<State>("/access", { cache: "no-store", signal: getSessionSignal() });

function errorMessage(e: unknown) {
  return e instanceof ApiError &&
    typeof e.rawDetail === "string" &&
    e.status < 500
    ? e.rawDetail
    : "请求未完成，请检查输入和服务连接。";
}

function parseTab(raw: string | null): TabId {
  if (raw === "groups" || raw === "roles") return "groups";
  if (raw === "settings" || raw === "attributes" || raw === "audit") {
    return "settings";
  }
  return "users";
}

export function AccessConsole({ initial }: { initial?: TabId }) {
  const { user, activeTenant } = useApp();
  const searchParams = useSearchParams();
  const queryTab = searchParams.get("tab");
  const [state, setState] = useState<State>();
  const [tab, setTab] = useState<TabId>(initial ?? parseTab(queryTab));
  const [editingMember, setEditingMember] = useState<Account>();
  const [selectedGroupId, setSelectedGroupId] = useState("");
  const [search, setSearch] = useState("");

  // Attribute form state
  const [attrName, setAttrName] = useState("");
  const [attrLabel, setAttrLabel] = useState("");
  const [attrOptions, setAttrOptions] = useState("");

  // Preview drawer state
  const [previewUserId, setPreviewUserId] = useState<string | null>(null);
  const [previewDatasetId, setPreviewDatasetId] = useState("");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const topRef = useRef<HTMLDivElement>(null);

  const admin = isAdminUser(user);

  useEffect(() => {
    if (queryTab) setTab(parseTab(queryTab));
  }, [queryTab]);

  useEffect(() => {
    if (!admin || USE_MOCK) return;
    let alive = true;
    setState(undefined);
    setError("");
    setNote("");
    setEditingMember(undefined);
    setSelectedGroupId("");
    setPreviewUserId(null);
    getAccessState()
      .then((v) => {
        if (alive) setState(v);
      })
      .catch((e) => {
        if (alive) setError(errorMessage(e));
      });
    return () => {
      alive = false;
    };
  }, [admin, user?.id, activeTenant?.id]);

  const groupNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const g of state?.data_groups ?? []) map.set(g.id, g.name);
    return map;
  }, [state?.data_groups]);

  const groupReqAttrsMap = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const g of state?.data_groups ?? []) {
      map.set(g.id, g.required_attributes);
    }
    return map;
  }, [state?.data_groups]);

  if (USE_MOCK || !admin) {
    return (
      <div className="p-8">
        {USE_MOCK
          ? "请在连接后端的环境配置用户与权限。"
          : "需要租户管理员权限。"}
      </div>
    );
  }
  if (!state) {
    return <div className="p-8">{error || "正在加载用户与权限…"}</div>;
  }

  const s = state;
  const activePreviewDsId =
    s.datasets.find((d) => d.id === previewDatasetId)?.id ??
    s.datasets[0]?.id ??
    "";
  const driftDatasets = s.datasets.filter(
    (d) => d.unreviewed_columns.length > 0 || d.rebound
  );

  function go(next: TabId) {
    setTab(next);
    setError("");
    setNote("");
    topRef.current?.scrollTo(0, 0);
  }

  async function save(
    body: object,
    after?: (next: State) => void,
    onError?: (msg: string) => void
  ) {
    setBusy(true);
    setError("");
    setNote("");
    try {
      await apiFetch("/access", {
        method: "PUT",
        body: JSON.stringify({ revision: s.revision, ...body }),
      });
      const next = await getAccessState();
      setState(next);
      setNote("已保存并立即生效（受影响成员的会话将按安全策略刷新）。");
      after?.(next);
    } catch (e) {
      const msg = errorMessage(e);
      if (onError) onError(msg);
      else setError(msg);
    } finally {
      setBusy(false);
    }
  }

  function openPreview(userId?: string) {
    const targetId =
      userId ??
      s.users.find((u) => u.active && u.tier !== "admin")?.id ??
      s.users[0]?.id ??
      null;
    setPreviewUserId(targetId);
    if (!previewDatasetId && s.datasets[0]) {
      setPreviewDatasetId(s.datasets[0].id);
    }
  }

  const kw = search.trim().toLowerCase();
  const filteredUsers = s.users.filter((u) => {
    if (!kw) return true;
    const gNames = u.groups
      .map((gid) => groupNameMap.get(gid) ?? gid)
      .join(" ");
    return (
      u.username.toLowerCase().includes(kw) ||
      u.display_name.toLowerCase().includes(kw) ||
      gNames.toLowerCase().includes(kw)
    );
  });

  return (
    <div className="access-v2" ref={topRef}>
      <div className="layout">
        <aside>
          <p className="eyebrow">权限治理 V3</p>
          <nav>
            {TABS.map((t) => {
              const Icon = t.icon;
              return (
                <button
                  key={t.id}
                  type="button"
                  className={tab === t.id ? "on" : ""}
                  onClick={() => go(t.id)}
                >
                  <Icon size={16} />
                  <span>{t.label}</span>
                </button>
              );
            })}
          </nav>

          <div className="sidebar-guide">
            <b>三步理清权限</b>
            <small>1. 成员选 1 个功能身份（管理员/分析师/普通成员）</small>
            <small>2. 权限组按主题域一键配行过滤与敏感列脱敏</small>
            <small>3. 给成员贴数据标签，随时点「模拟视角」验真</small>
          </div>
        </aside>

        <main>
          <div className="between">
            <div>
              <h1>用户与数据权限</h1>
              <small>
                功能身份（单选）与数据权限组（多选）彻底分离 · 租户管理员默认可看本租户全部已建模表
              </small>
            </div>
            <div className="row">
              <button
                type="button"
                onClick={() => openPreview()}
                disabled={s.users.length === 0}
              >
                <Eye size={15} />
                <span>模拟成员视角</span>
              </button>
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => setEditingMember(blankAccount)}
              >
                + 新建成员
              </button>
            </div>
          </div>

          {error && <div className="box error">{error}</div>}
          {note && <div className="box green-box">{note}</div>}

          {/* Non-blocking schema drift / rebind reminder */}
          {driftDatasets.length > 0 && (
            <div className="box amber drift-banner">
              <div className="between">
                <div>
                  <b>发现 {driftDatasets.length} 张表有结构变更或新增列待确认敏感分级（不阻断管理员浏览）：</b>
                  <small>
                    {driftDatasets
                      .slice(0, 3)
                      .map(
                        (d) =>
                          `${d.name}${
                            d.unreviewed_columns.length
                              ? `（新增：${d.unreviewed_columns.join("、")}）`
                              : "（物理绑定已变更）"
                          }`
                      )
                      .join("；")}
                  </small>
                </div>
                <div className="row">
                  {driftDatasets.slice(0, 2).map((d) => (
                    <button
                      key={d.id}
                      type="button"
                      disabled={busy}
                      onClick={() =>
                        save({ ack_columns: { dataset_id: d.id } })
                      }
                    >
                      确认「{d.name}」
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* TAB 1: MEMBERS */}
          {tab === "users" && (
            <section className="card">
              <div className="between">
                <div>
                  <h2>成员列表（{filteredUsers.length}）</h2>
                  <small>
                    点击「编辑」在同一弹窗完成功能身份、数据权限组与所需数据标签配置。
                  </small>
                </div>
                <input
                  value={search}
                  placeholder="搜索姓名、账号或数据权限组…"
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>

              <div className="scroll space">
                <table>
                  <thead>
                    <tr>
                      <th>成员</th>
                      <th>功能身份</th>
                      <th>数据权限组</th>
                      <th>数据标签</th>
                      <th>状态</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredUsers.map((u) => {
                      const isSelf = u.id === user?.id;
                      const reqAttrs = new Set<string>();
                      for (const gid of u.groups) {
                        for (const a of groupReqAttrsMap.get(gid) ?? []) {
                          reqAttrs.add(a);
                        }
                      }
                      const missingAttrs =
                        u.tier === "admin"
                          ? []
                          : Array.from(reqAttrs).filter(
                              (a) => !(u.values[a] && u.values[a].length > 0)
                            );
                      const labelEntries = Object.entries(u.values);

                      return (
                        <tr key={u.id ?? u.username}>
                          <td>
                            <div className="row">
                              <span className="avatar">
                                {(u.display_name || u.username).slice(0, 1)}
                              </span>
                              <div>
                                <b>{u.display_name}</b>
                                {isSelf && <span className="tag gray">当前账号</span>}
                                <small>{u.username}</small>
                              </div>
                            </div>
                          </td>
                          <td>
                            <span
                              className={
                                "tag " +
                                (u.tier === "admin"
                                  ? "green"
                                  : u.tier === "analyst"
                                    ? ""
                                    : "gray")
                              }
                            >
                              {identityLabel(u)}
                            </span>
                          </td>
                          <td>
                            {u.tier === "admin" && u.groups.length === 0 ? (
                              <span className="tag green">默认全量已建模表</span>
                            ) : u.groups.length > 0 ? (
                              <div className="chips">
                                {u.groups.map((gid) => (
                                  <span key={gid} className="tag">
                                    {groupNameMap.get(gid) ?? gid}
                                  </span>
                                ))}
                              </div>
                            ) : (
                              <span className="tag amber">未加入任何权限组</span>
                            )}
                          </td>
                          <td>
                            <div className="chips">
                              {labelEntries.map(([k, vals]) => (
                                <span key={k} className="tag gray">
                                  {k}={vals.join("/")}
                                </span>
                              ))}
                              {missingAttrs.map((ma) => (
                                <span
                                  key={ma}
                                  className="tag amber"
                                  title="所选数据权限组要求该标签，未填将返回 0 行"
                                >
                                  缺 {ma}（0 行）
                                </span>
                              ))}
                              {labelEntries.length === 0 &&
                                missingAttrs.length === 0 && (
                                  <small>—</small>
                                )}
                            </div>
                          </td>
                          <td>
                            <span
                              className={"tag " + (u.active ? "green" : "red")}
                            >
                              {u.active ? "启用" : "停用"}
                            </span>
                          </td>
                          <td>
                            <div className="row">
                              <button
                                type="button"
                                className="link"
                                onClick={() => openPreview(u.id)}
                              >
                                权限模拟
                              </button>
                              <button
                                type="button"
                                className="link"
                                disabled={isSelf || busy}
                                title={
                                  isSelf ? "不能修改当前登录账号自身权限" : "编辑成员"
                                }
                                onClick={() => setEditingMember(u)}
                              >
                                编辑
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {/* TAB 2: DATA GROUPS */}
          {tab === "groups" && (
            <DataGroupsPanel
              state={s}
              selectedId={selectedGroupId}
              onSelect={setSelectedGroupId}
              busy={busy}
              onSave={save}
              onOpenPreview={() => openPreview()}
            />
          )}

          {/* TAB 3: ATTRIBUTE DICTIONARY & AUDIT LOG */}
          {tab === "settings" && (
            <div className="space">
              <section className="card space">
                <div className="between">
                  <div>
                    <h2>数据标签字典（行级过滤取值源 · 兼容 OIDC 同步）</h2>
                    <small>
                      先在此定义标签及候选项，再在「数据权限组」绑定过滤字段、在「成员管理」给成员贴值。
                    </small>
                  </div>
                </div>

                <div className="attr-form-row">
                  <div className="field">
                    <small>标签标识（英文键）</small>
                    <input
                      value={attrName}
                      disabled={busy}
                      placeholder="如 belong_city"
                      onChange={(e) => setAttrName(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <small>中文名称</small>
                    <input
                      value={attrLabel}
                      disabled={busy}
                      placeholder="如 所属地市"
                      onChange={(e) => setAttrLabel(e.target.value)}
                    />
                  </div>
                  <div className="field attr-opts-input">
                    <small>候选项（逗号分隔，留空则允许任意值）</small>
                    <input
                      value={attrOptions}
                      disabled={busy}
                      placeholder="深圳市, 珠海市, 广州市"
                      onChange={(e) => setAttrOptions(e.target.value)}
                    />
                  </div>
                  <button
                    type="button"
                    className="primary"
                    disabled={busy || !attrName.trim()}
                    onClick={() => {
                      const opts = Array.from(
                        new Set(
                          attrOptions
                            .split(/[,，\n]+/)
                            .map((x) => x.trim())
                            .filter(Boolean)
                        )
                      );
                      save(
                        {
                          attribute: {
                            name: attrName.trim(),
                            label: attrLabel.trim(),
                            options: opts,
                          },
                        },
                        () => {
                          setAttrName("");
                          setAttrLabel("");
                          setAttrOptions("");
                        }
                      );
                    }}
                  >
                    保存标签
                  </button>
                </div>

                <div className="scroll">
                  <table>
                    <thead>
                      <tr>
                        <th>标签</th>
                        <th>候选项</th>
                        <th>正在使用该标签的数据权限组</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.attributes.map((a) => (
                        <tr key={a.name}>
                          <td>
                            <b>{attrDisplayName(a.name, s.attributes)}</b>
                          </td>
                          <td className="wrap-cell">
                            {a.options.length > 0
                              ? a.options.slice(0, 12).join("、") +
                                (a.options.length > 12
                                  ? ` 等 ${a.options.length} 项`
                                  : "")
                              : "不限候选项"}
                          </td>
                          <td>
                            {a.used_by_groups.length > 0 ? (
                              <div className="chips">
                                {a.used_by_groups.map((gn) => (
                                  <span key={gn} className="tag">
                                    {gn}
                                  </span>
                                ))}
                              </div>
                            ) : (
                              <small>暂未被权限组引用</small>
                            )}
                          </td>
                          <td>
                            <div className="row">
                              <button
                                type="button"
                                className="link"
                                onClick={() => {
                                  setAttrName(a.name);
                                  setAttrLabel(a.label);
                                  setAttrOptions(a.options.join(", "));
                                }}
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                className="link"
                                disabled={busy || a.used_by_groups.length > 0}
                                onClick={() =>
                                  save({ delete_attribute: a.name })
                                }
                              >
                                删除
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                      {s.attributes.length === 0 && (
                        <tr>
                          <td colSpan={4}>
                            <small>暂无自定义数据标签</small>
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>

              <section className="card space">
                <h2>最近权限变更记录（版本 v{s.revision}）</h2>
                <div className="scroll">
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
                        <tr key={`${c.revision}-${c.at}`}>
                          <td>v{c.revision}</td>
                          <td>{new Date(c.at).toLocaleString("zh-CN")}</td>
                          <td>{c.actor}</td>
                          <td>
                            <span className="tag gray">{c.action}</span>
                          </td>
                          <td>{c.target}</td>
                        </tr>
                      ))}
                      {s.changes.length === 0 && (
                        <tr>
                          <td colSpan={5}>
                            <small>暂无变更记录</small>
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
          )}

          {/* LIVE SIMULATION PANEL */}
          {previewUserId && (
            <section className="card preview-panel">
              <div className="between">
                <div>
                  <h2>权限模拟验证</h2>
                  <small>
                    选择任意成员与数据集，使用真实 SQL AST 护栏在合成样本上试跑，不连接业务库。
                  </small>
                </div>
                <button
                  type="button"
                  onClick={() => setPreviewUserId(null)}
                  aria-label="关闭模拟面板"
                >
                  <X size={16} />
                  <span>关闭</span>
                </button>
              </div>
              <div className="row space">
                <select
                  value={previewUserId}
                  onChange={(e) => setPreviewUserId(e.target.value)}
                >
                  {s.users.map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.display_name}（{u.username} · {identityLabel(u)}）
                    </option>
                  ))}
                </select>
                <select
                  value={activePreviewDsId}
                  onChange={(e) => setPreviewDatasetId(e.target.value)}
                >
                  {s.datasets.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.domain} · {d.name}
                    </option>
                  ))}
                </select>
              </div>
              <PreviewResult id={previewUserId} dataset={activePreviewDsId} />
            </section>
          )}
        </main>
      </div>

      {editingMember && (
        <MemberDialog
          value={editingMember}
          state={s}
          busy={busy}
          onClose={() => setEditingMember(undefined)}
          onSave={(payload, onErr) =>
            save(
              payload,
              () => setEditingMember(undefined),
              onErr
            )
          }
        />
      )}
    </div>
  );
}
