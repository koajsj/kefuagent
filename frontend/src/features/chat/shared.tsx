import { Button } from "@heroui/react";
import { Link } from "react-router-dom";
import type { Row } from "../../types";
export const phases: Record<string, string> = {
  pending: "等待执行",
  retrieving: "知识检索中",
  model_running: "模型请求中",
  tool_running: "工具执行中",
  completed: "已完成",
  failed: "失败",
};
export const date = (value: string) =>
  value ? new Date(value).toLocaleString("zh-CN") : "未知";
export const errorText = (error: any) =>
  error.code === "version_conflict"
    ? "会话已被其他人更新，请重新打开后操作。"
    : error.message || "请求失败";
// Reconcile only messages captured when the bounded Demo check began.
export function reconcileDemoHistory(current: Row[], checked: Row[], capturedIds: string[]): Row[] {
  const byId = new Map(checked.map((message) => [message.id, message]));
  const captured = new Set(capturedIds);
  return current.map((message) => !captured.has(message.id) ? message : byId.get(message.id) ?? (message.role === "user" || message.source === "manual" ? message : {
    id: message.id, role: message.role, created_at: message.created_at, model_call_id: message.model_call_id,
    content: "[知识来源已失效或无法确认]", citations: [], metadata: { redacted: true },
  }));
}
export function historyIdsQuery(ids: string[], demo = false): string {
  const query = new URLSearchParams(demo ? { revalidate: "1" } : undefined);
  ids.forEach((id) => query.append("id", id));
  return query.toString();
}
export async function readHistoryByIds(
  ids: string[],
  load: (query: string) => Promise<Row[]>,
  isCurrent: () => boolean,
): Promise<Map<string, Row> | null> {
  const unique = [...new Set(ids)];
  const checked = new Map<string, Row>();
  for (let start = 0; start < unique.length && isCurrent(); start += 100) {
    for (const row of await load(historyIdsQuery(unique.slice(start, start + 100)))) {
      checked.set(row.id, row);
    }
  }
  return isCurrent() ? checked : null;
}
export function appendHistory(current: Row[], rows: Row[]): Row[] {
  const existing = new Set(current.map((row) => row.id));
  return [...current, ...rows.filter((row) => !existing.has(row.id))];
}
export function Message({
  message: m,
  visitor = false,
  showSourceId = false,
  highlight = false,
}: {
  message: Row;
  visitor?: boolean;
  showSourceId?: boolean;
  highlight?: boolean;
}) {
  const citations = m.citations || m.metadata?.citations || [];
  return (
    <article className={`message ${m.role}${highlight ? " message-highlight" : ""}`} id={highlight ? "memory-source" : undefined}>
      <div className="message-label">
        {m.role === "user"
          ? visitor
            ? "您"
            : "用户"
          : m.role === "tool"
            ? "工具"
            : m.source === "manual"
              ? "人工回复"
              : "客服助手"}{" "}
        · {date(m.created_at)}
      </div>
      <p>{m.content || "工具调用请求"}</p>
      {showSourceId && (
        <div className="message-memory">
          <Link
            to="/memory"
            state={{
              source: m.id,
              quote: String(m.content || "").slice(0, 300),
            }}
          >
            保存为个人记忆
          </Link>
          <details>
            <summary>查看来源消息 ID</summary>
            <small className="message-source">{m.id}</small>
          </details>
        </div>
      )}
      {!!citations.length && (
        <div className="citations">
          {citations.map((c: any, i: number) => (
            <p key={i}>
              [{i + 1}] {c.document_name}
              {c.page ? ` · 第 ${c.page} 页` : ""}：{c.quote}
            </p>
          ))}
        </div>
      )}
      {m.metadata?.tool_calls && (
        <details>
          <summary>调用信息</summary>
          <pre>{JSON.stringify(m.metadata.tool_calls, null, 2)}</pre>
        </details>
      )}
      {m.tool_results?.map((t: any, i: number) => (
        <details key={i}>
          <summary>
            {t.name} · {t.status}
          </summary>
          <pre>
            {JSON.stringify(t.data ?? { error: t.error_category }, null, 2)}
          </pre>
        </details>
      ))}
    </article>
  );
}
export function Pager({
  offset,
  count,
  size,
  onChange,
}: {
  offset: number;
  count: number;
  size: number;
  onChange: (offset: number) => void;
}) {
  return (
    <div className="message-pagination">
      <Button
        variant="secondary"
        isDisabled={!offset}
        onPress={() => onChange(Math.max(0, offset - size))}
      >
        上一页
      </Button>
      <span>第 {Math.floor(offset / size) + 1} 页</span>
      <Button
        variant="secondary"
        isDisabled={count < size}
        onPress={() => onChange(offset + size)}
      >
        下一页
      </Button>
    </div>
  );
}
