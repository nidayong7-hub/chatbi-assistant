"use client";

import * as React from "react";
import { cn } from "@/lib/utils";

const SQL_KEYWORDS = new Set([
  "SELECT",
  "FROM",
  "WHERE",
  "AND",
  "OR",
  "GROUP",
  "BY",
  "ORDER",
  "LIMIT",
  "AS",
  "IN",
  "NOT",
  "BETWEEN",
  "CASE",
  "WHEN",
  "THEN",
  "ELSE",
  "END",
  "DISTINCT",
  "DESC",
  "ASC",
  "LIKE",
  "IS",
  "NULL",
]);

function highlightLineTokens(line: string): React.ReactNode[] {
  const tokens = line.split(/(\s+|'[^']*'|\/\*.*?\*\/|[(),;])/g);
  return tokens.map((tok, i) => {
    if (!tok) return null;
    if (tok.startsWith("/*") && tok.endsWith("*/")) {
      return (
        <span key={i} className="text-indigo-300">
          {tok}
        </span>
      );
    }
    if (tok.startsWith("'") && tok.endsWith("'")) {
      return (
        <span key={i} className="text-emerald-300">
          {tok}
        </span>
      );
    }
    if (SQL_KEYWORDS.has(tok.toUpperCase())) {
      return (
        <span key={i} className="font-semibold text-blue-300">
          {tok}
        </span>
      );
    }
    return <span key={i}>{tok}</span>;
  });
}

export function SqlCodeBlock({
  sql,
  className,
}: {
  sql: string;
  className?: string;
}) {
  const lines = sql.split("\n");
  return (
    <pre
      className={cn(
        "overflow-x-auto rounded-lg bg-slate-900 px-3.5 py-3 font-mono text-[12px] leading-[1.6] text-slate-200",
        className
      )}
    >
      {lines.map((line, idx) => {
        const isRls =
          line.includes("[AST RLS") ||
          line.includes("no_egress") ||
          line.includes("[CLS") ||
          line.includes("[BR-");
        return (
          <div
            key={idx}
            className={cn(
              "min-h-[1.4em] whitespace-pre",
              isRls &&
                "-mx-2 rounded-[3px] border-l-2 border-indigo-400 bg-indigo-500/25 px-2 text-indigo-100"
            )}
          >
            {highlightLineTokens(line)}
          </div>
        );
      })}
    </pre>
  );
}

export function SqlDiffView({
  before,
  after,
}: {
  before: string;
  after: string;
}) {
  const renderPane = (title: string, badge: string, text: string) => (
    <div className="overflow-hidden rounded-lg border border-cb-border bg-slate-900">
      <div className="flex items-center justify-between bg-slate-800 px-2.5 py-1.5 text-[11px] font-semibold text-slate-300">
        <span>{title}</span>
        <span className="font-mono text-[10.5px] text-slate-400">{badge}</span>
      </div>
      <div className="overflow-x-auto px-2.5 py-2 font-mono text-[11.5px] leading-[1.55] text-slate-200">
        {text.split("\n").map((line, i) => {
          const isAdd = line.startsWith("+");
          const isDel = line.startsWith("-");
          const isAlert = line.startsWith("!");
          return (
            <div
              key={i}
              className={cn(
                "whitespace-pre-wrap px-1.5 py-[1px]",
                isAdd &&
                  "my-[2px] border-l-2 border-emerald-500 bg-emerald-500/20 text-emerald-200",
                (isDel || isAlert) &&
                  "my-[2px] border-l-2 border-rose-500 bg-rose-500/20 text-rose-200"
              )}
            >
              {line}
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <div className="mt-2 grid grid-cols-1 gap-2.5 lg:grid-cols-2">
      {renderPane("改写前 SQL / 输入", "BEFORE", before)}
      {renderPane("AST 安全改写 / 拦截后", "AFTER", after)}
    </div>
  );
}

export function DlpHighlightedText({ text }: { text: string }) {
  const parts = text.split(/(<MASK_\d+(?::[A-Z0-9_]+)?>|<REGION_\d+>)/g);
  return (
    <>
      {parts.map((part, i) => {
        if (/^<(?:MASK_\d+(?::[A-Z0-9_]+)?|REGION_\d+)>$/.test(part)) {
          return (
            <span
              key={i}
              className="mx-[1px] inline-flex items-center gap-0.5 rounded border border-amber-500 bg-amber-100 px-1 py-0 align-baseline font-mono text-[11px] font-bold text-amber-900"
              title="Egress DLP 脱敏占位符（原始敏感值未出网）"
            >
              🛡 {part}
            </span>
          );
        }
        return <React.Fragment key={i}>{part}</React.Fragment>;
      })}
    </>
  );
}
