import { ReplySuggestions } from "./ReplySuggestions";
import { Button } from "@heroui/react";
import { useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { useThreadScroll } from "../../hooks/useThreadScroll";
import { useApp } from "../../app/context";
import type {
  Row,
  Conversation as ConversationRecord,
  Agent,
  TurnOutcome,
} from "../../types";
import { requestIdentity, staffSendIdentity } from "../../adapters/identity";
import { sessionState } from "../../adapters/storage";
import { explain } from "../../adapters/errors";
import { Message, Pager, date, errorText, phases, appendHistory, historyIdsQuery, reconcileDemoHistory, readHistoryByIds } from "./shared";
import { Operations } from "./Operations";
import { PersonalReplies, PersonalViews } from "./PersonalTools";
import { RunInspector } from "./RunInspector";
export function ChatPage({ defaultQueue = "all" }: { defaultQueue?: string }) {
  const { api, tenant, user, notify } = useApp();
  const location = useLocation();
  const source = location.state as { conversationId?: string; messageId?: string } | null;
  const [rows, setRows] = useState<ConversationRecord[]>([]),
    [offset, setOffset] = useState(0),
    [filters, setFilters] = useState<Record<string, string>>({ queue: defaultQueue }),
    [filterFormVersion, setFilterFormVersion] = useState(0),
    [operators, setOperators] = useState<Row[] | null>(null),
    [operatorsError, setOperatorsError] = useState(""),
    [selected, setSelected] = useState<ConversationRecord | null>(null),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [busy, setBusy] = useState(false),
    [reload, setReload] = useState(0),
    [opening, setOpening] = useState(false),
    [creating, setCreating] = useState(false),
    [subject, setSubject] = useState("");
  const openEpoch = useRef(0),
    listEpoch = useRef(0),
    listLoading = useRef(false),
    createPending = useRef(false),
    operatorEpoch = useRef(0);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      ++openEpoch.current;
    };
  }, []);
  useEffect(() => {
    const ctrl = new AbortController();
    const ticket = ++listEpoch.current;
    listLoading.current = true;
    setLoading(true);
    setError("");
    api
      .request<ConversationRecord[]>(
        `/conversations?${new URLSearchParams({ limit: "20", offset: String(offset), ...Object.fromEntries(Object.entries(filters).filter(([, v]) => v)) })}`,
        { signal: ctrl.signal },
      )
      .then((result) => {
        if (!ctrl.signal.aborted && ticket === listEpoch.current) setRows(result);
      })
      .catch((e) => {
        if (!ctrl.signal.aborted && ticket === listEpoch.current) { setRows([]); setError(errorText(e)); }
      })
      .finally(() => {
        if (!ctrl.signal.aborted) { listLoading.current = false; setLoading(false); }
      });
    return () => { ctrl.abort(); listLoading.current = false; };
  }, [api, tenant, offset, filters, reload]);
  async function loadOperators() {
    const ticket = ++operatorEpoch.current;
    setOperatorsError("");
    try {
      const result = await api.request<Row[]>("/workspace/operators");
      if (alive.current && ticket === operatorEpoch.current)
        setOperators(result);
    } catch (e) {
      if (alive.current && ticket === operatorEpoch.current)
        setOperatorsError(errorText(e));
    }
  }
  useEffect(() => {
    setOperators(null);
    loadOperators();
    return () => {
      ++operatorEpoch.current;
    };
  }, [api, tenant]);
  async function open(id: string, force = false) {
    if (busy && !force) return;
    const ticket = ++openEpoch.current;
    setOpening(true);
    setError("");
    try {
      const result = await api.request<ConversationRecord>(
        `/conversations/${id}`,
      );
      if (alive.current && ticket === openEpoch.current) setSelected(result);
    } catch (e) {
      if (alive.current && ticket === openEpoch.current) setError(errorText(e));
    } finally {
      if (alive.current && ticket === openEpoch.current) setOpening(false);
    }
  }
  useEffect(() => {
    if (source?.conversationId) void open(source.conversationId);
  }, [source?.conversationId]);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>, stopped = false, failures = 0;
    let ctrl: AbortController | undefined;
    const schedule = (delay = 5000) => { clearTimeout(timer); if (!stopped && !document.hidden) timer = setTimeout(poll, delay); };
    async function poll() {
      if (stopped || document.hidden) return;
      if (listLoading.current) { schedule(); return; }
      ctrl = new AbortController();
      const ticket = ++listEpoch.current;
      try {
        const result = await api.request<ConversationRecord[]>(`/conversations?${new URLSearchParams({ limit: "20", offset: String(offset), ...Object.fromEntries(Object.entries(filters).filter(([, v]) => v)) })}`, { signal: ctrl.signal });
        if (!stopped && !ctrl.signal.aborted && ticket === listEpoch.current) { setRows(result); failures = 0; }
      } catch { if (!ctrl.signal.aborted) failures = Math.min(4, failures + 1); }
      finally { schedule(Math.min(60000, 5000 * 2 ** failures)); }
    }
    const visibility = () => { if (document.hidden) { clearTimeout(timer); ctrl?.abort(); } else schedule(); };
    document.addEventListener("visibilitychange", visibility);
    schedule();
    return () => { stopped = true; clearTimeout(timer); ctrl?.abort(); document.removeEventListener("visibilitychange", visibility); };
  }, [api, tenant, offset, filters]);
  async function create(e: React.FormEvent) {
    e.preventDefault();
    if (!subject.trim() || createPending.current || busy || opening) return;
    createPending.current = true;
    setCreating(true);
    setError("");
    let persisted = true;
    try {
      const payload = { subject: subject.trim(), channel: "web" };
      const identity = await requestIdentity(payload);
      if (!alive.current) return;
      // Keep separate unresolved identities when the operator edits then restores a title.
      const keyName = `support.pending.conversation-create.${api.mode}.${tenant}.${user.id}.${identity.digest}`;
      const requestKey = sessionState.get(keyName) || identity.key;
      persisted = sessionState.set(keyName, requestKey);
      const result = await api.request<ConversationRecord>("/conversations", {
        method: "POST",
        body: { ...payload, idempotency_key: requestKey },
      });
      // A response received after navigation was not acknowledged by this workspace.
      if (!alive.current) return;
      if (
        !result || typeof result.id !== "string" ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(result.id) ||
        result.tenant_id !== tenant || result.created_by !== user.id
      )
        throw new Error("会话创建响应不完整或归属不符，结果仍未知。已保留原请求标识，请核对列表或使用相同标题重试。");
      sessionState.remove(keyName);
      notify("会话已就绪。后续加载失败时，请从列表重新打开，无需再次创建。");
      setSubject("");
      setOffset(0);
      setReload((v) => v + 1);
      await open(result.id);
    } catch (e) {
      if (alive.current) setError(errorText(e) + (persisted ? "" : " 浏览器无法持久保存请求标识；请勿刷新，先核对会话列表。"));
    } finally {
      createPending.current = false;
      if (alive.current) setCreating(false);
    }
  }
  return (
    <>
      <header className="page-heading">
        <div>
          <h1>客服会话</h1>
          <p>企业知识、人工协作与每一步处理记录。</p>
        </div>
        <form onSubmit={create} className="actions">
          <input
            aria-label="新会话标题"
            value={subject}
            disabled={creating}
            onChange={(e) => setSubject(e.target.value)}
            placeholder="新会话标题"
            required
            maxLength={160}
          />
          <Button
            variant="primary"
            className="primary"
            type="submit"
            isDisabled={busy || opening || creating}
          >
            新建会话
          </Button>
        </form>
      </header>
      {error && (
        <p className="error" role="alert">
          {error}
          <Button variant="secondary" onPress={() => setReload((v) => v + 1)}>
            重试
          </Button>
        </p>
      )}
      <div className="chat-layout">
        <aside className="conversation-sidebar">
          <PersonalViews key={`${api.mode}.${tenant}.${user.id}`} filters={filters} onApply={(next) => { setFilters(next); setOffset(0); setFilterFormVersion((v) => v + 1); }} />
          <form
            key={filterFormVersion}
            className="operation-filters"
            onSubmit={(e) => {
              e.preventDefault();
              setFilters(
                Object.fromEntries(new FormData(e.currentTarget)) as Record<
                  string,
                  string
                >,
              );
              setOffset(0);
            }}
          >
            <input
              name="q"
              defaultValue={filters.q || ""}
              placeholder="搜索会话标题"
              aria-label="搜索标题"
              maxLength={100}
            />
            <select name="queue" aria-label="会话队列" defaultValue={filters.queue || "all"}>
              {[
                "all",
                "pending",
                "unassigned",
                "mine",
                "human",
                "ai",
                "resolved",
              ].map((q, i) => (
                <option key={q} value={q}>
                  {
                    [
                      "全部",
                      "待处理",
                      "未分配",
                      "我的",
                      "人工",
                      "AI",
                      "已解决",
                    ][i]
                  }
                </option>
              ))}
            </select>
            <select name="assignee_id" aria-label="负责人" defaultValue={filters.assignee_id || ""}>
              <option value="">全部负责人</option>
              {filters.assignee_id && !operators?.some((o) => o.id === filters.assignee_id) && <option value={filters.assignee_id}>已保存的负责人（当前不可用）</option>}
              {operators?.map((o) => (
                <option key={o.id} value={o.id}>
                  {o.display_name}
                </option>
              ))}
            </select>
            <select name="priority" aria-label="优先级" defaultValue={filters.priority || ""}>
              <option value="">全部优先级</option>
              {["low", "normal", "high", "urgent"].map((p, i) => (
                <option key={p} value={p}>
                  {["低", "普通", "高", "紧急"][i]}
                </option>
              ))}
            </select>
            <input name="tag" aria-label="会话标签" placeholder="按完整标签筛选" maxLength={40} defaultValue={filters.tag || ""} />
            <select name="sort" aria-label="排序" defaultValue={filters.sort || "activity"}>
              <option value="activity">最近活动</option>
              <option value="customer_activity">最近客户发言</option>
              <option value="priority">优先级</option>
              <option value="sla">SLA</option>
              <option value="newest">最新创建</option>
              <option value="oldest">最早优先</option>
            </select>
            <Button variant="secondary" type="submit">
              筛选
            </Button>
          </form>
          {operatorsError && (
            <p className="error">
              负责人加载失败：{operatorsError}
              <Button variant="secondary" onPress={loadOperators}>
                重试
              </Button>
            </p>
          )}
          <div className="conversation-list">
            {loading ? (
              <p>正在加载会话…</p>
            ) : !rows.length ? (
              <p className="empty-state">还没有匹配的会话。</p>
            ) : (
              rows.map((r) => (
                <Button
                  variant="secondary"
                  key={r.id}
                  isDisabled={busy || opening}
                  className={`conversation-item ${selected?.id === r.id ? "selected" : ""}`}
                  onPress={() => open(r.id)}
                >
                  <strong>{r.subject}</strong>
                  <span className="badge">{r.support_state}{r.unread_count > 0 ? ` · 未读 ${r.unread_count}` : ""}</span>
                  <small>
                    {date(r.last_activity_at || r.updated_at)} · {r.priority || "normal"} · SLA{" "}
                    {r.sla?.state || "未知"}
                  </small>
                </Button>
              ))
            )}
          </div>
          <Pager
            offset={offset}
            count={rows.length}
            size={20}
            onChange={setOffset}
          />
        </aside>
        {selected ? (
          <Conversation
            key={selected.id}
            suspended={opening}
            initial={selected}
            sourceMessageId={source?.conversationId === selected.id ? source.messageId : undefined}
            operators={operators}
            onBusy={setBusy}
            refresh={() => open(selected.id, true)}
            changed={() => setReload((v) => v + 1)}
          />
        ) : (
          <section className="chat-main panel empty-state">
            {opening ? "正在打开会话…" : "选择一个会话，或新建会话开始咨询。"}
          </section>
        )}
      </div>
    </>
  );
}
function Conversation({
  initial,
  suspended,
  sourceMessageId,
  operators,
  onBusy,
  refresh,
  changed,
}: {
  initial: ConversationRecord;
  suspended: boolean;
  sourceMessageId?: string;
  operators: Row[] | null;
  onBusy: (v: boolean) => void;
  refresh: () => Promise<void>;
  changed: () => void;
}) {
  const { api, tenant, role, user } = useApp();
  const [c, setC] = useState(initial),
    [messages, setMessages] = useState<Row[]>([]),
    [historyOffset, setHistoryOffset] = useState(0),
    [historyLoading, setHistoryLoading] = useState(true),
    [historyError, setHistoryError] = useState(""),
    [historyChecking, setHistoryChecking] = useState(false),
    [historyCheckError, setHistoryCheckError] = useState(""),
    [readError, setReadError] = useState(""),
    [newMessages, setNewMessages] = useState(false),
    [sourceFocus, setSourceFocus] = useState<Row | null>(null),
    [sourceError, setSourceError] = useState(""),
    [agents, setAgents] = useState<Agent[]>([]),
    [agent, setAgent] = useState(""),
    [agentQuery, setAgentQuery] = useState(""),
    [agentOffset, setAgentOffset] = useState(0),
    [agentCount, setAgentCount] = useState(0),
    [agentLoading, setAgentLoading] = useState(true),
    [agentError, setAgentError] = useState(""),
    [agentReload, setAgentReload] = useState(0),
    [content, setContent] = useState(() => sessionState.get(`support.draft.${tenant}.${user.id}.${initial.id}`) || ""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [preview, setPreview] = useState(""),
    [runState, setRunState] = useState("尚未发送"),
    [runs, setRuns] = useState<Row[]>([]),
    [runsError, setRunsError] = useState(""),
    [result, setResult] = useState<any>(null),
    [accessDenied, setAccessDenied] = useState(false),
    [stale, setStale] = useState(false),
    [historyReload, setHistoryReload] = useState(0);
  const controller = useRef(new AbortController()),
    sendController = useRef<AbortController | null>(null),
    wakeHistory = useRef(() => {}),
    state = useRef({ c, historyOffset, busy }),
    latest = useRef<string | null>(null),
    readPosition = useRef<string | null>(null),
    reading = useRef(false),
    committedRead = useRef<string | null>(null),
    historyEpoch = useRef(0),
    historyInFlight = useRef(false),
    historyNeedsCheck = useRef(false),
    runsEpoch = useRef(0),
    runningCall = useRef(false),
    sourceEpoch = useRef(0),
    messagesRef = useRef(messages),
    agentRef = useRef(agent);
  const scroll = useThreadScroll(messages, historyOffset, historyLoading);
  agentRef.current = agent;
  function showMessages(rows: Row[]) {
    messagesRef.current = rows;
    setMessages(rows);
  }
  function requireHistoryCheck() {
    if (api.mode === "demo" || historyNeedsCheck.current) return;
    historyNeedsCheck.current = true;
    committedRead.current = null;
    sourceEpoch.current++;
    setHistoryChecking(true);
    setHistoryCheckError("");
    setSourceFocus(null);
    setSourceError("");
    setPreview("");
    setResult(null);
  }
  state.current = { c, historyOffset, busy };
  const key = `support.pending.${tenant}.${user.id}.${c.id}`;
  const draftKey = `support.draft.${tenant}.${user.id}.${c.id}`;
  async function markVisibleRead(messageId: string, signal: AbortSignal) {
    if (reading.current || signal.aborted || document.hidden || !scroll.nearBottom.current || state.current.historyOffset !== 0 || readPosition.current === messageId) return;
    reading.current = true;
    let confirmed = false;
    try {
      await api.request(`/conversations/${c.id}/read`, { method: "POST", body: { message_id: messageId }, signal });
      if (!signal.aborted) { confirmed = true; readPosition.current = messageId; setReadError(""); if (committedRead.current === messageId) setNewMessages(false); changed(); }
    } catch (e) {
      if (!signal.aborted) setReadError("已读状态更新失败：" + errorText(e));
    } finally {
      reading.current = false;
      if (confirmed && committedRead.current && committedRead.current !== messageId) void markVisibleRead(committedRead.current, signal);
    }
  }
  useEffect(() => { if (content) sessionState.set(draftKey, content); else sessionState.remove(draftKey); }, [content, draftKey]);
  useEffect(() => {
    controller.current = new AbortController();
    return () => {
      controller.current.abort();
      sendController.current?.abort();
      onBusy(false);
    };
  }, [key]);
  useEffect(() => {
    // Effects run after the transcript has committed. Never acknowledge a page
    // that was merely fetched, or messages outside the visible latest transcript.
    committedRead.current = !historyLoading && !historyChecking && !historyError && historyOffset === 0 ? messages.at(-1)?.id || null : null;
    if (committedRead.current) void markVisibleRead(committedRead.current, controller.current.signal);
  }, [messages, historyLoading, historyChecking, historyError, historyOffset]);
  async function readRuns() {
    const ticket = ++runsEpoch.current;
    const signal = controller.current.signal;
    try {
      const r = await api.request<Row[]>(
        `/conversations/${c.id}/calls?limit=5`,
        { signal },
      );
      if (signal.aborted || ticket !== runsEpoch.current) return;
      runningCall.current = r[0]?.status === "running";
      setRuns(r);
      setRunsError("");
    } catch (e: any) {
      if (!signal.aborted && ticket === runsEpoch.current) {
        if ([401, 403, 404, 410].includes(e.status)) clearDelivery();
        setRunsError(errorText(e));
      }
    }
  }
  useEffect(() => {
    readRuns();
  }, [api, c.id, initial.version]);
  useEffect(() => {
    if (initial.version < state.current.c.version) return;
    state.current.c = initial;
    setC(initial);
    setStale(false);
    wakeHistory.current();
  }, [initial]);
  useEffect(() => {
    setSourceFocus(null);
    setSourceError("");
    if (!sourceMessageId) return;
    const ctrl = new AbortController();
    const ticket = ++sourceEpoch.current;
    api.request<Row>(`/conversations/${c.id}/messages/${encodeURIComponent(sourceMessageId)}`, { signal: ctrl.signal })
      .then((message) => { if (!ctrl.signal.aborted && ticket === sourceEpoch.current) setSourceFocus(message); })
      .catch((e) => { if (!ctrl.signal.aborted && ticket === sourceEpoch.current) setSourceError(errorText(e)); });
    return () => ctrl.abort();
  }, [api, c.id, sourceMessageId]);
  useEffect(() => {
    const ctrl = new AbortController();
    const ticket = ++historyEpoch.current;
    historyInFlight.current = true;
    setHistoryLoading(true);
    setHistoryError("");
    api
      .request<Row[]>(
        `/conversations/${c.id}/messages?newest=true&limit=50&offset=${historyOffset}`,
        { signal: ctrl.signal },
      )
      .then((r) => {
        if (ctrl.signal.aborted || ticket !== historyEpoch.current || historyOffset !== state.current.historyOffset) return;
        showMessages(r);
        if (!historyOffset) {
          latest.current = r.at(-1)?.id || null;
          setNewMessages(!scroll.nearBottom.current);
        }
      })
      .catch((e) => {
        if (!ctrl.signal.aborted && ticket === historyEpoch.current && historyOffset === state.current.historyOffset) {
          if ([401, 403, 404, 410].includes(e.status)) clearDelivery();
          setHistoryError(errorText(e));
        }
      })
      .finally(() => {
        if (!ctrl.signal.aborted && ticket === historyEpoch.current) {
          historyInFlight.current = false;
          setHistoryLoading(false);
          if (historyNeedsCheck.current) wakeHistory.current();
        }
      });
    return () => { ctrl.abort(); historyInFlight.current = false; };
  }, [api, c.id, historyOffset, historyReload]);
  useEffect(() => {
    const ctrl = new AbortController();
    setAgentLoading(true);
    setAgentError("");
    const timer = setTimeout(() => {
      api
        .request<Agent[]>(
          `/agent-configs?${new URLSearchParams({ q: agentQuery.trim(), limit: "50", offset: String(agentOffset) })}`,
          { signal: ctrl.signal },
        )
        .then((r) => {
          if (ctrl.signal.aborted) return;
          setAgentCount(r.length);
          setAgents((old) => {
            const current = old.find((a) => a.id === agentRef.current);
            return current && !r.some((a) => a.id === current.id)
              ? [current, ...r]
              : r;
          });
          setAgent((current) => current || r.find((a) => a.enabled)?.id || "");
        })
        .catch((e) => {
          if (!ctrl.signal.aborted) setAgentError(errorText(e));
        })
        .finally(() => {
          if (!ctrl.signal.aborted) setAgentLoading(false);
        });
    }, 300);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [api, c.id, agentQuery, agentOffset, agentReload]);
  function update(next: ConversationRecord) {
    if (next.version < state.current.c.version) return false;
    if (next.version !== state.current.c.version) setStale(true);
    state.current.c = next;
    setC(next);
    return true;
  }
  useEffect(() => {
    if (suspended || accessDenied) return;
    let stopped = false,
      paused = false,
      timer: ReturnType<typeof setTimeout>,
      pollController: AbortController | undefined,
      failures = 0,
      inFlight = false,
      wakeRequested = false;
    const active = () =>
      !stopped &&
      !paused &&
      !document.hidden;
    const schedule = (delay = 5000) => {
      clearTimeout(timer);
      if (active()) timer = setTimeout(poll, delay);
    };
    async function poll() {
      if (!active() || inFlight) return;
      inFlight = true;
      wakeRequested = false;
      let more = false;
      const request = new AbortController();
      pollController = request;
      const pollEpoch = historyEpoch.current;
      const pollOffset = state.current.historyOffset;
      const currentPage = () => active() && !request.signal.aborted &&
        pollEpoch === historyEpoch.current && pollOffset === state.current.historyOffset;
      try {
        const next = await api.request<ConversationRecord>(
          `/conversations/${initial.id}`,
          {
            signal: request.signal,
          },
        );
        if (!currentPage()) return;
        if (!update(next)) return;
        if (historyNeedsCheck.current) {
          if (historyInFlight.current) return;
          const displayed = messagesRef.current;
          const ids = displayed.map((row) => row.id);
          const anchor = latest.current;
          if (anchor) ids.push(anchor);
          if (sourceMessageId) ids.push(sourceMessageId);
          const sourceTicket = ++sourceEpoch.current;
          const checked = await readHistoryByIds(ids, (query) =>
            api.request<Row[]>(`/conversations/${initial.id}/messages?${query}`, { signal: request.signal }), currentPage);
          if (!checked || !currentPage()) return;
          const rows = displayed.flatMap((row) => checked.get(row.id) || []);
          showMessages(rows);
          if (anchor && !checked.has(anchor)) latest.current = rows.at(-1)?.id || null;
          if (sourceMessageId && sourceTicket === sourceEpoch.current) {
            const focused = checked.get(sourceMessageId);
            setSourceFocus(focused || null);
            setSourceError(focused ? "" : "消息不再可用。");
          }
          historyNeedsCheck.current = false;
          setHistoryCheckError("");
          setHistoryChecking(false);
        }
        if (api.mode === "demo" && !state.current.busy && !historyInFlight.current) {
          const epoch = historyEpoch.current, offset = state.current.historyOffset;
          const capturedIds = messagesRef.current.slice(-100).map((message) => message.id);
          const runsTicket = ++runsEpoch.current, sourceTicket = ++sourceEpoch.current;
          const [checked, calls, focused] = await Promise.all([
            api.request<Row[]>(`/conversations/${initial.id}/messages?${historyIdsQuery(capturedIds, true)}`, { signal: request.signal }),
            api.request<Row[]>(`/conversations/${initial.id}/calls?limit=5`, { signal: request.signal }),
            sourceMessageId ? api.request<Row>(`/conversations/${initial.id}/messages/${encodeURIComponent(sourceMessageId)}`, { signal: request.signal }).then((value) => ({ value, error: "" }), (error) => ({ value: null, error: errorText(error) })) : Promise.resolve(null),
          ]);
          if (!active() || request.signal.aborted || state.current.busy || epoch !== historyEpoch.current || offset !== state.current.historyOffset) return;
          showMessages(reconcileDemoHistory(messagesRef.current, checked, capturedIds));
          if (runsTicket === runsEpoch.current) {
            setRuns(calls);
            setRunsError("");
            setResult((old: any) => old ? calls.find((call) => call.id === (old.call_id || old.id)) || null : old);
          }
          if (sourceMessageId && sourceTicket === sourceEpoch.current && focused) {
            setSourceFocus(focused.value);
            setSourceError(focused.error);
          }
        }
        if (!state.current.busy && !historyInFlight.current) {
          const epoch = historyEpoch.current;
          const offset = state.current.historyOffset;
          const anchor = latest.current;
          const r = await api.request<Row[]>(
            `/conversations/${initial.id}/messages?${anchor ? "limit=100&after=" + encodeURIComponent(anchor) : "newest=true&limit=50&offset=0"}`,
            { signal: request.signal },
          );
          if (
            !active() ||
            request.signal.aborted ||
            state.current.busy ||
            offset !== state.current.historyOffset ||
            epoch !== historyEpoch.current
          )
            return;
          if (r.length) {
            latest.current = r.at(-1)!.id;
            more = Boolean(anchor) && r.length === 100;
            if (state.current.historyOffset === 0)
              showMessages(anchor ? appendHistory(messagesRef.current, r) : r);
            setNewMessages(state.current.historyOffset !== 0 || !scroll.nearBottom.current);
          }
          // Retry only already rendered positions. Newly fetched rows are
          // acknowledged by the post-commit effect, not from this network task.
          if (!r.length && committedRead.current) await markVisibleRead(committedRead.current, request.signal);
          if (api.mode !== "demo" && !more && (runningCall.current || r.some((m) => m.model_call_id))) void readRuns();
        }
        failures = 0;
      } catch (e: any) {
        if (currentPage()) {
          if (e.code === "history_cursor_unavailable") {
            if (api.mode === "demo") latest.current = null;
            else requireHistoryCheck();
            wakeRequested = true;
          } else if ([401, 403, 404, 410].includes(e.status)) {
            stopped = true;
            clearDelivery();
            setError(errorText(e));
          } else {
            if (!e.status || e.status >= 500 || e.code === "user_memory_changed") requireHistoryCheck();
            if (historyNeedsCheck.current) setHistoryCheckError(errorText(e));
            failures = Math.min(4, failures + 1);
          }
        }
      } finally {
        inFlight = false;
        schedule(wakeRequested ? 0 : more ? 100 : Math.min(60000, (state.current.c.status === "closed" ? 30000 : 5000) * 2 ** failures));
      }
    }
    const hide = () => {
      clearTimeout(timer);
      pollController?.abort();
    };
    const wake = () => {
      if (!active()) return;
      wakeRequested = true;
      if (!inFlight) schedule(0);
    };
    wakeHistory.current = wake;
    const reconnect = () => {
      if (!active()) return;
      if (api.mode !== "demo") {
        pollController?.abort();
        requireHistoryCheck();
      }
      if (!state.current.busy) {
        setPreview("");
        setResult(null);
        void readRuns();
      }
      wake();
    };
    const visibility = () => (document.hidden ? hide() : reconnect());
    const pagehide = () => {
      paused = true;
      hide();
    };
    const pageshow = () => {
      paused = false;
      reconnect();
    };
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("pagehide", pagehide);
    window.addEventListener("pageshow", pageshow);
    window.addEventListener("online", reconnect);
    schedule();
    return () => {
      stopped = true;
      wakeHistory.current = () => {};
      hide();
      document.removeEventListener("visibilitychange", visibility);
      window.removeEventListener("pagehide", pagehide);
      window.removeEventListener("pageshow", pageshow);
      window.removeEventListener("online", reconnect);
    };
  }, [api, initial.id, suspended, sourceMessageId, accessDenied]);
  const human = c.support_state === "human",
    canHuman = role === "admin" || c.assignee_id === user.id,
    canSend =
      !suspended && !accessDenied &&
      c.status === "open" &&
      (human
        ? canHuman
        : c.support_state === "ai" &&
          c.channel !== "public" &&
          agents.some((a) => a.id === agent && a.enabled));
  function clearDelivery() {
    sendController.current?.abort();
    historyEpoch.current++;
    runsEpoch.current++;
    runningCall.current = false;
    sourceEpoch.current++;
    historyInFlight.current = false;
    historyNeedsCheck.current = false;
    latest.current = null;
    committedRead.current = null;
    setHistoryLoading(false);
    showMessages([]);
    setHistoryChecking(false);
    setNewMessages(false);
    setPreview("");
    setRuns([]);
    setResult(null);
    setSourceFocus(null);
    setAccessDenied(true);
    setStale(true);
  }
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (state.current.busy || !canSend || !content.trim()) return;
    const send = new AbortController();
    sendController.current = send;
    state.current.busy = true;
    setBusy(true);
    onBusy(true);
    setError("");
    setPreview("");
    setResult(null);
    const submitted = content;
    let manual = human;
    let persisted = true;
    const message = { role: "assistant", content: submitted };
    try {
      const pending = await staffSendIdentity(key, submitted, human, agent);
      if (send.signal.aborted) return;
      manual = pending.send.mode === "human";
      persisted = sessionState.set(pending.storageKey, JSON.stringify(pending.send));
      let outcome: TurnOutcome | undefined;
      if (manual) {
        const receipt = await api.request<Row>(`/conversations/${c.id}/messages`, {
          method: "POST",
          body: { ...message, idempotency_key: pending.send.key },
          signal: send.signal,
        });
        if (!receipt?.id || receipt.conversation_id !== c.id || receipt.tenant_id !== tenant || receipt.created_by !== user.id || receipt.role !== "assistant" || receipt.source !== "manual")
          throw new Error("人工回复回执缺失或归属不符，已保留原请求标识。");
      } else {
        outcome = await api.request<TurnOutcome>(
          `/conversations/${c.id}/agent-turns/stream`,
          {
            method: "POST",
            body: { agent_config_id: pending.send.agent, content: submitted, idempotency_key: pending.send.key },
            signal: send.signal,
            onEvent: (event, v) => {
              if (send.signal.aborted) return;
              if (event === "stage") setRunState(phases[v.phase] || v.phase);
              if (event === "delta") setPreview((old) => old + v.text);
              if (event === "discard") setPreview("");
            },
          },
        );
        if (send.signal.aborted) return;
        setResult(outcome);
        if (outcome.status === "running") {
          setError("原请求仍在执行，请稍后使用相同内容重试。");
        }
      }
      if (send.signal.aborted) return;
      if (outcome?.status !== "running") {
        sessionState.remove(pending.storageKey);
        if (pending.retireLegacy) sessionState.remove(key);
        setPreview("");
      }
      if (outcome?.status !== "failed" && outcome?.status !== "running")
        setContent((old) => (old === submitted ? "" : old));
      changed();
      await readRuns();
    } catch (e: any) {
      if (!send.signal.aborted) {
        if ([401, 403, 404, 410].includes(e.status)) clearDelivery();
        else {
          if (!e.status || e.status >= 500 || ["delivery_changed", "evidence_changed", "user_memory_changed"].includes(e.code)) requireHistoryCheck();
          void readRuns();
        }
        setError(
          errorText(e) +
            (manual
              ? " 人工回复结果可能未知；可保留相同内容和原请求标识重试。"
              : " 可保留相同内容重试，继续使用原请求标识。") +
            (persisted ? "" : " 浏览器未能持久保存请求标识，刷新前请先核对历史。"),
        );
      }
    } finally {
      if (sendController.current === send) sendController.current = null;
      if (!controller.current.signal.aborted) {
        state.current.busy = false;
        setBusy(false);
        onBusy(false);
        if (!send.signal.aborted) wakeHistory.current();
      }
    }
  }
  async function handling(value: string) {
    if (busy) return;
    setBusy(true);
    onBusy(true);
    setError("");
    try {
      await api.request(`/conversations/${c.id}/handling`, {
        method: "POST",
        body: { state: value, expected_version: c.version },
        signal: controller.current.signal,
      });
      changed();
      onBusy(false);
      setBusy(false);
      await refresh();
    } catch (e) {
      if (!controller.current.signal.aborted) setError(errorText(e));
    } finally {
      if (!controller.current.signal.aborted) {
        setBusy(false);
        onBusy(false);
      }
    }
  }
  return (
    <>
      <section className="chat-main">
        <header className="chat-controls">
          <h2>{c.subject}</h2>
          <span className="badge">
            {c.support_state} · {c.status}
          </span>
          <div className="actions">
            {c.status === "open" && (
              <>
                {(!human || canHuman) && (
                  <Button
                    variant="secondary"
                    isDisabled={busy}
                    onPress={() => handling("waiting")}
                  >
                    标记待人工
                  </Button>
                )}
                {(role === "admin"
                  ? !human
                  : c.support_state === "waiting" &&
                    (!c.assignee_id || c.assignee_id === user.id)) && (
                  <Button
                    variant="secondary"
                    isDisabled={busy}
                    onPress={() => handling("human")}
                  >
                    人工接管
                  </Button>
                )}
                {((role === "admin" && c.support_state !== "ai") ||
                  (human && canHuman)) && (
                  <Button
                    variant="secondary"
                    isDisabled={busy}
                    onPress={() => handling("ai")}
                  >
                    恢复 AI
                  </Button>
                )}
                {(role === "admin" || (human && canHuman)) && (
                  <Button
                    variant="secondary"
                    isDisabled={busy}
                    onPress={() => handling("resolved")}
                  >
                    标记已解决
                  </Button>
                )}
              </>
            )}
            {role === "admin" && c.status === "closed" && (
              <Button
                variant="secondary"
                isDisabled={busy}
                onPress={async () => {
                  try {
                    await api.request(`/conversations/${c.id}`, {
                      method: "PATCH",
                      body: { status: "open" },
                    });
                    await refresh();
                    changed();
                  } catch (e) {
                    setError(errorText(e));
                  }
                }}
              >
                重新打开会话
              </Button>
            )}
            <Button variant="secondary" isDisabled={busy} onPress={refresh}>
              重新打开 / 刷新状态
            </Button>
          </div>
          <label>
            搜索 Agent
            <input
              value={agentQuery}
              onChange={(e) => {
                setAgentQuery(e.target.value);
                setAgentOffset(0);
              }}
              maxLength={120}
            />
          </label>
          <label>
            当前 Agent
            <select
              value={agent}
              onChange={(e) => setAgent(e.target.value)}
              disabled={busy || (c.channel === "public" && !human)}
            >
              <option value="">选择 Agent</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id} disabled={!a.enabled}>
                  {a.name} ·{" "}
                  {a.provider === "demo" ? "离线演示" : "真实模型配置"}
                  {!a.enabled ? "（停用）" : ""}
                </option>
              ))}
            </select>
          </label>
          {agentLoading ? (
            <p>正在加载 Agent…</p>
          ) : agentError ? (
            <p className="error">
              {agentError}
              <Button
                variant="secondary"
                onPress={() => setAgentReload((v) => v + 1)}
              >
                重试
              </Button>
            </p>
          ) : !agents.length ? (
            <p>暂无可用 Agent，请联系管理员。</p>
          ) : null}
          <Pager
            offset={agentOffset}
            count={agentCount}
            size={50}
            onChange={setAgentOffset}
          />
        </header>
        {c.channel === "public" && (
          <p className="note">
            公开会话的 AI
            回复由访客入口发起；管理员或当前负责人可在人工处理时答复。
          </p>
        )}
        {c.support_state === "waiting" && (
          <p className="note">正在等待人工接管，AI 回复已暂停。</p>
        )}
        {!historyChecking && (sourceFocus || sourceError) && <section className="panel" aria-label="记忆来源">
          <h3>记忆来源消息</h3>
          {sourceError ? <p className="error">来源消息不可用：{sourceError}</p> : sourceFocus && <Message message={sourceFocus} highlight />}
          <Button variant="secondary" onPress={() => { setSourceFocus(null); setSourceError(""); scroll.jumpToLatest(); setHistoryOffset(0); setHistoryReload((v) => v + 1); }}>返回最新消息</Button>
        </section>}
        {historyChecking ? (
          <p role="status">{historyCheckError || "正在重新核验历史消息…"} {historyCheckError && <Button variant="secondary" onPress={() => wakeHistory.current()}>重试核验</Button>}</p>
        ) : historyError ? (
          <p role="alert" className="error">
            {historyError}
            <Button
              variant="secondary"
              onPress={() => setHistoryReload((v) => v + 1)}
            >
              重试消息
            </Button>
          </p>
        ) : historyLoading ? (
          <p>正在加载消息…</p>
        ) : (
          <div className="thread" ref={scroll.thread} onScroll={() => {
            scroll.onScroll();
            const last = messages.at(-1);
            if (last) void markVisibleRead(last.id, controller.current.signal);
          }} role="log" aria-label="对话历史">
            {messages.length ? (
              messages.map((m) => (
                <div key={m.id}>
                <Message
                  message={m}
                  showSourceId={
                    c.channel !== "public" &&
                    m.role === "user" &&
                    m.created_by === user.id &&
                    ["rag", "agent"].includes(m.source)
                  }
                />
                {m.role === "assistant" && m.model_call_id && !m.metadata?.redacted && c.channel !== "public" && <MemoryUsage callId={m.model_call_id} />}
                </div>
              ))
            ) : (
              <p className="empty-state">
                输入问题，开始会话。答案、来源和工具结果将保存在这里。
              </p>
            )}
          </div>
        )}
        <Pager
          offset={historyOffset}
          count={messages.length}
          size={50}
          onChange={setHistoryOffset}
        />
        {newMessages && (
          <Button
            variant="secondary"
            onPress={() => {
              scroll.jumpToLatest();
              setHistoryOffset(0);
              setNewMessages(false);
              setHistoryReload((v) => v + 1);
            }}
          >
            有新消息，查看最新
          </Button>
        )}
        {readError && <p className="warning" role="status">{readError}</p>}
        <PersonalReplies key={`${api.mode}.${tenant}.${user.id}`} subject={c.subject} operator={user.display_name || ""} onInsert={(value) => {
          const next = content ? `${content}\n${value}` : value;
          if (next.length > 4000) setError("插入后消息超过 4000 字，请先缩短内容。");
          else { setContent(next); setError(""); }
        }} />
        {human && canHuman && !suspended && c.status === "open" && <ReplySuggestions key={`${api.mode}.${tenant}.${user.id}.${c.id}`} conversationId={c.id} agentId={agent} sent={() => { setHistoryOffset(0); setHistoryReload(v => v+1); void refresh(); changed(); void readRuns(); }} />}
        <form className="composer" onSubmit={submit}>
          <textarea
            aria-label="消息内容"
            required
            maxLength={4000}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder={
              human ? "输入人工答复…" : "咨询企业知识或使用已授权的只读工具…"
            }
          />
          <div className="composer-footer">
            <span className="run-state" aria-live="polite">
              {runState}
            </span>
            <Button
              variant="primary"
              className="primary"
              type="submit"
              isDisabled={busy || !canSend}
            >
              {busy ? "正在发送…" : human ? "发送人工答复" : "发送消息"}
            </Button>
          </div>
        </form>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {!historyChecking && preview && (
          <article className="message assistant" aria-live="polite">
            {preview}
          </article>
        )}
        {result?.error_category && (
          <p className="warning">{explain(result.error_category)}</p>
        )}
        {!historyChecking && !!result?.executions?.length && (
          <details open>
            <summary>工具执行结果</summary>
            {result.executions.map((r: any, i: number) => (
              <div key={i}>
                <p>
                  {r.tool_name} · {r.status}
                </p>
                <pre>
                  {r.data
                    ? JSON.stringify(r.data, null, 2)
                    : explain(r.error_category)}
                </pre>
              </div>
            ))}
          </details>
        )}
        {!historyChecking && <section className="panel">
          <h3>最近运行</h3>
          {runsError ? (
            <p className="error">
              {runsError}
              <Button variant="secondary" onPress={readRuns}>
                重试
              </Button>
            </p>
          ) : !runs.length ? (
            <p>暂无运行记录。</p>
          ) : (
            runs.map((r) => (
              <details key={r.id}>
                <summary>
                  {date(r.created_at)} · {r.model} ·{" "}
                  {phases[r.phase] || r.phase}
                </summary>
                <p>
                  输入 Token：{r.input_tokens ?? "未知"} / 输出 Token：
                  {r.output_tokens ?? "未知"}；
                  {r.usage_complete ? "用量完整" : "可能不完整，不代表账单总量"}
                </p>
                {r.error_category && <p>{explain(r.error_category)}</p>}
                <pre>{JSON.stringify(r.steps, null, 2)}</pre>
              <RunInspector conversationId={initial.id} callId={r.id} canReview={role === "admin" || c.assignee_id === user.id} />
              </details>
            ))
          )}
        </section>}
      </section>
      <aside className="conversation-detail">
        <Operations
          key={initial.version}
          conversation={initial}
          operators={operators}
          refresh={refresh}
          stale={stale}
        />
      </aside>
    </>
  );
}

function MemoryUsage({ callId }: { callId: string }) {
  const { api } = useApp();
  const [items, setItems] = useState<Row[]>([]), [error, setError] = useState(false);
  useEffect(() => {
    const ctrl = new AbortController();
    api.request<{ memories: Row[] }>(`/user-memory/usage/${callId}`, { signal: ctrl.signal })
      .then((value) => { if (!ctrl.signal.aborted) { setItems(value.memories); setError(false); } })
      .catch((e) => { if (!ctrl.signal.aborted && ![403, 404].includes(e.status)) setError(true); });
    return () => ctrl.abort();
  }, [api, callId]);
  return error ? <p className="note">个人记忆使用记录暂不可用。</p> : items.length ? <p className="note">本次回答使用的个人记忆：{items.map((item) => item.memory_key).join("、")}</p> : null;
}
