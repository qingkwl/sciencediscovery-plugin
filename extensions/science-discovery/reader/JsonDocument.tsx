import { useMemo, useState } from "react";

// Records-array JSON is read by its columns: a table is the default view and
// the raw text is a toggle away. Over-budget or invalid JSON stays raw with a
// notice (upstream artifact-json manifest/journey semantics). The budget mirror
// of the plugin's MAX_TABLE_BUDGET_BYTES keeps locally opened files consistent;
// the signed notice from the payload wins when both exist.
const MAX_TABLE_BUDGET_BYTES = 4_000_000;

export function JsonDocument({ content, notice }: { content: string; notice?: string }) {
  const [raw, setRaw] = useState(false);
  const overBudget = content.length > MAX_TABLE_BUDGET_BYTES;
  const invalid = useMemo(() => {
    if (overBudget) return false;
    try {
      JSON.parse(content);
      return false;
    } catch {
      return true;
    }
  }, [content, overBudget]);
  const shown = notice
    || (overBudget ? "超过表格显示预算，已按原文显示，可下载后查看。" : undefined)
    || (invalid ? "JSON 解析失败，文件可能被截断，已按原文显示。" : undefined);
  const table = useMemo(() => {
    if (overBudget) return undefined;
    try {
      const parsed: unknown = JSON.parse(content);
      if (Array.isArray(parsed) && parsed.length > 0 && parsed.every((i) => typeof i === "object" && i !== null && !Array.isArray(i))) {
        const columns: string[] = [];
        for (const item of parsed as Record<string, unknown>[]) {
          for (const key of Object.keys(item)) if (!columns.includes(key)) columns.push(key);
        }
        return { columns, rows: parsed as Record<string, unknown>[] };
      }
    } catch {
      // Not JSON after all; the raw text is what the reader should see.
    }
    return undefined;
  }, [content, overBudget]);
  const pretty = useMemo(() => {
    try {
      return JSON.stringify(JSON.parse(content), null, 2);
    } catch {
      return content;
    }
  }, [content]);
  return (
    <div className="json-view">
      <div className="json-view-bar">
        {shown ? <span className="doc-note">{shown}</span> : null}
        <button aria-pressed={raw} onClick={() => setRaw((v) => !v)} type="button">
          {raw ? "表格" : "Raw"}
        </button>
      </div>
      {raw || !table ? (
        <pre className="tab-content-source">{pretty}</pre>
      ) : (
        <div className="data-view">
          <div className="data-scroll">
            <table className="data-table">
              <thead>
                <tr>
                  <th aria-hidden="true" className="data-gutter" />
                  {table.columns.map((column) => (
                    <th key={column}>{column}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {table.rows.map((row, index) => (
                  <tr key={index}>
                    <td aria-hidden="true" className="data-gutter">{index + 1}</td>
                    {table.columns.map((column) => (
                      <td key={column} title={String(row[column] ?? "")}>{String(row[column] ?? "")}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="data-caption">{table.rows.length} 条记录</p>
        </div>
      )}
    </div>
  );
}
