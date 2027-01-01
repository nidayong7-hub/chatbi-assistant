import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import {
  type Preview,
  LEVEL_LABELS,
  TIER_LABELS,
  opName,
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
    set(undefined);
    fail(false);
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
        {error ? "无法加载模拟预览，请刷新重试。" : "正在用安全护栏计算生效权限…"}
      </div>
    );
  }

  const visible = result.rows.filter((r) => r.state === "ok");

  return (
    <div className="grid space">
      <section className="card">
        <div className="between">
          <h3>身份与功能能力</h3>
          <div className="row">
            {result.tier && (
              <span className="tag">{TIER_LABELS[result.tier]}</span>
            )}
            <span className={"tag " + (result.can_export ? "green" : "gray")}>
              {result.can_export ? "允许导出" : "不可导出"}
            </span>
          </div>
        </div>
        {result.data_group_names && result.data_group_names.length > 0 && (
          <div className="chips">
            <small>所属数据权限组：</small>
            {result.data_group_names.map((gn) => (
              <span key={gn} className="tag">
                {gn}
              </span>
            ))}
          </div>
        )}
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
          <h3>模拟试跑（合成数据 · 不查业务库）</h3>
          {result.reason ? (
            <span className="tag red">拦截 / 0 行</span>
          ) : (
            <span className="tag green">允许访问</span>
          )}
        </div>
        {result.reason ? (
          <div className="box error">{result.reason}</div>
        ) : result.warning ? (
          <div className="box amber">{result.warning}</div>
        ) : (
          <>
            <div>
              <span className="num">{visible.length}</span>
              <small> / {result.rows.length} 条合成样本可见</small>
            </div>
            <div className="scroll space">
              <table>
                <thead>
                  <tr>
                    <th>样本</th>
                    {result.columns?.map((c) => (
                      <th key={c}>{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {visible.map((r) => (
                    <tr key={r.index}>
                      <td>#{r.index}</td>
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
        <h3>生效规则拆解</h3>
        <div className="trail">
          <b>行级范围（多组取并集）</b>
          {result.grants?.length ? (
            result.grants.map((g, idx) => {
              const gName = g.group_name || g.role;
              return (
                <p key={`${g.group_id ?? gName}-${idx}`}>
                  <b>{gName}</b> ·{" "}
                  {g.mode === "all_rows"
                    ? g.absent_columns_allowed
                      ? "全部行（该表不含过滤字段，按组策略默认放行）"
                      : "全部行"
                    : g.mode === "empty"
                      ? g.missing_attrs.length
                        ? `缺少标签「${g.missing_attrs.join("、")}」（受控返回 0 行）`
                        : "受控空范围（0 行）"
                      : g.terms
                          .map((t) => `${t.column} ∈ ${t.values.join("、")}`)
                          .join(" 且 ")}
                </p>
              );
            })
          ) : (
            <p>暂无命中权限组</p>
          )}
        </div>

        <div className="trail">
          <b>敏感列保护（普通列默认可见，多组取最严）</b>
          {result.protection?.length ? (
            result.protection.map((x) => (
              <p key={x.column + x.action}>
                <code>{x.column}</code> ·{" "}
                <span className={"tag " + (x.action === "deny" ? "red" : "amber")}>
                  {LEVEL_LABELS[x.action] ?? x.action}
                </span>
              </p>
            ))
          ) : (
            <p>该表所有列均明文可见</p>
          )}
        </div>

        {result.unreviewed_columns && result.unreviewed_columns.length > 0 && (
          <div className="trail">
            <b>新增列提醒（不阻断访问）</b>
            <p>
              待确认敏感分级：{result.unreviewed_columns.join("、")}
            </p>
          </div>
        )}

        {result.guarded_sql && (
          <div className="trail">
            <b>护栏改写 SQL（模拟）</b>
            <pre className="sql-preview">{result.guarded_sql}</pre>
          </div>
        )}
      </section>
    </div>
  );
}
