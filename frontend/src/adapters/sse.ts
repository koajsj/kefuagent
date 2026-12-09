import type { RequestOptions } from "../types";

const EOF_TIMEOUT_MS = 10_000;
const hasId = (value: unknown) => typeof value === "string" && value.length > 0;

export async function readEvents(
  response: Response,
  onEvent: NonNullable<RequestOptions["onEvent"]>,
) {
  if (
    !response.headers.get("content-type")?.includes("text/event-stream") ||
    !response.body
  )
    throw new Error("服务器未返回 SSE；结果可能未知，请核实记录。");
  const reader = response.body.getReader(),
    decoder = new TextDecoder();
  let buffer = "",
    terminal = false;
  let endTimer: number | undefined;
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      buffer = buffer.replace(/\r\n/g, "\n");
      let boundary: number;
      while ((boundary = buffer.indexOf("\n\n")) >= 0) {
        if (boundary > 262144) throw new Error("流式响应超出安全大小限制。");
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let event = "message";
        const data: string[] = [];
        for (const line of frame.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
        }
        if (!data.length) continue;
        const payload = JSON.parse(data.join("\n"));
        const failed = event === "failed" || event === "timed_out";
        if (!failed && event !== "completed" && event !== "pending") {
          onEvent(event, payload);
          continue;
        }
        // The frame can arrive before the HTTP body is successfully closed.
        let ended = done;
        if (!ended && !buffer) {
          ended = await Promise.race([
            reader.read().then(({ done }) => done),
            new Promise<false>((resolve) => {
              endTimer = window.setTimeout(() => resolve(false), EOF_TIMEOUT_MS);
            }),
          ]);
        }
        if (!ended || buffer || decoder.decode())
          throw new Error("流式响应未完整结束。请刷新记录并保留原请求标识。");
        if (failed) {
          if (payload?.status === "failed" && hasId(payload.call_id) && payload.result_unknown === false) {
            onEvent("discard", {});
            terminal = true;
            return payload;
          }
          throw Object.assign(
            new Error(
              "调用失败或结果未知：" + (payload?.error_category || event),
            ),
            { code: payload?.error_category || event, status: payload?.status_code, resultUnknown: payload?.result_unknown !== false },
          );
        }
        const pending = event === "pending" && hasId(payload?.call_id) && payload.result_unknown === true;
        const completed = event === "completed" && payload?.result_unknown !== true && (
          (payload?.status === "received" && hasId(payload.message_id)) ||
          (["answered", "unresolved"].includes(payload?.status) && hasId(payload.call_id))
        );
        if (!pending && !completed)
          throw new Error("流式回执不完整。请刷新记录并保留原请求标识。");
        onEvent(event, payload);
        terminal = true;
        return pending ? { ...payload, status: "running" } : payload;
      }
      if (buffer.length > 262144) throw new Error("流式响应超出安全大小限制。");
      if (done) break;
    }
    throw new Error("连接中断，结果未知。请刷新记录，重试时保留原请求标识。");
  } finally {
    window.clearTimeout(endTimer);
    try {
      if (!terminal) onEvent("discard", {});
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
}
