"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  flexRender,
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
} from "@tanstack/react-table";
import { AlertTriangle, FileSpreadsheet, Shield, Upload, Zap } from "lucide-react";
import { SAMPLE_EXCEL_SCHEMA, TRACK2_ROWS } from "@/lib/mock-data";
import { api, isEndpointUnavailable, USE_MOCK } from "@/lib/api";
import { useApp } from "@/components/providers/app-provider";
import { Button } from "@/components/ui/button";
import { TrustBadge } from "@/components/shared/trust-badge";
import { cn } from "@/lib/utils";
import type { ExcelSchemaColumn, FileUploadResponse } from "@/types/contracts";

export default function UploadsPage() {
  const router = useRouter();
  const { toast } = useApp();

  const [selectedFile, setSelectedFile] = React.useState<File | null>(null);
  const [fileName, setFileName] = React.useState(
    USE_MOCK ? "upload_q4_sales.csv" : ""
  );
  const [rowCount, setRowCount] = React.useState(USE_MOCK ? 2348 : 0);
  const [cleanLog, setCleanLog] = React.useState(
    USE_MOCK
      ? "✓ 演示样例：自动跳过前 2 行合并标题 · 清理多余空格 · 明细仅留存本地 DuckDB 沙箱"
      : "请选择本地 CSV 文件进行表头解析预览（上传入库需连接后端 /api/v1/files/upload）"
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

  const parseCsvFile = (file: File) => {
    setSelectedFile(file);
    setUploadedInfo(null);
    setUploadError(null);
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
      setFileName(file.name);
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
    if (!selectedFile) {
      setUploadError("请先选择一个本地 CSV / Excel 文件");
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      const res = await api.uploadDataFile(selectedFile, ttl);
      setUploadedInfo(res);
      setCleanLog(
        `✓ 已上传至后端沙箱表 ${res.schema_name ? `${res.schema_name}.` : ""}${res.table_name}（${res.row_count.toLocaleString("zh-CN")} 行）`
      );
      toast("文件已安全入库后端 DuckDB 沙箱");
    } catch (err) {
      setUploadedInfo(null);
      setUploadError(
        isEndpointUnavailable(err)
          ? "后端文件沙箱上传端点 (/api/v1/files/upload) 尚未就绪，未执行入库"
          : err instanceof Error
          ? err.message
          : "文件上传入库失败"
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
            className="w-full min-w-[140px] rounded border border-cb-border-strong px-2 py-1 font-mono text-[12px] outline-none focus:border-cb-primary"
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

  return (
    <div className="flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="mx-auto max-w-[1200px] space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h1 className="text-[19px] font-bold tracking-tight text-cb-text">
              Excel / CSV 上传与清洗预览（DuckDB 沙箱）
            </h1>
            <p className="mt-1 text-[13px] text-cb-text-3">
              自动表头去噪与字段类型推断，托管于私有 DuckDB 沙箱，支持即传即问与数据浏览且明细零出网。
            </p>
          </div>
          {USE_MOCK && (
            <Button variant="outline" size="sm" onClick={loadSample}>
              <Zap className="h-3.5 w-3.5" />
              一键载入示例销售报表 CSV
            </Button>
          )}
        </div>

        <div className="flex items-start gap-2 rounded-lg border border-cb-indigo-border bg-cb-indigo-bg px-3.5 py-2.5 text-[12.5px] leading-relaxed text-indigo-950">
          <Shield className="mt-0.5 h-4 w-4 shrink-0 text-cb-indigo" />
          <div>
            <strong>隐私与隔离承诺：</strong>文件解析与 DuckDB 计算完全运行于企业内网，外部大模型仅接收列名与字段类型元数据，业务明细 0 出网；到达 TTL 自动物理销毁。
          </div>
        </div>

        {!USE_MOCK && (
          <div className="flex items-start gap-2 rounded-lg border border-cb-amber-border bg-cb-amber-bg px-3.5 py-2.5 text-[12.5px] text-amber-950">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-cb-amber" />
            <div>
              <strong>LIVE 模式说明：</strong>前端已对接{" "}
              <code className="font-mono">POST /api/v1/files/upload</code>。只有后端实际返回{" "}
              <code className="font-mono">table_name</code> 入库成功后，才允许跳转至问数工作台；本地 CSV 解析仅用于预览。
            </div>
          </div>
        )}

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
            if (f) parseCsvFile(f);
          }}
          className={cn(
            "flex flex-col items-center gap-2.5 rounded-xl border-2 border-dashed px-5 py-6 text-center transition",
            dragover
              ? "border-cb-primary bg-cb-primary-soft"
              : "border-cb-border-strong bg-[#FAFBFD]"
          )}
        >
          <Upload className="h-7 w-7 text-cb-primary" />
          <div className="text-[14.5px] font-semibold text-cb-text">
            拖拽 Excel (.xlsx) 或 CSV 文件到此处，或选择本地文件
          </div>
          <div className="text-[12px] text-cb-text-3">
            单文件最大 50 MB · 自动跳过合并标题、识别千分位金额与百分比
          </div>
          <div className="flex flex-wrap justify-center gap-2">
            <label className="cursor-pointer rounded-md border border-cb-border-strong bg-cb-surface px-3 py-1 text-[12px] font-medium text-cb-text-2 hover:bg-cb-surface-2">
              选择本地 CSV 文件
              <input
                type="file"
                accept=".csv,.txt"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) parseCsvFile(f);
                }}
              />
            </label>
            {USE_MOCK && (
              <Button size="sm" onClick={loadSample}>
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

        {schemaCols.length > 0 && (
          <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <div className="flex flex-wrap items-center gap-2 text-[14.5px] font-semibold text-cb-text">
                  <FileSpreadsheet className="h-4 w-4 text-cb-emerald" />
                  <span>{fileName}</span>
                  <TrustBadge
                    variant={
                      uploadedInfo || USE_MOCK ? "emerald" : "amber"
                    }
                  >
                    {uploadedInfo
                      ? "已入库后端沙箱"
                      : USE_MOCK
                      ? "演示清洗完成"
                      : "仅本地预览（未入库）"}
                  </TrustBadge>
                  <TrustBadge variant="slate" className="tabular">
                    {rowCount.toLocaleString("zh-CN")} 行 · {schemaCols.length} 列
                  </TrustBadge>
                </div>
                <div
                  className={cn(
                    "mt-1 text-[12px]",
                    uploadedInfo || USE_MOCK
                      ? "text-cb-emerald"
                      : "text-cb-amber"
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

            <div className="mb-2 text-[12.5px] font-semibold text-cb-text">
              1. 字段类型推断与语义角色（TanStack Table 行内编辑）
            </div>
            <div className="mb-4 overflow-x-auto rounded-lg border border-cb-border">
              <table className="w-full border-collapse text-[12.5px]">
                <thead>
                  {schemaTable.getHeaderGroups().map((hg) => (
                    <tr
                      key={hg.id}
                      className="bg-cb-bg text-left text-cb-text-3"
                    >
                      {hg.headers.map((header) => (
                        <th
                          key={header.id}
                          className="whitespace-nowrap border-b border-cb-border px-3 py-2 font-semibold"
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
                        <td key={cell.id} className="px-3 py-2">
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

            <div className="mb-2 text-[12.5px] font-semibold text-cb-text">
              2. 清洗后数据样本预览（前 {sampleRows.length} 行）
            </div>
            <div className="overflow-x-auto rounded-lg border border-cb-border">
              <table className="w-full border-collapse text-[12.5px]">
                <thead>
                  <tr className="bg-cb-bg text-left text-cb-text-3">
                    {schemaCols.map((c) => (
                      <th
                        key={c.clean}
                        className="whitespace-nowrap border-b border-cb-border px-3 py-2 font-mono text-[12px] font-semibold"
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
                          className="tabular whitespace-nowrap px-3 py-2 text-cb-text-2"
                        >
                          {val}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        <div className="rounded-[14px] border border-cb-border bg-cb-surface p-4 shadow-cb-xs">
          <div className="mb-2.5 text-[14px] font-semibold text-cb-text">
            3. 作用域与生命周期（TTL）
          </div>
          <div className="mb-3 grid grid-cols-1 gap-3 md:grid-cols-2">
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
                  "flex cursor-pointer items-start gap-2.5 rounded-[10px] border-[1.5px] p-3 transition",
                  ttl === opt.key
                    ? "border-cb-primary bg-[#F5F9FF]"
                    : "border-cb-border bg-cb-surface hover:border-cb-border-strong"
                )}
              >
                <input
                  type="radio"
                  name="ttl"
                  checked={ttl === opt.key}
                  onChange={() => setTtl(opt.key)}
                  className="mt-1"
                />
                <div>
                  <div className="flex items-center gap-1.5 text-[13px] font-semibold text-cb-text">
                    {opt.title}
                    {opt.badge && (
                      <TrustBadge variant="blue">{opt.badge}</TrustBadge>
                    )}
                  </div>
                  <div className="mt-0.5 text-[12px] text-cb-text-3">
                    {opt.desc}
                  </div>
                </div>
              </label>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-[12px] text-cb-text-3">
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
                onClick={() =>
                  router.push(
                    `/?domain=excel&table=${encodeURIComponent(targetTableFull)}&q=${encodeURIComponent(`按城市汇总 ${fileName} 的成交额与退单率`)}`
                  )
                }
              >
                立即对该表问数 →
              </Button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
