"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
} from "@tanstack/react-table";
import {
  AlertTriangle,
  FileSpreadsheet,
  Lock,
  Shield,
  Upload,
  Zap,
} from "lucide-react";
import { SAMPLE_EXCEL_SCHEMA, TRACK2_ROWS } from "@/lib/mock-data";
import { api, isEndpointUnavailable, USE_MOCK } from "@/lib/api";
import { formatSafeErrorForUser } from "@/lib/authz";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { cn } from "@/lib/utils";
import type { ExcelSchemaColumn, FileUploadResponse } from "@/types/contracts";

export interface FileUploadPanelProps {
  /** Compact spacing when rendered inside a drawer or embedded tab */
  compact?: boolean;
  /** Whether the current user holds files:upload permission */
  canUpload?: boolean;
  /** Callback invoked after a file is successfully ingested into DuckDB */
  onUploaded?: (info: FileUploadResponse) => void;
}

export function FileUploadPanel({
  compact = false,
  canUpload = true,
  onUploaded,
}: FileUploadPanelProps) {
  const router = useRouter();
  const { canViewDevTrace, toast } = useApp();

  const [selectedFile, setSelectedFile] = React.useState<File | null>(null);
  const [fileName, setFileName] = React.useState(
    USE_MOCK ? "upload_q4_sales.csv" : ""
  );
  const [rowCount, setRowCount] = React.useState(USE_MOCK ? 2348 : 0);
  const [cleanLog, setCleanLog] = React.useState(
    USE_MOCK
      ? "✓ 演示样例：自动跳过前 2 行合并标题 · 清理多余空格 · 明细仅留存本地 DuckDB 沙箱"
      : "请选择本地 CSV / Excel 文件进行解析与入库（DuckDB 沙箱隔离）"
  );
  const [schemaCols, setSchemaCols] = React.useState<ExcelSchemaColumn[]>(
    USE_MOCK ? SAMPLE_EXCEL_SCHEMA : []
  );
  const [sampleRows, setSampleRows] = React.useState<string[][]>(() =>
    USE_MOCK
      ? TRACK2_ROWS.map((r) => [
          r.store,
          r.city,
          r.date,
          r.gmv.toLocaleString("zh-CN"),
          `${r.discount}%`,
          (r.ret / 100).toFixed(3),
        ])
      : []
  );
  const [ttl, setTtl] = React.useState<"session" | "team">("session");
  const [dragover, setDragover] = React.useState(false);

  // LIVE upload state (never fake ingest success!)
  const [uploading, setUploading] = React.useState(false);
  const [uploadError, setUploadError] = React.useState<string | null>(null);
  const [uploadedInfo, setUploadedInfo] =
    React.useState<FileUploadResponse | null>(null);

  const loadSample = () => {
    if (!USE_MOCK) return;
    setSelectedFile(null);
    setFileName("upload_q4_sales.csv");
    setRowCount(2348);
    setSchemaCols(SAMPLE_EXCEL_SCHEMA);
    setSampleRows(
      TRACK2_ROWS.map((r) => [
        r.store,
        r.city,
        r.date,
        r.gmv.toLocaleString("zh-CN"),
        `${r.discount}%`,
        (r.ret / 100).toFixed(3),
      ])
    );
    setCleanLog(
      "✓ 演示样例：自动跳过前 2 行合并标题 · 清理多余空格 · 明细仅留存本地 DuckDB 沙箱"
    );
    toast("已载入示例销售报表 upload_q4_sales.csv");
  };

  const handleSelectFile = (file: File) => {
    setSelectedFile(file);
    setUploadedInfo(null);
    setUploadError(null);
    setFileName(file.name);

    const lower = file.name.toLowerCase();
    if (lower.endsWith(".xlsx")) {
      setSchemaCols([]);
      setSampleRows([]);
      setRowCount(0);
      setCleanLog(
        `已选择 Excel 文件：${file.name}（点击「上传入库后端沙箱」后由服务端解析表头与数据）`
      );
      toast(`已选择 Excel 文件：${file.name}`);
      return;
    }

    const rd = new FileReader();
    rd.onload = () => {
      const lines = String(rd.result ?? "")
        .split(/\r?\n/)
        .filter((l) => l.trim());
      if (lines.length < 2) {
        setUploadError("CSV 文件至少需要表头行与 1 行数据");
        return;
      }
      const headers = lines[0].split(",").map((s) => s.trim());
      const body = lines
        .slice(1, 6)
        .map((l) => l.split(",").map((s) => s.trim()));
      setRowCount(lines.length - 1);
      setSchemaCols(
        headers.map((h, i) => ({
          raw: h,
          clean:
            h
              .replace(/\s+/g, "_")
              .replace(/[^a-zA-Z0-9_]/g, "")
              .toLowerCase() || `col_${i + 1}`,
          type: isNaN(Number((body[0]?.[i] ?? "").replace(/[,%¥]/g, "")))
            ? "VARCHAR"
            : "DOUBLE",
          role: "维度",
          sample: body[0]?.[i] ?? "",
        }))
      );
      setSampleRows(body);
      setCleanLog(
        USE_MOCK
          ? `✓ 本地解析完成：${file.name}（零出网演示）`
          : `ℹ 本地解析预览：${file.name}（尚未上传入库至后端 DuckDB 沙箱）`
      );
      toast(`已解析本地 CSV：${file.name}`);
    };
    rd.readAsText(file);
  };

  const handleBackendUpload = async () => {
    if (!canUpload) {
      setUploadError("当前账号缺少 files:upload 权限，无法上传文件。");
      return;
    }
    if (!selectedFile) {
      setUploadError("请先选择一个本地 CSV / Excel 文件");
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      const res = await api.uploadDataFile(selectedFile, ttl);
      setUploadedInfo(res);
      if (res.columns && res.columns.length > 0) {
        setSchemaCols(res.columns);
      }
      if (res.sample_rows && res.sample_rows.length > 0) {
        setSampleRows(res.sample_rows);
      }
      setRowCount(res.row_count);
      setCleanLog(
        `✓ 已上传至后端沙箱表 ${res.schema_name ? `${res.schema_name}.` : ""}${res.table_name}（${res.row_count.toLocaleString("zh-CN")} 行）`
      );
      toast("文件已安全入库后端 DuckDB 沙箱");
      onUploaded?.(res);
    } catch (err) {
      setUploadedInfo(null);
      setUploadError(
        isEndpointUnavailable(err)
          ? "后端文件沙箱上传端点 (/api/v1/files/upload) 尚未就绪，未执行入库"
          : formatSafeErrorForUser(err, canViewDevTrace, "文件上传入库失败")
      );
    } finally {
      setUploading(false);
    }
  };

  const updateCol = React.useCallback(
    <K extends keyof ExcelSchemaColumn>(
      idx: number,
      field: K,
      val: ExcelSchemaColumn[K]
    ) => {
      setSchemaCols((prev) =>
        prev.map((c, i) => (i === idx ? { ...c, [field]: val } : c))
      );
    },
    []
  );

  const columns = React.useMemo<ColumnDef<ExcelSchemaColumn>[]>(
    () => [
      {
        accessorKey: "raw",
        header: "原始表头",
        cell: ({ getValue }) => (
          <span className="font-mono text-[12px] text-cb-text-2">
            {String(getValue())}
          </span>
        ),
      },
      {
        accessorKey: "clean",
        header: "清洗后字段名",
        cell: ({ row, getValue }) => (
          <input
            value={String(getValue())}
            onChange={(e) => updateCol(row.index, "clean", e.target.value)}
            className="w-full min-w-[120px] rounded border border-cb-border-strong px-2 py-1 font-mono text-[12px] outline-none focus:border-cb-primary"
          />
        ),
      },
      {
        accessorKey: "type",
        header: "推断类型",
        cell: ({ row, getValue }) => (
          <select
            value={String(getValue())}
            onChange={(e) =>
              updateCol(
                row.index,
                "type",
                e.target.value as ExcelSchemaColumn["type"]
              )
            }
            className="rounded border border-cb-border-strong bg-cb-surface px-2 py-1 font-mono text-[12px] outline-none"
          >
            {["VARCHAR", "DATE", "DECIMAL(18,2)", "DOUBLE", "INTEGER"].map(
              (t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              )
            )}
          </select>
        ),
      },
      {
        accessorKey: "role",
        header: "语义角色",
        cell: ({ row, getValue }) => (
          <select
            value={String(getValue())}
            onChange={(e) =>
              updateCol(
                row.index,
                "role",
                e.target.value as ExcelSchemaColumn["role"]
              )
            }
            className="rounded border border-cb-border-strong bg-cb-surface px-2 py-1 text-[12px] outline-none"
          >
            {["维度", "指标", "时间字段"].map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        ),
      },
      {
        accessorKey: "sample",
        header: "样本值",
        cell: ({ getValue }) => (
          <span className="tabular text-cb-text-2">{String(getValue())}</span>
        ),
      },
      {
        id: "egress",
        header: "出网策略",
        cell: () => <TrustBadge variant="slate">仅传表头</TrustBadge>,
      },
    ],
    [updateCol]
  );

  const schemaTable = useReactTable({
    data: schemaCols,
    columns,
    getCoreRowModel: getCoreRowModel(),
  });

  const tableShort = fileName
    ? fileName.replace(/\.(csv|xlsx|txt)$/i, "")
    : "";
  const canQueryUploaded = USE_MOCK || Boolean(uploadedInfo);
  const targetTableFull = uploadedInfo
    ? `${uploadedInfo.schema_name ? `${uploadedInfo.schema_name}.` : ""}${uploadedInfo.table_name}`
    : `sandbox_u1024.${tableShort}`;

  if (!canUpload) {
    return (
      <div className="flex items-start gap-2.5 rounded-xl border border-cb-amber-border bg-cb-amber-bg p-4 text-[12.5px] text-amber-950">
        <Lock className="mt-0.5 h-4 w-4 shrink-0 text-cb-amber" />
        <div>
          <strong className="font-semibold">当前账号无文件上传权限</strong>
          <p className="mt-1 leading-relaxed text-amber-900">
            上传 Excel / CSV 至私有 DuckDB 沙箱需要{" "}
            <code className="font-mono">files:upload</code> 操作权限；当前纯管理身份默认仅含治理类权限。
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className={cn("space-y-3.5", compact && "text-[12.5px]")}>
      <div className="flex items-start gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3.5 py-2 text-[12px] leading-relaxed text-indigo-950">
        <Shield className="mt-0.5 h-4 w-4 shrink-0 text-cb-indigo" />
        <div>
          <strong>隐私与隔离承诺：</strong>文件解析与 DuckDB 计算完全运行于企业内网，外部大模型仅接收列名与字段类型元数据，业务明细 0 出网；到达 TTL 自动物理销毁。
        </div>
      </div>

      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragover(true);
        }}
        onDragLeave={() => setDragover(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragover(false);
          const f = e.dataTransfer.files[0];
          if (f) handleSelectFile(f);
        }}
        className={cn(
          "flex flex-col items-center gap-2 rounded-xl border-2 border-dashed px-4 text-center transition",
          compact ? "py-5" : "py-6",
          dragover
            ? "border-cb-primary bg-cb-primary-soft"
            : "border-cb-border-strong bg-[#FAFBFD]"
        )}
      >
        <Upload className="h-6 w-6 text-cb-primary" />
        <div className="text-[13.5px] font-semibold text-cb-text">
          拖拽 Excel (.xlsx) 或 CSV 文件到此处，或选择本地文件
        </div>
        <div className="text-[11.5px] text-cb-text-3">
          单文件最大 50 MB · 自动跳过合并标题、识别千分位金额与百分比
        </div>
        <div className="flex flex-wrap justify-center gap-2 pt-0.5">
          <label className="cursor-pointer rounded-md border border-cb-border-strong bg-cb-surface px-3 py-1 text-[12px] font-medium text-cb-text-2 hover:bg-cb-surface-2">
            选择本地文件 (.xlsx / .csv)
            <input
              type="file"
              accept=".xlsx,.csv,.txt"
              className="hidden"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) handleSelectFile(f);
                e.target.value = "";
              }}
            />
          </label>
          {USE_MOCK && (
            <Button size="sm" variant="outline" onClick={loadSample}>
              <Zap className="h-3.5 w-3.5" />
              载入示例销售报表 CSV
            </Button>
          )}
        </div>
      </div>

      {uploadError && (
        <div className="flex items-start gap-2 rounded-lg border border-cb-rose-border bg-cb-rose-bg px-3.5 py-2.5 text-[12.5px] text-rose-900">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-rose" />
          <span>{uploadError}</span>
        </div>
      )}

      {fileName && (
        <div className="rounded-[12px] border border-cb-border bg-cb-surface p-3.5 shadow-cb-xs">
          <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="flex flex-wrap items-center gap-2 text-[13.5px] font-semibold text-cb-text">
                <FileSpreadsheet className="h-4 w-4 text-cb-emerald" />
                <span>{fileName}</span>
                <TrustBadge
                  variant={uploadedInfo || USE_MOCK ? "emerald" : "amber"}
                >
                  {uploadedInfo
                    ? "已入库后端沙箱"
                    : USE_MOCK
                    ? "演示清洗完成"
                    : "待上传入库"}
                </TrustBadge>
                {rowCount > 0 && (
                  <TrustBadge variant="slate" className="tabular">
                    {rowCount.toLocaleString("zh-CN")} 行 · {schemaCols.length} 列
                  </TrustBadge>
                )}
              </div>
              <div
                className={cn(
                  "mt-1 text-[11.5px]",
                  uploadedInfo || USE_MOCK ? "text-cb-emerald" : "text-cb-text-3"
                )}
              >
                {cleanLog}
              </div>
            </div>
            {USE_MOCK && (
              <Button
                variant="outline"
                size="xs"
                onClick={() => router.push("/explorer?table=upload_q4_sales")}
              >
                在数据浏览中查看 ↗
              </Button>
            )}
          </div>

          {schemaCols.length > 0 && (
            <>
              <div className="mb-1.5 text-[12px] font-semibold text-cb-text">
                1. 字段类型推断与语义角色
              </div>
              <div className="mb-3 overflow-x-auto rounded-lg border border-cb-border">
                <table className="w-full border-collapse text-[12px]">
                  <thead>
                    {schemaTable.getHeaderGroups().map((hg) => (
                      <tr
                        key={hg.id}
                        className="bg-cb-bg text-left text-cb-text-3"
                      >
                        {hg.headers.map((header) => (
                          <th
                            key={header.id}
                            className="whitespace-nowrap border-b border-cb-border px-2.5 py-1.5 font-semibold"
                          >
                            {flexRender(
                              header.column.columnDef.header,
                              header.getContext()
                            )}
                          </th>
                        ))}
                      </tr>
                    ))}
                  </thead>
                  <tbody>
                    {schemaTable.getRowModel().rows.map((row) => (
                      <tr key={row.id} className="border-t border-slate-100">
                        {row.getVisibleCells().map((cell) => (
                          <td key={cell.id} className="px-2.5 py-1.5">
                            {flexRender(
                              cell.column.columnDef.cell,
                              cell.getContext()
                            )}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {sampleRows.length > 0 && (
            <>
              <div className="mb-1.5 text-[12px] font-semibold text-cb-text">
                2. 清洗后数据样本预览（前 {sampleRows.length} 行）
              </div>
              <div className="overflow-x-auto rounded-lg border border-cb-border">
                <table className="w-full border-collapse text-[12px]">
                  <thead>
                    <tr className="bg-cb-bg text-left text-cb-text-3">
                      {schemaCols.map((c) => (
                        <th
                          key={c.clean}
                          className="whitespace-nowrap border-b border-cb-border px-2.5 py-1.5 font-mono text-[11.5px] font-semibold"
                        >
                          {c.clean}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {sampleRows.map((r, ri) => (
                      <tr key={ri} className="border-t border-slate-100">
                        {r.map((val, ci) => (
                          <td
                            key={ci}
                            className="tabular whitespace-nowrap px-2.5 py-1.5 text-cb-text-2"
                          >
                            {val}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      )}

      <div className="rounded-[12px] border border-cb-border bg-cb-surface p-3.5 shadow-cb-xs">
        <div className="mb-2 text-[13px] font-semibold text-cb-text">
          作用域与生命周期（TTL）
        </div>
        <div className={cn("mb-3 grid gap-2.5", compact ? "grid-cols-1" : "grid-cols-1 md:grid-cols-2")}>
          {[
            {
              key: "session" as const,
              title: "当前会话独占 · TTL 24 小时",
              badge: "推荐",
              desc: "仅本人可查，到期自动物理销毁 DuckDB 临时表。",
            },
            {
              key: "team" as const,
              title: "团队共享沙箱 · TTL 7 天",
              desc: "同部门授权成员可复用，7 天后自动清理。",
            },
          ].map((opt) => (
            <label
              key={opt.key}
              className={cn(
                "flex cursor-pointer items-start gap-2 rounded-[9px] border-[1.5px] p-2.5 transition",
                ttl === opt.key
                  ? "border-cb-primary bg-[#F5F9FF]"
                  : "border-cb-border bg-cb-surface hover:border-cb-border-strong"
              )}
            >
              <input
                type="radio"
                name={compact ? "ttl-drawer" : "ttl-inline"}
                checked={ttl === opt.key}
                onChange={() => setTtl(opt.key)}
                className="mt-0.5"
              />
              <div>
                <div className="flex items-center gap-1.5 text-[12.5px] font-semibold text-cb-text">
                  {opt.title}
                  {opt.badge && (
                    <TrustBadge variant="blue">{opt.badge}</TrustBadge>
                  )}
                </div>
                <div className="mt-0.5 text-[11.5px] text-cb-text-3">
                  {opt.desc}
                </div>
              </div>
            </label>
          ))}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11.5px] text-cb-text-3">
            目标表：
            <code className="font-mono text-cb-indigo">
              {tableShort ? targetTableFull : "待选择文件"}
            </code>
          </span>
          <div className="flex items-center gap-2">
            {!USE_MOCK && (
              <Button
                variant="outline"
                size="sm"
                disabled={!selectedFile || uploading}
                onClick={handleBackendUpload}
              >
                {uploading ? "上传入库中..." : "上传入库后端沙箱"}
              </Button>
            )}
            <Button
              size="sm"
              disabled={!canQueryUploaded || !tableShort}
              title={
                !canQueryUploaded
                  ? "请先成功上传至后端沙箱后再发起问数"
                  : undefined
              }
              onClick={() => {
                const dsParam = uploadedInfo?.datasource_id
                  ? `&datasource_id=${encodeURIComponent(uploadedInfo.datasource_id)}`
                  : "";
                router.push(
                  `/?domain=excel${dsParam}&table=${encodeURIComponent(targetTableFull)}&q=${encodeURIComponent(`按城市汇总 ${fileName} 的成交额与退单率`)}`
                );
              }}
            >
              立即对该表问数 →
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
