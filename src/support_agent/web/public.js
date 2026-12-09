import { websiteBootstrap } from "./widget-bootstrap.js";
import { readEvents } from "./stream.js";
import { sessionState } from "./storage.js";
import {
  el,
  button,
  message,
  heading,
  label,
  textArea,
  actions,
  date,
} from "./ui.js";
import { requestIdentity, explain, StaleResponse, readHistoryByIds } from "./api.js";
const root = document.querySelector("#public-app"),
  pid = location.pathname.split("/").pop();
let info,
  session,
  busy = false,
  pending = {},
  endPending = false,
  ratingPending = false,
  ratingWriting = false,
  ratingEpoch = 0,
  requestEpoch = 0,
  sendController,
  offset = 0,
  historyEpoch = 0,
  historyPending = null,
  historyNeedsCheck = false,
  runtimeEpoch = 0,
  runningCall = false,
  pollTimer, pollController, pollGeneration = 0, pollFailures = 0, pollInFlight = false, wakeRequested = false,
  latestId = null, pageStopped = false, conversationClosed = false, conversationVersion = 0;
const displayedIds = new Set();
const key = "support.visitor." + pid + "." + (new URL(location.href).searchParams.get("site") || "untrusted");
const feedback = el("div"),
  ratingArea = el("section", {class:"public-rating"}),
  historyCheck = el("p", {role: "status", hidden: true}),
  thread = el("div", {
    class: "thread",
    role: "log",
    "aria-label": "会话消息",
  }),
  runs = el("div", { class: "note" }),
  body = textArea("content", "", {
    required: true,
    maxLength: 2000,
    rows: 3,
    placeholder: "请描述需要帮助的问题",
  });
const send = el("button", { type: "submit", class: "primary" }, "发送"),
  older = button("查看更早消息", () =>
    loadHistory(offset + 50).catch(showError),
  );
