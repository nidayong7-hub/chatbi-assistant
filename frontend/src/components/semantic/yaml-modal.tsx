"use client";

import { DomainOptions } from "./domain-options";
import * as React from "react";
import { Download, FileCode2, Upload } from "lucide-react";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog-sheet";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { useApp } from "@/components/providers/app-provider";
import { parse, stringify } from "yaml";
import { api, getSessionEpoch, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import {
  generateSemanticYaml,
  parseSemanticYaml,
  SAMPLE_IMPORT_YAML,
  type ParsedYamlPreview,
  type YamlExportScopes,
} from "@/lib/yaml-utils";
import { cn, downloadTextFile } from "@/lib/utils";
import type { SemanticDomainItem } from "@/types/contracts";

function filterYamlByScopes(rawYaml: string, scopes: YamlExportScopes): string {
  if (!rawYaml.trim()) return rawYaml;
  if (scopes.metrics && scopes.dimensions && scopes.rules && scopes.goldenSqls) {
    return rawYaml;
  }
  try {
    const parsed = parse(rawYaml) as Record<string, unknown> | null;
    if (!parsed || typeof parsed !== "object") return rawYaml;
    const next: Record<string, unknown> = {
      version: parsed.version,
      domain: parsed.domain,
    };
    if (!scopes.rules) {
      delete next.business_rules;
    } else if (Array.isArray(parsed.business_rules)) {
      next.business_rules = parsed.business_rules;
    }
    if (Array.isArray(parsed.datasets)) {
      next.datasets = parsed.datasets.map((ds) => {
        if (!ds || typeof ds !== "object") return ds;
        const copy: Record<string, unknown> = { ...(ds as Record<string, unknown>) };
        if (!scopes.metrics) delete copy.metrics;
        if (!scopes.dimensions) delete copy.dimensions;
        if (!scopes.goldenSqls) delete copy.golden_sqls;
        return copy;
      });
    }
    return stringify(next, { lineWidth: 100 });
  } catch {
    return rawYaml;
  }
}

export function YamlModal({
  open,
  onOpenChange,
  domainCode = "",
  domains = [],
  onImported,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  domainCode?: string;
  domains?: SemanticDomainItem[];
  onImported?: () => void;
}) {
  const {
    canViewDevTrace,
    metrics,
    setMetrics,
    dimensions,
    setDimensions,
    rules,
    setRules,
    goldenSqls,
    setGoldenSqls,
    copyText,
    toast,
  } = useApp();

  const [mode, setMode] = React.useState<"export" | "import">("export");
  const [exportDomain, setExportDomain] = React.useState(USE_MOCK ? "all" : domainCode);
  const [scopes, setScopes] = React.useState<YamlExportScopes>({
    metrics: true,
    dimensions: true,
    rules: true,
    goldenSqls: true,
  });
  const [importText, setImportText] = React.useState("");
  const [preview, setPreview] = React.useState<ParsedYamlPreview | null>(null);
  const [liveExportYaml, setLiveExportYaml] = React.useState<string>("");
  const [exportError, setExportError] = React.useState("");
  const [submitting, setSubmitting] = React.useState(false);
  const importSeq = React.useRef(0);
  const invalidateImport = React.useCallback(() => { ++importSeq.current; }, []);
  React.useEffect(() => {
    setSubmitting(false);
    return invalidateImport;
  }, [open, domainCode, invalidateImport]);

  const changeOpen = (next: boolean) => {
    if (!next) invalidateImport();
    onOpenChange(next);
  };

  React.useEffect(() => {
    if (!open || USE_MOCK) return;
    setExportDomain(domainCode || domains[0]?.code || "");
  }, [domainCode, domains, open]);

  React.useEffect(() => {
    if (!open || mode !== "export" || USE_MOCK) return;
    const targetDomain = exportDomain && exportDomain !== "all" ? exportDomain : domainCode;
    setLiveExportYaml("");
    setExportError("");
    if (!domains.some((d) => d.code === targetDomain)) return;
    const controller = new AbortController();
    api
      .exportSemanticYaml(targetDomain, "json", controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        if (!res.yaml_content?.trim()) setExportError("导出 YAML 失败，服务端未返回内容。");
        else setLiveExportYaml(res.yaml_content);
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setExportError(`导出 YAML 失败：${formatSafeErrorForUser(err, canViewDevTrace)}`);
      });
    return () => controller.abort();
  }, [canViewDevTrace, domainCode, domains, exportDomain, mode, open]);

  const localYamlOutput = React.useMemo(
    () =>
      generateSemanticYaml({
        domain: exportDomain,
        scopes,
        metrics,
        dimensions,
        rules,
        goldenSqls,
      }),
    [dimensions, exportDomain, goldenSqls, metrics, rules, scopes]
  );
  const yamlOutput = React.useMemo(
    () =>
      !USE_MOCK
        ? liveExportYaml
          ? filterYamlByScopes(liveExportYaml, scopes)
          : exportError || (domains.length ? "# 正在加载所选主题域的 YAML 配置..." : "# 暂无可用主题域")
        : localYamlOutput,
    [domains.length, exportError, liveExportYaml, localYamlOutput, scopes]
  );

  const handleParse = () => {
    if (!importText.trim()) {
      toast("请先粘贴或上传 YAML 配置");
      return;
    }
    setPreview(parseSemanticYaml(importText));
  };

  const handleApply = async () => {
    if (!preview || preview.error) return;
    if (!USE_MOCK) {
      const seq = ++importSeq.current;
      const epoch = getSessionEpoch();
      const current = () => seq === importSeq.current && epoch === getSessionEpoch();
      setSubmitting(true);
      try {
        const res = await api.importSemanticYaml({
          yaml_content: importText,
          dry_run: false,
        });
        if (!current()) return;
        toast(
          `已导入域 ${res.domain_code}（新增 ${Object.values(res.created).reduce((a, b) => a + b, 0)} · 更新 ${Object.values(res.updated).reduce((a, b) => a + b, 0)}）`
        );
        onImported?.();
        setPreview(null);
        setImportText("");
        changeOpen(false);
      } catch (err) {
        if (current()) toast(formatSafeErrorForUser(err, canViewDevTrace, "导入 YAML 失败"));
      } finally {
        if (current()) setSubmitting(false);
      }
      return;
    }
    const defaultDomain = domains.find((d) => d.code === domainCode) ?? domains[0];
    if (!defaultDomain) return;
    const today = new Date().toISOString().slice(0, 10);
    if (preview.metrics.length > 0) {
      setMetrics((prev) => {
        const next = [...prev];
        for (const m of preview.metrics) {
          if (!m.code) continue;
          const idx = next.findIndex((x) => x.code === m.code);
          const full = {
            code: m.code,
            aliases: [],
            name: m.name ?? m.code,
            domain: m.domain ?? defaultDomain.name,
            domainKey: domains.find((item) => item.name === m.domain)?.code ?? defaultDomain.code,
            status: m.status ?? ("草稿" as const),
            version: m.version ?? "v1.0",
            noEgress: Boolean(m.noEgress),
            unit: m.unit ?? "—",
            table: m.table ?? "dw_sales.dws_sales_order_day",
            timeField: m.timeField ?? "order_date",
            timeDesc: "由 YAML 批量导入",
            synonyms: m.synonyms ?? [],
            bizDef: m.bizDef ?? "",
            formula: m.bizDef ?? m.expr ?? "",
            expr: m.expr ?? "COUNT(1)",
            defaultFilter: m.defaultFilter ?? "is_deleted = 0",
            dims: ["大区", "城市"],
            owner: "YAML 导入",
            team: "语义治理组",
            updatedAt: today,
            changeNote: "通过 YAML 批量导入更新",
            confusedWith: [],
            goldenSqls: [],
            sampleSeries: [],
          };
          if (idx >= 0) next[idx] = { ...next[idx], ...full };
          else next.unshift(full);
        }
        return next;
      });
    }
    if (preview.dimensions.length > 0) {
      setDimensions((prev) => {
        const next = [...prev];
        for (const d of preview.dimensions) {
          if (!d.code) continue;
          const existing = next.findIndex((x) => x.code === d.code);
          if (existing >= 0) {
            next[existing] = { ...next[existing], ...d };
            continue;
          }
          next.unshift({
            code: d.code,
            name: d.name ?? d.code,
            domain: d.domain ?? defaultDomain.name,
            type: d.type ?? "enum",
            table: d.table ?? "dw_sales.dws_sales_order_day",
            column: d.column ?? d.code,
            synonyms: d.synonyms ?? [],
            hierarchy: [],
            allowGroup: true,
            allowFilter: true,
            pgTrgmLocal: Boolean(d.pgTrgmLocal),
            trgmThreshold: 0.45,
            noEgressEntity: Boolean(d.noEgressEntity),
            desc: "通过 YAML 批量导入的维度",
            enumValues: [],
            linkedMetrics: [],
            owner: "YAML 导入",
            updatedAt: today,
            ...d,
          });
        }
        return next;
      });
    }
    if (preview.rules.length > 0) {
      setRules((prev) => {
        const next = [...prev];
        for (const r of preview.rules) {
          const rid = r.id || `BR-${String(next.length + 1).padStart(3, "0")}`;
          if (next.some((x) => x.id === rid)) continue;
          next.unshift({
            id: rid,
            name: r.name ?? "YAML 导入规则",
            type: r.type ?? "default_filter",
            domain: r.domain ?? defaultDomain.name,
            priority: r.priority ?? "P1 高",
            enabled: r.enabled !== false,
            triggers: ["YAML 规则"],
            desc: r.desc ?? "",
            sqlExpr: r.sqlExpr ?? "",
            owner: "YAML 导入",
            updatedAt: today,
          });
        }
        return next;
      });
    }
    if (preview.goldenSqls.length > 0) {
      setGoldenSqls((prev) => {
        const next = [...prev];
        for (const g of preview.goldenSqls) {
          const gid = g.id || `GS-${String(next.length + 1).padStart(3, "0")}`;
          if (next.some((x) => x.id === gid)) continue;
          next.unshift({
            id: gid,
            question: g.question ?? "YAML 导入问答",
            variants: [],
            domain: g.domain ?? defaultDomain.name,
            domainKey: domains.find((item) => item.name === g.domain)?.code ?? defaultDomain.code,
            metricCodes: g.metricCodes ?? [],
            source: "人工录入",
            status: g.status ?? "待复核",
            hits: 0,
            verifiedAt: "待回归验证",
            author: "YAML 导入",
            sql: g.sql ?? "",
          });
        }
        return next;
      });
    }
    toast(
      `已合并导入：指标 ${preview.metrics.length} · 维度 ${preview.dimensions.length} · 规则 ${preview.rules.length} · 问答 ${preview.goldenSqls.length}`
    );
    setPreview(null);
    setImportText("");
    changeOpen(false);
  };

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent widthClass="w-[780px]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-1.5 text-[15px] font-bold text-cb-text">
            <FileCode2 className="h-4 w-4 text-cb-indigo" />
            语义层 YAML 批量导入 / 导出
          </DialogTitle>
          <div className="inline-flex rounded-lg border border-cb-border bg-cb-surface-2 p-[3px]">
            <button
              type="button"
              onClick={() => setMode("export")}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium",
                mode === "export"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3"
              )}
            >
              导出当前 YAML
            </button>
            <button
              type="button"
              onClick={() => setMode("import")}
              className={cn(
                "rounded-md px-2.5 py-1 text-[12px] font-medium",
                mode === "import"
                  ? "bg-cb-surface font-semibold text-cb-primary shadow-sm"
                  : "text-cb-text-3"
              )}
            >
              导入 YAML 配置
            </button>
          </div>
        </DialogHeader>

        <div className="flex-1 overflow-y-auto bg-cb-surface px-[18px] py-4">
          {mode === "export" ? (
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cb-border bg-cb-bg p-3">
                <div className="flex flex-wrap items-center gap-3 text-[12.5px]">
                  <span className="font-semibold text-cb-text-2">导出范围：</span>
                  {(
                    [
                      ["metrics", "指标"],
                      ["dimensions", "维度"],
                      ["rules", "业务规则"],
                      ["goldenSqls", "标准问答"],
                    ] as const
                  ).map(([key, label]) => (
                    <label
                      key={key}
                      className="inline-flex cursor-pointer items-center gap-1.5"
                    >
                      <input
                        type="checkbox"
                        checked={scopes[key]}
                        onChange={(e) =>
                          setScopes((prev) => ({
                            ...prev,
                            [key]: e.target.checked,
                          }))
                        }
                      />
                      <span>{label}</span>
                    </label>
                  ))}
                </div>
                <select
                  value={exportDomain}
                  onChange={(e) => setExportDomain(e.target.value)}
                  className="rounded-md border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12.5px] outline-none"
                >
                  {USE_MOCK && <option value="all">全部主题域</option>}
                  {!domains.length && <option value="">暂无可用主题域</option>}
                  <DomainOptions domains={domains} byCode={!USE_MOCK} />
                </select>
              </div>

              <pre role={exportError ? "alert" : undefined} className="max-h-[420px] overflow-auto rounded-lg bg-slate-900 p-3.5 font-mono text-[11.5px] leading-[1.55] text-slate-200">
                {yamlOutput}
              </pre>
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[12.5px] text-cb-text-3">
                  粘贴语义层 YAML 配置或上传本地 <code>.yaml</code> 文件，解析校验后可一键合并生效。
                </span>
                <div className="flex items-center gap-2">
                  <label className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-cb-border-strong bg-cb-surface px-2.5 py-1 text-[12px] font-medium text-cb-text-2 hover:bg-cb-surface-2">
                    <Upload className="h-3.5 w-3.5" />
                    上传文件
                    <input
                      type="file"
                      accept=".yaml,.yml"
                      className="hidden"
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (!f) return;
                        const rd = new FileReader();
                        rd.onload = () => {
                          const txt = String(rd.result ?? "");
                          setImportText(txt);
                          setPreview(parseSemanticYaml(txt));
                        };
                        rd.readAsText(f);
                      }}
                    />
                  </label>
                  {USE_MOCK && <Button
                    variant="outline"
                    size="xs"
                    onClick={() => {
                      setImportText(SAMPLE_IMPORT_YAML);
                      setPreview(parseSemanticYaml(SAMPLE_IMPORT_YAML));
                    }}
                  >
                    载入示例 YAML
                  </Button>}
                </div>
              </div>

              <textarea
                value={importText}
                onChange={(e) => setImportText(e.target.value)}
                rows={11}
                placeholder="在此粘贴 version / metrics / dimensions / business_rules / golden_sqls YAML..."
                className="w-full rounded-lg border border-cb-border-strong bg-slate-900 p-3 font-mono text-[12px] leading-[1.55] text-slate-100 outline-none focus:border-cb-primary"
              />

              {preview && (
                <div
                  className={cn(
                    "rounded-lg border p-3 text-[12.5px]",
                    preview.error
                      ? "border-cb-rose-border bg-cb-rose-bg text-cb-rose"
                      : "border-cb-emerald-border bg-cb-emerald-bg text-emerald-950"
                  )}
                >
                  {preview.error ? (
                    <div>解析失败：{preview.error}</div>
                  ) : (
                    <div className="flex flex-wrap items-center gap-2">
                      <strong>校验通过，待合并资产：</strong>
                      <TrustBadge variant="blue">
                        指标 {preview.metrics.length} 条
                      </TrustBadge>
                      <TrustBadge variant="indigo">
                        维度 {preview.dimensions.length} 个
                      </TrustBadge>
                      <TrustBadge variant="amber">
                        业务规则 {preview.rules.length} 条
                      </TrustBadge>
                      <TrustBadge variant="emerald">
                        标准问答 {preview.goldenSqls.length} 条
                      </TrustBadge>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-cb-border bg-[#FAFBFD] px-[18px] py-3">
          {mode === "export" ? (
            <>
              <span className="tabular text-[11.5px] text-cb-text-3">
                共 {yamlOutput.split("\n").length} 行 YAML · 可直接提交 Git 版本库
              </span>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={!USE_MOCK && !liveExportYaml}
                  onClick={() => copyText(yamlOutput, "已复制 YAML 内容")}
                >
                  复制 YAML
                </Button>
                <Button
                  size="sm"
                  disabled={!USE_MOCK && !liveExportYaml}
                  onClick={() => {
                    const fileTag = exportDomain || domainCode;
                    downloadTextFile(
                      yamlOutput,
                      `chatbi-semantic-${fileTag}.yaml`,
                      "text/yaml;charset=utf-8"
                    );
                    toast("已下载语义层 YAML 文件");
                  }}
                >
                  <Download className="h-3.5 w-3.5" />
                  下载 .yaml
                </Button>
              </div>
            </>
          ) : (
            <>
              <Button variant="outline" size="sm" onClick={handleParse}>
                解析并预览变更
              </Button>
              <Button
                size="sm"
                disabled={!preview || Boolean(preview.error) || submitting}
                onClick={() => void handleApply()}
              >
                {submitting ? "正在导入..." : "确认合并并生效"}
              </Button>
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
