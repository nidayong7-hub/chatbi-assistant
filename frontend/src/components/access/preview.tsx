import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { type Preview, levels, opName, roleName, labels } from "./model";

export function Result({ id, dataset }: { id: string; dataset: string }) {
  const [result, set] = useState<Preview>();
  const [error, fail] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    apiFetch<Preview>(
      "/access/preview/" + id + (dataset ? "?dataset=" + dataset : ""),
      { signal: abort.signal },
    )
      .then((v) => {
        if (!abort.signal.aborted) set(v);
      })
      .catch(() => {
        if (!abort.signal.aborted) fail(true);
      });
    return () => abort.abort();
  }, [id, dataset]);
  if (!result)
    return (
      <div className="card">
        {error ? "无法加载预览，请刷新重试。" : "正在计算权限…"}
      </div>
    );
  const visible = result.rows.filter((r) => r.state === "ok");
  const blocked = result.rows.filter((r) => r.state === "deny");
  function trail(title: string, content: React.ReactNode) {
    return (
      <div className="trail">
        <b>{title}</b>
        {content}
      </div>
    );
  }
  function rules(items: Preview["grants"]) {
    return items?.length ? (
      items.map((g) => (
        <p key={g.role}>
          {roleName(g.role)} ·{" "}
          {g.groups
            .map((group) =>
              group
                .map((t) => t.column + " ∈ " + t.values.join("、"))
                .join(" 且 "),
            )
            .join(" 或 ") || "全部记录"}
        </p>
      ))
    ) : (
      <p>暂无规则</p>
    );
  }
  return (
    <div className="grid space">
      <section className="card">
        <h2>可用菜单</h2>
        <div className="chips">
          {Object.keys(result.operations).map((op) => (
            <span key={op} className="tag">
              {opName(op)}
            </span>
          ))}
          {!Object.keys(result.operations).length && <small>无可用菜单</small>}
        </div>
        <hr />
        <div className="between">
          <h2>可见记录</h2>
          {result.reason ? (
            <span className="tag red">拒绝访问</span>
          ) : (
            <span className="tag green">已授权</span>
          )}
        </div>
        {result.reason ? (
          <div className="box error">{result.reason}</div>
        ) : result.warning ? (
          <div className="box">{result.warning}</div>
        ) : (
          <>
            <div className="between">
              <div>
                <span className="num">{visible.length}</span>
                <small> / {result.rows.length} 条模拟记录可见</small>
              </div>
              {!!blocked.length && (
                <span className="tag red">显式禁止 {blocked.length} 条</span>
              )}
            </div>
            <div className="bar">
              {result.rows.map((r) => (
                <i key={r.index} className={r.state} />
              ))}
            </div>
            <small>仅用合成样本验证配置，不读取真实业务明细。</small>
            <div className="scroll space">
              <table>
                <thead>
                  <tr>
                    <th>序号</th>
                    {result.columns?.map((c) => <th key={c}>{c}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {visible.map((r) => (
                    <tr key={r.index}>
                      <td>{r.index}</td>
                      {r.values?.map((v, i) => <td key={i}>{v ?? "—"}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <details>
              <summary>查看逐条判定</summary>
              {result.rows.map((r) => (
                <div className="row space" key={r.index}>
                  <small>样本 {r.index}</small>
                  <span
                    className={
                      "tag " +
                      (r.state === "ok"
                        ? "green"
                        : r.state === "deny"
                          ? "red"
                          : "gray")
                    }
                  >
                    {{ ok: "允许", deny: "禁止", out: "范围外" }[r.state]}
                  </span>
                  {r.state === "out" ? "未满足允许条件" : labels(r.hit)}
                  {r.state === "deny" && " → " + labels(r.blocked) + " 禁止"}
                </div>
              ))}
            </details>
          </>
        )}
      </section>
      <section className="card">
        <div className="between">
          <h2>授权来源</h2>
          <span className="tag gray">当前配置</span>
        </div>
        {trail(
          "菜单与操作",
          Object.entries(result.operations).map(([op, roles]) => (
            <p key={op}>
              {opName(op)} ← {labels(roles)}
            </p>
          )),
        )}
        {trail(
          "业务域与行级范围",
          <>
            {rules(result.grants)}
            <small>{result.policies?.join("、")}</small>
          </>,
        )}
        {trail("显式禁止优先", rules(result.bans))}
        {trail(
          "列级保护",
          <>
            {result.grants?.map((g) => (
              <p key={g.role}>
                {g.columns && Object.keys(g.columns).length > 0 && (
                  <>
                    {g.role} ·{" "}
                    {Object.entries(g.columns)
                      .map(([k, v]) => k + " " + levels[v])
                      .join(" · ")}
                  </>
                )}
              </p>
            ))}
            {result.protection?.map((x) => (
              <small key={x.column + x.action}>
                {x.column} ·{" "}
                {x.action === "mask_hash" ? "哈希脱敏" : levels[x.action]}
              </small>
            ))}
          </>,
        )}
        {trail(
          "最终结果",
          <p>
            {result.reason ??
              result.warning ??
              "允许查看 " + visible.length + " 条模拟记录"}
          </p>,
        )}
      </section>
    </div>
  );
}
