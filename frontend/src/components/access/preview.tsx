import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import {
  type Preview,
  TIER_LABELS,
  labels,
  levels,
  opName,
  roleLabel,
} from "./model";

export function PreviewResult({
  id,
  dataset,
}: {
  id: string;
  dataset: string;
}) {
  const [result, set] = useState<Preview>();
  const [error, fail] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    apiFetch<Preview>(
      `/access/preview/${encodeURIComponent(id)}${
        dataset ? `?dataset=${encodeURIComponent(dataset)}` : ""
      }`,
      { signal: abort.signal }
    )
      .then((v) => {
        if (!abort.signal.aborted) set(v);
      })
      .catch(() => {
        if (!abort.signal.aborted) fail(true);
      });
    return () => abort.abort();
  }, [id, dataset]);

  if (!result) {
    return (
      <div className="box">
        {error ? "无法加载预览，请刷新重试。" : "正在计算权限…"}
      </div>
    );
  }

  const visible = result.rows.filter((r) => r.state === "ok");

  return (
    <div className="grid space">
      <section className="card">
        <div className="between">
          <h3>有效档位与功能</h3>
          <div className="row">
            {result.tier && (
              <span className="tag">{TIER_LABELS[result.tier]}</span>
            )}
            <span className={"tag " + (result.can_export ? "green" : "gray")}>
              {result.can_export ? "允许导出" : "不可导出"}
            </span>
          </div>
        </div>
        <div className="chips space">
          {Object.keys(result.operations).map((op) => (
            <span key={op} className="tag gray">
              {opName(op)}
            </span>
          ))}
          {!Object.keys(result.operations).length && <small>无可用操作</small>}
        </div>

        <hr />
        <div className="between">
          <h3>模拟可见记录</h3>
          {result.reason ? (
            <span className="tag red">拒绝 / 0 行</span>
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
            <div>
              <span className="num">{visible.length}</span>
              <small> / {result.rows.length} 条合成记录可见</small>
            </div>
            <div className="scroll space">
              <table>
                <thead>
                  <tr>
                    <th>序号</th>
                    {result.columns?.map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {visible.map((r) => (
                    <tr key={r.index}>
                      <td>{r.index}</td>
                      {r.values?.map((v, i) => (
                        <td key={i}>{v ?? "—"}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      <section className="card">
        <h3>授权来源明细</h3>
        <div className="trail">
          <b>行级规则（多角色取并集）</b>
          {result.grants?.length ? (
            result.grants.map((g) => (
              <p key={g.role}>
                {roleLabel(g.role)} ·{" "}
                {g.mode === "all_rows"
                  ? "全部行"
                  : g.mode === "empty"
                    ? `缺少属性「${g.missing_attrs.join("、")}」（该角色 0 行）`
                    : g.terms
                        .map((t) => `${t.column} ∈ ${t.values.join("、")}`)
                        .join(" 且 ")}
              </p>
            ))
          ) : (
            <p>暂无规则</p>
          )}
        </div>
        <div className="trail">
          <b>列级保护（多角色取最严）</b>
          {result.protection?.length ? (
            result.protection.map((x) => (
              <p key={x.column + x.action}>
                {x.column} · {levels[x.action] ?? x.action}
              </p>
            ))
          ) : (
            <p>全部可见</p>
          )}
          {!!result.unclassified_columns?.length && (
            <small>
              待分类新增列（默认不可见）：
              {result.unclassified_columns.join("、")}
            </small>
          )}
        </div>
        <div className="trail">
          <b>操作来源</b>
          {Object.entries(result.operations).map(([op, roles]) => (
            <p key={op}>
              {opName(op)} ← {labels(roles)}
            </p>
          ))}
        </div>
      </section>
    </div>
  );
}
