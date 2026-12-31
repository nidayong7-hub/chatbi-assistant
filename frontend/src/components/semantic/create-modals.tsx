"use client";

import { DomainOptions } from "./domain-options";
import * as React from "react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { useApp } from "@/components/providers/app-provider";
import type { BusinessRuleType, SemanticDomainItem } from "@/types/contracts";

export type CreateModalMode = "business_rules" | "golden_sqls" | null;

export function SemanticCreateModal({
  domains,
  domainCode,
  mode,
  onClose,
}: {
  domains: SemanticDomainItem[];
  domainCode: string;
  mode: CreateModalMode;
  onClose: () => void;
}) {
  const { setRules, setGoldenSqls, toast } = useApp();

  // Common form state
  const [name, setName] = React.useState("");
  const [domain, setDomain] = React.useState("");
  const [desc, setDesc] = React.useState("");
  const [sqlExpr, setSqlExpr] = React.useState("");
  const [ruleType, setRuleType] =
    React.useState<BusinessRuleType>("default_filter");
  const [priority, setPriority] = React.useState<"P0 强制" | "P1 高" | "P2 中">(
    "P1 高",
  );
  const [synonymsText, setSynonymsText] = React.useState("");

  const domainName = domains.find((d) => d.code === domainCode)?.name ?? "";
  React.useEffect(() => {
    if (mode) {
      setDomain(domainName);
      setName("");
      setDesc("");
      setSqlExpr("");
      setSynonymsText("");
    }
  }, [mode, domainName, domainCode]);

  const titles: Record<Exclude<CreateModalMode, null>, string> = {
    business_rules: "新建业务规则",
    golden_sqls: "新建标准问答 (Golden SQL)",
  };

  const handleSave = () => {
    const today = new Date().toISOString().slice(0, 10);
    if (!name.trim()) {
      toast("请填写名称或权威问法");
      return;
    }
    const domainKey = domains.find((d) => d.name === domain)?.code;
    if (!domainKey && !(mode === "business_rules" && domain === "全局生效")) {
      toast("请选择可用主题域");
      return;
    }
    const syns = synonymsText
      .split(/[,，、]/)
      .map((s) => s.trim())
      .filter(Boolean);

    if (mode === "business_rules") {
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
          domainKey: domainKey ?? "",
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
                <DomainOptions domains={domains} />
              </select>
            </div>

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
                      setPriority(
                        e.target.value as "P0 强制" | "P1 高" | "P2 中",
                      )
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
          </div>

          <div>
            <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
              {mode === "golden_sqls"
                ? "相似问法（逗号分隔）"
                : "同义词 / 触发词（逗号分隔）"}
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

          <div>
            <label className="mb-1 block text-[12px] font-semibold text-cb-text-2">
              {mode === "golden_sqls"
                ? "标准 SQL 语句"
                : "SQL 表达式 / 过滤条件"}
            </label>
            <textarea
              value={sqlExpr}
              onChange={(e) => setSqlExpr(e.target.value)}
              rows={3}
              placeholder="ROUND(SUM(paid_amt)/10000.0, 2)"
              className="w-full rounded-[7px] border border-cb-border-strong px-2.5 py-1.5 font-mono text-[12px] outline-none focus:border-cb-primary"
            />
          </div>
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