async function api(path = "", options = {}) {
  const requestSession = session;
  const epoch = requestEpoch;
  const ensureCurrent = () => {
    if (session !== requestSession || epoch !== requestEpoch) throw new StaleResponse();
    if (options.signal?.aborted) throw new DOMException("请求已取消。", "AbortError");
  };
  try {
    const response = await fetch("/api/v1/public/" + pid + path, {
      method: options.method || "GET",
      credentials: "omit",
      cache: "no-store",
      signal: options.signal,
      headers: {
        ...(requestSession ? { Authorization: "Visitor " + requestSession.token } : {}),
        ...(options.body ? { "Content-Type": "application/json" } : {}),
      },
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
    ensureCurrent();
    if (response.ok && options.onEvent) {
      const result = await readEvents(response, (event, value) => {
        if (session === requestSession && epoch === requestEpoch) options.onEvent(event, value);
      });
      ensureCurrent();
      return result;
    }
    const result = response.status === 204 ? null : await response.json();
    ensureCurrent();
    if (!response.ok) {
      const err = new Error(
        explain(result?.error?.code) || "客服暂时不可用，请稍后再试。",
      );
      err.code = result?.error?.code;
      err.status = response.status;
      throw err;
    }
    const status = response.headers.get("X-Conversation-Status");
    const version = Number(response.headers.get("X-Conversation-Version")) || 0;
    if ((status === "closed" || status === "open") && version >= conversationVersion) {
      conversationVersion = version;
      conversationClosed = status === "closed";
      send.disabled = busy || conversationClosed;
      if (conversationClosed) runs.textContent = "会话已结束，可查看历史或重新开始。";
    }
    return result;
  } catch (error) {
    ensureCurrent();
    throw error;
  }
}
function showError(error) {
  if (["StaleResponse", "AbortError"].includes(error.name)) return;
  if (!endPending && !error.resultUnknown && (
    ["visitor_authentication_required", "publication_revoked", "visitor_access_revoked"].includes(error.code) ||
    [401, 403, 404, 410].includes(error.status)
  )) {
    finishEnd();
  }
  feedback.replaceChildren(
    message(
      error instanceof TypeError
        ? "连接中断，结果可能已保存。请先刷新消息；重试相同问题会复用请求标识。"
        : error.message,
      "error",
    ),
  );
}
function save() {
  return sessionState.set(key, JSON.stringify({ session, pending_by_input: pending, end_pending: endPending, rating_pending: ratingPending }));
}
const newMessages = button("有新消息，查看最新", () => loadHistory(0).catch(showError));
newMessages.hidden = true;
async function loadHistory(next = 0, options = {}) {
  const ticket = ++historyEpoch;
  const generation = pollGeneration;
  historyPending = ticket;
  const current = () => ticket === historyEpoch && generation === pollGeneration && !document.hidden && !pageStopped;
  try {
    const rows = await api(`/sessions/${session.id}/messages?limit=50&offset=${next}`, options);
    if (current()) renderHistory(rows, next);
  } catch (error) {
    if (current()) throw error;
  } finally {
    if (historyPending === ticket) historyPending = null;
    if (current() && historyNeedsCheck) wakeHistory();
  }
}
function renderHistory(rows, next) {
  offset = next;
  if (next === 0) { latestId = rows.at(-1)?.id || null; newMessages.hidden = true; }
  paintHistory(rows);
  older.disabled = rows.length < 50;
  if (next === 0) thread.scrollTop = thread.scrollHeight;
}
function paintHistory(rows) {
  displayedIds.clear();
  rows.forEach(m => displayedIds.add(m.id));
  if (historyNeedsCheck) return;
  thread.replaceChildren(...rows.map(renderMessage));
  if (!rows.length) thread.append(message("请发送您的问题。"));
}
function renderMessage(m) {
  return el(
        "article",
        { class: "message " + m.role },
        el(
          "div",
          { class: "message-label" },
          (m.role === "user" ? "您" : "客服") + " · " + date(m.created_at),
        ),
        el("div", {}, m.content),
        ...(m.tool_results || []).map((t) =>
          el(
            "details",
            {},
            el("summary", {}, t.name + " · " + t.status),
            el(
              "pre",
              {},
              JSON.stringify(t.data ?? { error: t.error_category }, null, 2),
            ),
          ),
        ),
        m.citations.length
          ? el(
              "div",
              { class: "citations" },
              ...m.citations.map((c, i) =>
                el(
                  "p",
                  {},
                  `[${i + 1}] ${c.document_name}${c.page ? " · 第 " + c.page + " 页" : ""}：${c.quote}`,
                ),
              ),
            )
          : null,
      );
}
async function loadRating() {
  if (!session || endPending || ratingWriting) return;
  const sid = session.id;
  const epoch = ++ratingEpoch;
  const existing = await api(`/sessions/${sid}/feedback`);
  if (session?.id !== sid || endPending || epoch !== ratingEpoch || ratingWriting) return;
  ratingPending = false;
  save();
  renderRating(sid, existing);
}
function renderRating(sid, existing) {
  const rating = el("select", {name:"rating", required:true}, el("option",{value:"satisfied", selected:existing?.rating === "satisfied"},"满意"), el("option",{value:"dissatisfied", selected:existing?.rating === "dissatisfied"},"不满意"));
  const comment = textArea("comment", existing?.comment || "", {maxLength:1000, rows:2, placeholder:"可选：告诉我们您的体验"});
  const result = el("div");
  const submit = el("button", {type:"submit"}, existing ? "更新评价" : "提交评价");
  const form = el("form", {}, label("服务评价", rating), label("评价内容（选填）", comment), submit, result);
  form.addEventListener("submit", async e => {
    e.preventDefault();
    if (submit.disabled || ratingPending || ratingWriting || session?.id !== sid) return;
    submit.disabled = true;
    ratingPending = true;
    ++ratingEpoch;
    const persisted = save();
    ratingWriting = true;
    try {
      const saved = await api(`/sessions/${sid}/feedback`, {method:"POST", body:{rating:rating.value, comment:comment.value.trim() || null}});
      if (!["satisfied", "dissatisfied"].includes(saved?.rating)) throw new Error("评价回执不完整。");
      if (session?.id === sid && !endPending) {
        ratingPending = false;
        save();
        renderRating(sid, saved);
      }
    } catch (error) {
      if (session?.id === sid && !endPending) {
        const status = message(
          !error.status || error.status >= 500
            ? "评价结果可能未知，请先核对当前评价。" + (persisted ? "" : " 核对状态仅保存在本页。")
            : error.message,
          "error",
        );
        result.replaceChildren(status, button("核对评价", () => loadRating().catch(e => { status.textContent = e.message; })));
      }
    }
    finally { ratingWriting = false; submit.disabled = ratingPending || endPending; }
  });
  ratingArea.replaceChildren(el("h2", {}, "服务评价"), existing ? el("p", {class:"note"}, "已评价 · " + date(existing.created_at)) : null, form);
}
async function runtime() {
  if (!session || endPending) return;
  const ticket = ++runtimeEpoch;
  let result;
  try { result = await api(`/sessions/${session.id}/status`); }
  catch (error) { if (ticket === runtimeEpoch) throw error; return; }
  if (ticket !== runtimeEpoch) return;
  runningCall = result?.status === "running";
  runs.textContent = result
    ? `${{ model_running: "模型请求中", retrieving: "检索知识中", tool_running: "只读工具执行中", completed: "已完成", failed: "调用失败" }[result.phase] || result.phase}${result.error_category ? " · " + result.error_category : ""}`
    : "";
}
async function start() {
  if (busy) return;
  busy = true;
  try {
    session = await api("/sessions", { method: "POST", body: { bootstrap_token: await websiteBootstrap(pid, assertion => api("/bootstrap", { method: "POST", body: assertion })) } });
    pending = {};
    endPending = false;
    ratingPending = false;
    body.value = "";
    save();
    render();
    await loadHistory();
    await loadRating();
  } finally {
    busy = false;
    send.disabled = conversationClosed;
  }
}

async function end(restart = false) {
  if (busy || ratingWriting || !session || endPending) return;
  endPending = true;
  const persisted = save();
  ++requestEpoch;
  ++pollGeneration;
  ++historyEpoch;
  ++runtimeEpoch;
  clearTimeout(pollTimer);
  pollController?.abort();
  busy = true;
  render();
  try {
    const receipt = await api(`/sessions/${session.id}/end`, { method: "POST" });
    if (receipt !== null) throw new Error("结束回执不完整。");
  } catch (error) {
    if (error.status && error.status < 500 && error.status !== 401) {
      endPending = false;
      save();
      render();
      throw error;
    }
    throw Object.assign(new Error("结束结果未知，请先核对会话状态。" + (persisted ? "" : " 核对状态仅保存在本页。")), { resultUnknown: true });
  } finally {
    busy = false;
    if (session && endPending) render();
  }
  finishEnd();
  if (restart) await start();
}

function finishEnd() {
  if (session && Object.keys(pending).length)
    sessionState.set(key + ".pending." + session.id, JSON.stringify(pending));
  session = null;
  pending = {};
  endPending = false;
  ratingPending = false;
  body.value = "";
  sessionState.remove(key);
  render();
}

async function reviewEnd() {
  if (busy || !session || !endPending) return;
  busy = true;
  try {
    const result = await api(`/sessions/${session.id}/lifecycle`);
    if (result?.status === "ended") finishEnd();
    else if (result?.status === "active") {
      endPending = false;
      save();
      render();
      await loadHistory();
      await runtime();
      await loadRating();
    } else throw new Error("会话状态无法确认。");
  } catch (error) {
    if (session && endPending) {
      render();
      feedback.replaceChildren(message("无法核对结束状态，请稍后重试。", "error"));
    } else showError(error);
  } finally {
    busy = false;
    if (session && !endPending) send.disabled = conversationClosed;
  }
}

function schedulePoll(delay = conversationClosed ? 30000 : 5000) {
  clearTimeout(pollTimer);
  if (session && !endPending && !document.hidden && !pageStopped) pollTimer = setTimeout(poll, delay);
}
async function poll() {
  if (!session || endPending || document.hidden || pageStopped || pollInFlight) return;
  const generation = pollGeneration;
  const controller = new AbortController();
  pollController = controller;
  pollInFlight = true;
  wakeRequested = false;
  let more = false;
  const pageEpoch = historyEpoch;
  const currentPage = () => generation === pollGeneration && pageEpoch === historyEpoch &&
    !controller.signal.aborted && !document.hidden && !pageStopped;
  try {
    if (historyPending === pageEpoch) return;
    if (historyNeedsCheck) {
      const ids = [...displayedIds];
      const anchor = latestId;
      const checked = await readHistoryByIds(anchor ? [...ids, anchor] : ids,
        query => api(`/sessions/${session.id}/messages?${query}`, {signal: controller.signal}), currentPage);
      if (!checked || !currentPage()) return;
      const rows = ids.flatMap(id => checked.get(id) || []);
      if (anchor && !checked.has(anchor)) latestId = rows.at(-1)?.id || null;
      historyNeedsCheck = false;
      historyCheck.hidden = true;
      paintHistory(rows);
    }
    if (busy) return;
    const anchor = latestId;
    const query = anchor ? `limit=100&after=${encodeURIComponent(anchor)}` : "limit=50&offset=0";
    const rows = await api(`/sessions/${session.id}/messages?${query}`, {signal:controller.signal});
    if (!currentPage() || busy) return;
    if (!anchor && offset === 0) renderHistory(rows, 0);
    else if (rows.length) {
      latestId = rows.at(-1).id;
      more = Boolean(anchor) && rows.length === 100;
      if (offset === 0) {
        if (!displayedIds.size) thread.replaceChildren();
        for (const row of rows) if (!displayedIds.has(row.id)) { displayedIds.add(row.id); thread.append(renderMessage(row)); }
      } else newMessages.hidden = false;
    }
    if (!more && (runningCall || rows.some(row => row.source === "agent"))) runtime().catch(showError);
    pollFailures = 0;
  } catch (error) {
    if (currentPage() && !['StaleResponse', 'AbortError'].includes(error.name)) {
      if (error.code === "history_cursor_unavailable") { requireHistoryCheck(); wakeRequested = true; return; }
      if (['visitor_authentication_required', 'publication_revoked', 'visitor_access_revoked'].includes(error.code) || [401, 403, 404, 410].includes(error.status)) {
        showError(error); return;
      }
      if (!error.status || error.status >= 500) requireHistoryCheck();
      if (historyNeedsCheck) historyCheck.replaceChildren("历史消息暂时无法核验。", button("重试核验", wakeHistory));
      pollFailures = Math.min(pollFailures + 1, 4);
    }
  } finally {
    pollInFlight = false;
    if (pollController === controller) pollController = null;
    if (session) schedulePoll(wakeRequested ? 0 : more ? 100 : generation === pollGeneration ? Math.min(60000, (conversationClosed ? 30000 : 5000) * 2 ** pollFailures) : 5000);
  }
}
function wakeHistory() {
  if (!session || endPending || document.hidden || pageStopped) return;
  wakeRequested = true;
  if (!pollInFlight) schedulePoll(0);
}
function requireHistoryCheck() {
  if (historyNeedsCheck) return;
  historyNeedsCheck = true;
  thread.replaceChildren();
  historyCheck.hidden = false;
  historyCheck.textContent = "正在重新核验历史消息…";
  feedback.querySelector(".message.assistant")?.remove();
}
function resumePolling() {
  if (!session || endPending || document.hidden || pageStopped) return;
  pollController?.abort();
  requireHistoryCheck();
  if (!busy) runtime().catch(showError);
  wakeHistory();
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { ++pollGeneration; ++historyEpoch; clearTimeout(pollTimer); pollController?.abort(); }
  else resumePolling();
});
window.addEventListener('pagehide', () => {
  pageStopped = true;
  ++pollGeneration;
  ++historyEpoch;
  clearTimeout(pollTimer);
  pollController?.abort();
  sendController?.abort();
  feedback.querySelector(".message.assistant")?.remove();
});
window.addEventListener('pageshow', () => { pageStopped = false; resumePolling(); });
window.addEventListener('online', resumePolling);
function render() {
  ++pollGeneration;
  ++historyEpoch;
  ++runtimeEpoch;
  historyPending = null;
  runningCall = false;
  pollController?.abort();
  historyNeedsCheck = false;
  historyCheck.hidden = true;
  displayedIds.clear();
  conversationClosed = false;
  conversationVersion = 0;
  send.disabled = busy;
  latestId = null;
  offset = 0;
  older.disabled = true;
  newMessages.hidden = true;
  thread.replaceChildren();
  ratingArea.replaceChildren();
  if (session && ratingPending && !endPending)
    ratingArea.replaceChildren(message("评价结果待核对。"), button("核对评价", () => loadRating().catch(showError)));
  feedback.replaceChildren();
  runs.textContent = "";
  schedulePoll();
  const startButton = button(
    "开始会话",
    () => start().catch(showError),
    "primary",
  );
  const composer = el(
    "form",
    { class: "composer" },
    label("您的问题", body),
    actions(send),
  );
  composer.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy || !session || endPending || conversationClosed) return;
    const content = body.value.trim();
    if (!content) return;
    const requestSession = session;
    const outgoing = new AbortController();
    sendController = outgoing;
    ++runtimeEpoch;
    busy = true;
    send.disabled = true;
    feedback.replaceChildren();
    let persisted = true;
    try {
      const identity = await requestIdentity({ content });
      if (outgoing.signal.aborted || session !== requestSession) return;
      const requestKey = pending[identity.digest]?.key || identity.key;
      pending[identity.digest] = { key: requestKey };
      persisted = save();
      const preview = el("article", { class: "message assistant", "aria-live": "polite" });
      feedback.append(preview);
      const result = await api(`/sessions/${session.id}/turns/stream`, {
        method: "POST",
        body: { content, idempotency_key: requestKey },
        signal: outgoing.signal,
        onEvent(event, value) {
          if (event === "stage") runs.textContent = { pending: "等待执行", retrieving: "检索知识中", model_running: "模型请求中", tool_running: "只读工具执行中" }[value.phase] || value.phase;
          if (event === "delta") preview.textContent += value.text;
          if (event === "discard") preview.textContent = "";
        },
      });
      if (outgoing.signal.aborted || session !== requestSession) return;
      if (!["received", "answered", "unresolved", "failed", "running"].includes(result?.status) || (result.status === "received" && typeof result.message_id !== "string"))
        throw new Error("发送回执不完整。已保留原请求标识。");
      if (result.status !== "running") {
        delete pending[identity.digest];
        if (result.status !== "failed" && body.value.trim() === content) body.value = "";
        save();
      }
      feedback.replaceChildren(
        message(
          result.status === "received"
            ? "消息已发送，等待人工客服回复。"
            : result.status === "failed"
            ? "回复失败：" + result.error_category
            : result.status === "running"
              ? "请求仍在执行。请稍后刷新消息或重试同一问题。"
              : result.status === "unresolved"
                ? "当前资料不足以确认，请补充问题或联系企业。"
                : "已收到客服回复。",
          result.status === "failed" ? "error" : "",
        ),
      );
      if (result.status === "received") runs.textContent = "等待人工客服回复";
      else await runtime();
      await loadRating();
    } catch (error) {
      if (outgoing.signal.aborted || session !== requestSession) return;
      if (session === requestSession && !["StaleResponse", "AbortError"].includes(error.name) &&
          (error.resultUnknown || !error.status || error.status >= 500 || ["delivery_changed", "evidence_changed"].includes(error.code))) requireHistoryCheck();
      showError(error);
      if (session === requestSession) {
        if (!persisted) feedback.append(message("浏览器未能持久保存请求标识，刷新前请先核对消息。", "error"));
        runtime().catch(showError);
      }
    } finally {
      if (sendController === outgoing) sendController = undefined;
      busy = false;
      send.disabled = conversationClosed;
      if (session === requestSession) wakeHistory();
    }
  });
  root.replaceChildren(
    heading(
      info.name,
      info.mode === "demo"
        ? "离线演示 · 确定性响应，未连接真实模型"
        : "在线客服 · 回答请结合引用来源核实",
    ),
    feedback,
    ...(session && endPending
      ? [
          message("会话结束结果待核对。核对前暂停显示内容及发送消息。"),
          actions(
            button("核对结束状态", reviewEnd),
            button("返回入口", () => {
              if (busy) return;
              finishEnd();
              feedback.replaceChildren(message("已退出本页会话，服务端结束状态未确认。"));
            }),
          ),
        ]
      : session
      ? [
          actions(
            button("刷新消息", () => loadHistory().catch(showError)),
            older,
            button("最新消息", () => loadHistory(0).catch(showError)),
            button("重新开始", () => {
              if (!busy && confirm("结束当前会话并重新开始？")) end(true).catch(showError);
            }),
            button("结束会话", () => end().catch(showError)),
          ),
          historyCheck, thread,
          newMessages,
          runs,
          composer,
          ratingArea,
        ]
      : [
          message(
            "开始后会创建独立访客会话。会话令牌仅保存在当前浏览器标签页，12 小时后失效。",
          ),
          startButton,
        ]),
    el("footer", {}, "请勿发送密码、API Key 或其他敏感凭证。"),
  );
}
try {
  if (!/^[0-9a-f-]{36}$/.test(pid)) throw new Error("客服链接无效。");
  info = await api();
  document.title = info.name + " · 在线客服";
  try {
    const stored = JSON.parse(sessionState.get(key) || "null");
    session = stored?.session;
    pending = stored?.pending_by_input || (stored?.pending?.digest ? { [stored.pending.digest]: stored.pending } : {});
    endPending = stored?.end_pending === true;
    ratingPending = stored?.rating_pending === true;
    if (session && !endPending && new Date(session.expires_at) <= new Date()) {
      session = null;
      pending = {};
      sessionState.remove(key);
    }
  } catch {
    session = null;
    pending = {};
  }
  render();
  if (session && !endPending) {
    try {
      await loadHistory();
      await runtime();
      await loadRating();
    } catch (error) {
      showError(error);
    }
  }
} catch (error) {
  root.replaceChildren(
    heading("客服暂不可用", "入口可能尚未发布、已下线或配置已变更。"),
    message(error.message, "error"),
  );
}
