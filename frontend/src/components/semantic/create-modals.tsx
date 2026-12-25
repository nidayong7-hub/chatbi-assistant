"use client";

import * as React from "react";
import { ArrowRight, Compass, Shield } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { useApp } from "@/components/providers/app-provider";
import type {
  BusinessRuleType,
  DimensionType,
  DomainKey,
  MetricStatus,
  SemanticDimension,
} from "@/types/contracts";

// -------------------- Dimension Detail Sheet --------------------
export function DimensionDetailSheet({
  dimension,
  onClose,
}: {
  dimension: SemanticDimension | null;
  onClose: () => void;
}) {
  const { openMetricDrawer } = useApp();

  return (
    <Sheet open={Boolean(dimension)} onOpenChange={(o) => !o && onClose()}>
      <SheetContent widthClass="w-[640px]" aria-describedby={undefined}>
        <SheetHeader>
          <SheetTitle className="flex flex-wrap items-center gap-2 text-[15px] font-bold text-cb-text">
            {dimension && (
              <>
                <Compass className="h-4 w-4 text-cb-indigo" />
                <span>{dimension.name}</span>
                <span className="font-mono text-[12px] font-normal text-cb-text-3">
                  {dimension.code}
                </span>
                <TrustBadge variant="indigo">{dimension.domain}</TrustBadge>
                {dimension.pgTrgmLocal && (
                  <TrustBadge variant="emerald">pg_trgm 本地匹配</TrustBadge>
                )}
              </>
            )}
          </SheetTitle>
        </SheetHeader>

        {dimension && (
          <div className="flex flex-1 flex-col gap-3 overflow-y-auto bg-cb-bg p-4 sm:px-[18px]">
            <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5 text-[13px] leading-relaxed text-cb-text-2">
              {dimension.desc}
              <div className="mt-2 font-mono text-[11.5px] text-cb-indigo">
                物理映射：{dimension.table} · {dimension.column}
              </div>
            </div>

            {dimension.hierarchy.length > 0 && (
              <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
                <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                  时间粒度 / 下钻层级路径
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {dimension.hierarchy.map((node, i) => (
                    <React.Fragment key={node}>
                      <span className="rounded-md border border-cb-indigo-border bg-cb-indigo-bg px-2.5 py-1 text-[11.5px] font-semibold text-cb-indigo">
                        {node}
                      </span>
                      {i < dimension.hierarchy.length - 1 && (
                        <ArrowRight className="h-3.5 w-3.5 text-cb-text-4" />
                      )}
                    </React.Fragment>
                  ))}
                </div>
              </div>
            )}

            <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
              <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                枚举值字典与同义词（{dimension.enumValues.length}）
              </div>
              {dimension.enumValues.length === 0 ? (
                <div className="text-[12px] text-cb-text-3">暂无预设枚举值</div>
              ) : (
                <div className="overflow-hidden rounded-lg border border-cb-border">
                  <table className="w-full border-collapse text-[12px]">
                    <thead>
                      <tr className="bg-cb-bg text-left text-cb-text-3">
                        <th className="px-3 py-2 font-semibold">标准编码</th>
                        <th className="px-3 py-2 font-semibold">中文名</th>
                        <th className="px-3 py-2 font-semibold">口语别名</th>
                        <th className="px-3 py-2 font-semibold">说明</th>
                      </tr>
                    </thead>
                    <tbody>
                      {dimension.enumValues.map((ev) => (
                        <tr key={ev.code} className="border-t border-slate-100">
                          <td className="px-3 py-2 font-mono text-cb-indigo">
                            {ev.code}
                          </td>
                          <td className="px-3 py-2 font-medium text-cb-text">
                            {ev.label}
                          </td>
                          <td className="px-3 py-2 text-cb-text-2">{ev.alias}</td>
                          <td className="px-3 py-2 text-cb-text-3">{ev.note}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            <div className="rounded-[10px] border border-cb-border bg-cb-surface p-3.5">
              <div className="mb-2 text-[12.5px] font-bold text-cb-text">
                关联指标（点击查看口径抽屉）
              </div>
              <div className="flex flex-wrap gap-1.5">
                {dimension.linkedMetrics.map((mc) => (
                  <button
                    key={mc}
                    type="button"
                    onClick={() => {
                      onClose();
                      openMetricDrawer(mc);
                    }}
                    className="rounded-full border border-cb-primary-border bg-cb-primary-soft px-2.5 py-1 font-mono text-[11.5px] font-semibold text-cb-primary hover:bg-blue-100"
                  >
                    {mc} ↗
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

// -------------------- Metric / Dimension / Rule / Golden SQL Create Modal --------------------
export type CreateModalMode =
  | "metrics"
  | "dimensions"
  | "business_rules"
  | "golden_sqls"
  | null;

export function SemanticCreateModal({
  mode,
  onClose,
}: {
  mode: CreateModalMode;
  onClose: () => void;
}) {
  const { setMetrics, setDimensions, setRules, setGoldenSqls, toast } = useApp();

  // Common form state
  const [name, setName] = React.useState("");
  const [code, setCode] = React.useState("");
  const [domain, setDomain] = React.useState("销售分析域");
  const [table, setTable] = React.useState("dw_sales.dws_sales_order_day");
  const [desc, setDesc] = React.useState("");
  const [sqlExpr, setSqlExpr] = React.useState("");
  const [status, setStatus] = React.useState<MetricStatus>("草稿");
  const [noEgress, setNoEgress] = React.useState(false);
  const [dimType, setDimType] = React.useState<DimensionType>("enum");
  const [ruleType, setRuleType] =
    React.useState<BusinessRuleType>("default_filter");
  const [priority, setPriority] = React.useState<"P0 强制" | "P1 高" | "P2 中">(
    "P1 高"
  );
  const [synonymsText, setSynonymsText] = React.useState("");

  React.useEffect(() => {
    if (mode) {
      setName("");
      setCode("");
      setDesc("");
      setSqlExpr("");
      setSynonymsText("");
      setNoEgress(false);
      setStatus("草稿");
    }
  }, [mode]);

  const titles: Record<Exclude<CreateModalMode, null>, string> = {
    metrics: "新建语义指标定义",
    dimensions: "新建下钻维度",
    business_rules: "新建业务规则",
    golden_sqls: "新建标准问答 (Golden SQL)",
  };

  const handleSave = () => {
    const today = new Date().toISOString().slice(0, 10);
    if (!name.trim()) {
      toast("请填写名称或权威问法");
      return;
    }
    const domainKey: DomainKey = domain === "财务域" ? "finance" : "sales";
    const syns = synonymsText
      .split(/[,，、]/)
      .map((s) => s.trim())
      .filter(Boolean);

    if (mode === "metrics") {
      const mCode =
        code.trim().toLowerCase().replace(/[^a-z0-9_]/g, "_") ||
        `custom_metric_${Date.now().toString().slice(-4)}`;
      setMetrics((prev) => [
        {
          code: mCode,
          aliases: [],
          name: name.trim(),
          domain,
          domainKey,
          status,
          version: "v1.0",
          noEgress,
          unit: "万元",
          table,
          timeField: "order_date",
          timeDesc: "新建自定义口径",
          synonyms: syns,
          bizDef: desc.trim() || "新建业务指标口径说明",
          formula: desc.trim() || sqlExpr.trim(),
          expr: sqlExpr.trim() || "SUM(paid_amt)",
          defaultFilter: "order_status NOT IN ('test', 'canceled')",
          dims: ["大区", "城市", "订单日期"],
          owner: "王明",
          team: "商业分析组",
          updatedAt: today,
          changeNote: "通过语义层工作台新建",
          confusedWith: [],
          goldenSqls: [],
          sampleSeries: [],
        },
        ...prev,
      ]);
      toast(`已新建指标「${name.trim()}」`);
    } else if (mode === "dimensions") {
      const dCode =
        code.trim().toLowerCase().replace(/[^a-z0-9_]/g, "_") ||
        `dim_${Date.now().toString().slice(-4)}`;
      setDimensions((prev) => [
        {
          code: dCode,
          name: name.trim(),
          domain,
          type: dimType,
          table,
          column: code.trim() || dCode,
          synonyms: syns,
          hierarchy:
            dimType === "hierarchy" ? ["大区", "城市", name.trim()] : [],
          allowGroup: true,
          allowFilter: true,
          pgTrgmLocal: true,
          trgmThreshold: 0.45,
          noEgressEntity: noEgress,
          desc: desc.trim() || "新建语义维度定义",
          enumValues: [],
          linkedMetrics: ["net_sales_rev"],
          owner: "王明",
          updatedAt: today,
        },
        ...prev,
      ]);
      toast(`已新建维度「${name.trim()}」`);
    } else if (mode === "business_rules") {
      setRules((prev) => [
        {
          id: `BR-${String(prev.length + 1).padStart(3, "0")}`,
          name: name.trim(),
          type: ruleType,
          domain,
          priority,
          enabled: true,
          triggers: syns.length > 0 ? syns : [name.trim()],
          desc: desc.trim() || "新建域级业务规则",
          sqlExpr: sqlExpr.trim() || "is_deleted = 0",
          owner: "王明",
          updatedAt: today,
        },
        ...prev,
      ]);
      toast(`已新建业务规则「${name.trim()}」`);
    } else if (mode === "golden_sqls") {
      setGoldenSqls((prev) => [
        {
          id: `GS-${String(prev.length + 1).padStart(3, "0")}`,
          question: name.trim(),
          variants: syns,
          domain,
          domainKey,
          metricCodes: ["net_sales_rev"],
          source: "人工录入",
          status: "待复核",
          hits: 0,
          verifiedAt: "待回归验证",
          author: "王明",
          sql:
            sqlExpr.trim() ||
            "SELECT city_name, ROUND(SUM(paid_amt)/10000.0, 2) FROM dw_sales.dws_sales_order_day WHERE region_code = 'EAST_CN' GROUP BY city_name;",
        },
        ...prev,
      ]);
      toast(`已新建标准问答「${name.trim()}」`);
    }
    onClose();
  };

  return (
    <Dialog open={Boolean(mode)} onOpenChange={(o) => !o && onClose()}>
      <DialogContent widthClass="w-[600px]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="text-[15px] font-bold text-cb-text">
            {mode ? titles[mode] : "新建语义资产"}
          </DialogTitle>
        </DialogHeader>

        <div className="flex flex-1 flex-col gap-3 overflow-y-auto bg-cb-surface px-[18px] py-4 text-[13px]">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                {mode === "golden_sqls" ? "权威问法 *" : "中文名称 *"}
              </label>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={
                  mode === "golden_sqls"
                    ? "如：统计上月华东各门店净销售额"
                    : "请输入中文名称"
                }
                className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
              />
            </div>

            {mode !== "golden_sqls" && mode !== "business_rules" && (
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  英文编码 / 物理字段
                </label>
                <input
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  placeholder="如：net_sales_rev"
                  className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12.5px] outline-none focus:border-cb-primary"
                />
              </div>
            )}

            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                所属主题域 / 生效域
              </label>
              <select
                value={domain}
                onChange={(e) => setDomain(e.target.value)}
                className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none"
              >
                {mode === "business_rules" && (
                  <option value="全局生效">全局生效</option>
                )}
                <option value="销售分析域">销售分析域</option>
                <option value="客户增长域">客户增长域</option>
                <option value="财务域">财务域</option>
              </select>
            </div>

            {mode === "metrics" && (
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  认证状态
                </label>
                <select
                  value={status}
                  onChange={(e) => setStatus(e.target.value as MetricStatus)}
                  className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none"
                >
                  <option value="草稿">草稿</option>
                  <option value="已认证">已认证</option>
                </select>
              </div>
            )}

            {mode === "dimensions" && (
              <div>
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  维度类型
                </label>
                <select
                  value={dimType}
                  onChange={(e) => setDimType(e.target.value as DimensionType)}
                  className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none"
                >
                  <option value="enum">枚举字典</option>
                  <option value="hierarchy">层级下钻</option>
                  <option value="time">时间维度</option>
                </select>
              </div>
            )}

            {mode === "business_rules" && (
              <>
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    规则类型
                  </label>
                  <select
                    value={ruleType}
                    onChange={(e) =>
                      setRuleType(e.target.value as BusinessRuleType)
                    }
                    className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none"
                  >
                    <option value="default_filter">默认过滤</option>
                    <option value="metric_policy">口径定义</option>
                    <option value="terminology">术语解释</option>
                  </select>
                </div>
                <div>
                  <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                    优先级
                  </label>
                  <select
                    value={priority}
                    onChange={(e) =>
                      setPriority(e.target.value as "P0 强制" | "P1 高" | "P2 中")
                    }
                    className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 outline-none"
                  >
                    <option value="P0 强制">P0 强制</option>
                    <option value="P1 高">P1 高</option>
                    <option value="P2 中">P2 中</option>
                  </select>
                </div>
              </>
            )}

            {(mode === "metrics" || mode === "dimensions") && (
              <div className="sm:col-span-2">
                <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                  物理来源表
                </label>
                <select
                  value={table}
                  onChange={(e) => setTable(e.target.value)}
                  className="w-full rounded-[7px] border border-cb-border-strong bg-cb-surface px-2.5 py-1.5 font-mono text-[12px] outline-none"
                >
                  <option value="dw_sales.dws_sales_order_day">
                    dw_sales.dws_sales_order_day
                  </option>
                  <option value="crm_prod.dim_customer">
                    crm_prod.dim_customer
                  </option>
                  <option value="olap_retail.dws_order_clickstream">
                    olap_retail.dws_order_clickstream
                  </option>
                  <option value="dw_fin.dws_gl_rev">dw_fin.dws_gl_rev</option>
                </select>
              </div>
            )}
          </div>

          <div>
            <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
              {mode === "golden_sqls" ? "相似问法（逗号分隔）" : "同义词 / 触发词（逗号分隔）"}
            </label>
            <input
              value={synonymsText}
              onChange={(e) => setSynonymsText(e.target.value)}
              placeholder="如：净营收, 实际销售额, 确认收入"
              className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
            />
          </div>

          {mode !== "golden_sqls" && (
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                业务口径 / 规则说明
              </label>
              <textarea
                value={desc}
                onChange={(e) => setDesc(e.target.value)}
                rows={2}
                placeholder="清晰说明口径范围与适用场景..."
                className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 outline-none focus:border-cb-primary"
              />
            </div>
          )}

          {mode !== "dimensions" && (
            <div>
              <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
                {mode === "golden_sqls" ? "标准 SQL 语句" : "SQL 表达式 / 过滤条件"}
              </label>
              <textarea
                value={sqlExpr}
                onChange={(e) => setSqlExpr(e.target.value)}
                rows={3}
                placeholder="ROUND(SUM(paid_amt)/10000.0, 2)"
                className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12px] outline-none focus:border-cb-primary"
              />
            </div>
          )}

          {(mode === "metrics" || mode === "dimensions") && (
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3 py-2 text-[12px] font-semibold text-cb-rose">
              <input
                type="checkbox"
                checked={noEgress}
                onChange={(e) => setNoEgress(e.target.checked)}
              />
              <Shield className="h-3.5 w-3.5" />
              启用 no_egress 高敏防出网标记
            </label>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
          <Button variant="outline" size="sm" onClick={onClose}>
            取消
          </Button>
          <Button size="sm" onClick={handleSave}>
            保存并生效
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
