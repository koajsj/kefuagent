import { websiteBootstrap } from "./bootstrap";
import { FileAttachments } from "../../components/FileAttachments";
import { Button } from "@heroui/react";
import { useEffect, useRef, useState } from "react";
import { useThreadScroll } from "../../hooks/useThreadScroll";
import { adapter } from "../../adapters";
import { requestIdentity } from "../../adapters/identity";
import { sessionState } from "../../adapters/storage";
import { explain } from "../../adapters/errors";
import type { RequestOptions, Row } from "../../types";
import { Message, Pager, date, errorText, phases, appendHistory, historyIdsQuery, reconcileDemoHistory, readHistoryByIds } from "../chat/shared";
export function VisitorPage({ publicationId }: { publicationId: string }) {
  return <Visitor key={publicationId} publicationId={publicationId} />;
}
type PendingVisitorSend = { key: string; mode?: "human" | "ai" };

function Visitor({ publicationId: pid }: { publicationId: string }) {
  const key = "support.visitor." + pid + "." + (new URL(location.href).searchParams.get("site") || "demo");
  const stored = useRef<any>(
    (() => {
      try {
        const value = JSON.parse(sessionState.get(key) || "null");
        return value?.session && (value.end_pending === true || new Date(value.session.expires_at) > new Date())
          ? value
          : null;
      } catch {
        return null;
      }
    })(),
  );
  const [info, setInfo] = useState<Row | null>(null),
    [session, setSession] = useState<Row | null>(
      stored.current?.session || null,
    ),
    [messages, setMessages] = useState<Row[]>([]),
    [offset, setOffset] = useState(0),
    [historyReload, setHistoryReload] = useState(0),
    [loading, setLoading] = useState(true),
    [historyError, setHistoryError] = useState(""),
    [historyChecking, setHistoryChecking] = useState(false),
    [historyCheckError, setHistoryCheckError] = useState(""),
    [error, setError] = useState(""),
    [feedback, setFeedback] = useState(""),
    [busy, setBusy] = useState(false),
    [endPending, setEndPending] = useState(stored.current?.end_pending === true),
    [closed, setClosed] = useState(false),
    [content, setContent] = useState(() => sessionState.get(key + ".draft") || ""),
    [preview, setPreview] = useState(""),
    [phase, setPhase] = useState(""),
    [supportState, setSupportState] = useState(""),
    [newMessages, setNewMessages] = useState(false),
    [rating, setRating] = useState<Row | null>(null),
    [ratingValue, setRatingValue] = useState("satisfied"),
    [comment, setComment] = useState(""),
    [ratingError, setRatingError] = useState(""),
    [ratingBusy, setRatingBusy] = useState(false),
    [ratingLoaded, setRatingLoaded] = useState(false),
    [fatal, setFatal] = useState(false);
  const sessionRef = useRef(session),
    endPendingRef = useRef(endPending),
    visitorEpoch = useRef(0),
    pending = useRef<Record<string, PendingVisitorSend>>(
      stored.current?.pending_by_input || (stored.current?.pending?.digest ? { [stored.current.pending.digest]: stored.current.pending } : {}),
    ),
    wakeHistory = useRef(() => {}),
    life = useRef(new AbortController()),
    sendController = useRef<AbortController | null>(null),
    latest = useRef<string | null>(null),
    conversationVersion = useRef(0),
    historyEpoch = useRef(0),
    runtimeEpoch = useRef(0),
    runningCall = useRef(false),
    historyInFlight = useRef(false),
    historyNeedsCheck = useRef(false),
    messagesRef = useRef(messages),
    current = useRef({ offset, busy, closed });
  useEffect(() => {
    const draftKey = key + ".draft";
    if (content) sessionState.set(draftKey, content); else sessionState.remove(draftKey);
  }, [pid, content]);
  const scroll = useThreadScroll(messages, offset, loading);
  sessionRef.current = session;
  function showMessages(rows: Row[]) {
    messagesRef.current = rows;
    setMessages(rows);
  }
  function requireHistoryCheck() {
    if (adapter.mode === "demo" || historyNeedsCheck.current) return;
    historyNeedsCheck.current = true;
    setHistoryChecking(true);
    setHistoryCheckError("");
    setPreview("");
  }
  current.current = { offset, busy, closed };
  function save(next: Row) {
    return sessionState.set(key, JSON.stringify({
      session: next, pending_by_input: pending.current, end_pending: endPendingRef.current,
    }));
  }
  function markEndPending(next: Row, value: boolean) {
    endPendingRef.current = value;
    visitorEpoch.current++;
    setEndPending(value);
    if (value) {
      showMessages([]);
      latest.current = null;
      setPreview("");
      setPhase("");
      setSupportState("");
      setRating(null);
      setRatingLoaded(false);
    }
    return save(next);
  }
  function reset() {
    sendController.current?.abort();
    historyEpoch.current++;
    runtimeEpoch.current++;
    runningCall.current = false;
    if (sessionRef.current && Object.keys(pending.current).length)
      sessionState.set(`${key}.pending.${sessionRef.current.id}`, JSON.stringify(pending.current));
    sessionRef.current = null;
    setSession(null);
    endPendingRef.current = false;
    setEndPending(false);
    pending.current = {};
    sessionState.remove(key);
    latest.current = null;
    conversationVersion.current = 0;
    historyNeedsCheck.current = false;
    setHistoryChecking(false);
    setHistoryCheckError("");
    setHistoryError("");
    showMessages([]);
    setLoading(false);
    setNewMessages(false);
    setClosed(false);
    setRating(null);
    setRatingLoaded(false);
    setPreview("");
    setPhase("");
    setSupportState("");
  }
  function fail(e: any, report = true) {
    if (["AbortError", "StaleResponse"].includes(e.name)) return;
    if (endPendingRef.current) return;
    if (e.resultUnknown && e.status === 404 && sessionRef.current) {
      requireHistoryCheck();
      if (report) setError(errorText(e));
      return;
    }
    if (
      [
        "visitor_authentication_required",
        "visitor_access_revoked",
        "publication_revoked",
      ].includes(e.code) ||
      [401, 403, 404, 410].includes(e.status)
    ) {
      reset();
      if (e.code !== "visitor_authentication_required") setFatal(true);
      setError(errorText(e));
    } else if (report) {
      setError(errorText(e));
    }
  }
  async function api<T = any>(path = "", options: RequestOptions = {}) {
    const requestSession = sessionRef.current;
    const epoch = visitorEpoch.current;
    const isCurrent = () => sessionRef.current === requestSession && visitorEpoch.current === epoch;
    const ensureCurrent = () => {
      if (!isCurrent())
        throw Object.assign(new Error("会话已切换"), { name: "StaleResponse" });
    };
    const request = adapter.request<T>(`/public/${pid}${path}`, {
      ...options,
      signal: options.signal || life.current.signal,
      visitorToken: requestSession?.token,
      onHeaders: (headers) => {
        options.onHeaders?.(headers);
        if (!isCurrent()) return;
        const version = Number(headers.get("X-Conversation-Version")) || 0;
        if (version < conversationVersion.current) return;
        conversationVersion.current = version;
        const support = headers.get("X-Support-State");
        if (support) setSupportState(support);
        const status = headers.get("X-Conversation-Status");
        if (status === "open" || status === "closed") {
          current.current.closed = status === "closed";
          setClosed(status === "closed");
        }
      },
      onEvent: options.onEvent
        ? (event, value) => {
            if (
              isCurrent() &&
              !life.current.signal.aborted
            )
              options.onEvent!(event, value);
          }
        : undefined,
    });
    try {
      return await request;
    } finally {
      ensureCurrent();
    }
  }
  useEffect(() => {
    life.current = new AbortController();
    if (!/^[0-9a-f-]{36}$/i.test(pid)) {
      setError("客服链接无效。");
      setLoading(false);
      setFatal(true);
      return;
    }
    api<Row>()
      .then((value) => {
        if (life.current.signal.aborted) return;
        setInfo(value);
        document.title = value.name + " · 在线客服";
        setLoading(false);
      })
      .catch((e) => {
        if (!life.current.signal.aborted) {
          setLoading(false);
          setFatal(true);
          fail(e);
        }
      });
    return () => { life.current.abort(); sendController.current?.abort(); };
  }, [pid]);
  async function loadRating() {
    const sid = sessionRef.current?.id;
    if (!sid || endPendingRef.current) return;
    setRatingError("");
    setRatingLoaded(false);
    try {
      const r = await api<Row | null>(`/sessions/${sid}/feedback`);
      setRating(r);
      setRatingValue(r?.rating || "satisfied");
      setComment(r?.comment || "");
      setRatingLoaded(true);
    } catch (e) {
      if (!life.current.signal.aborted && !["AbortError", "StaleResponse"].includes((e as Error).name))
        setRatingError(errorText(e));
    }
  }
  async function runtime() {
    const sid = sessionRef.current?.id;
    if (!sid || endPendingRef.current) return;
    const ticket = ++runtimeEpoch.current;
    try {
      const r = await api<Row | null>(`/sessions/${sid}/status`);
      if (ticket !== runtimeEpoch.current) return;
      runningCall.current = r?.status === "running";
      setPhase(
        r
          ? `${phases[r.phase] || r.phase}${r.error_category ? " · " + explain(r.error_category) : ""}`
          : "",
      );
    } catch (e) {
      if (ticket === runtimeEpoch.current) fail(e);
    }
  }
  useEffect(() => {
    if (!session || !info || endPending) return;
    loadRating();
    runtime();
  }, [session?.id, info, endPending]);
  useEffect(() => {
    if (!session || !info || endPending) return;
    const ctrl = new AbortController();
    const ticket = ++historyEpoch.current;
    historyInFlight.current = true;
    setLoading(true);
    setHistoryError("");
    api<Row[]>(`/sessions/${session.id}/messages?limit=50&offset=${offset}`, {
      signal: ctrl.signal,
    })
      .then((rows) => {
        if (ticket !== historyEpoch.current || ctrl.signal.aborted || offset !== current.current.offset) return;
        showMessages(rows);
        if (current.current.closed) setClosed(true);
        if (!offset) {
          latest.current = rows.at(-1)?.id || null;
          setNewMessages(false);
        }
      })
      .catch((e) => {
        if (ctrl.signal.aborted || ticket !== historyEpoch.current || offset !== current.current.offset) return;
        if (["AbortError", "StaleResponse"].includes(e.name)) return;
        setHistoryError(errorText(e));
        fail(e, false);
      })
      .finally(() => {
        if (!ctrl.signal.aborted && ticket === historyEpoch.current) {
          historyInFlight.current = false;
          setLoading(false);
          if (historyNeedsCheck.current) wakeHistory.current();
        }
      });
    return () => { ctrl.abort(); historyInFlight.current = false; };
  }, [session?.id, info, offset, historyReload, endPending]);
  useEffect(() => {
    if (!session || !info || endPending) return;
    const sid = session.id;
    let stopped = false,
      paused = false,
      failures = 0,
      timer: ReturnType<typeof setTimeout>,
      ctrl: AbortController | undefined,
      inFlight = false,
      wakeRequested = false;
    const active = () =>
      !stopped &&
      !paused &&
      !document.hidden &&
      !endPendingRef.current &&
      sessionRef.current?.id === sid;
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
      ctrl = request;
      const ticket = historyEpoch.current, requestOffset = current.current.offset;
      const currentPage = () => active() && !request.signal.aborted &&
        ticket === historyEpoch.current && requestOffset === current.current.offset;
      try {
        if (historyNeedsCheck.current) {
          if (historyInFlight.current) return;
          const displayed = messagesRef.current;
          const ids = displayed.map((row) => row.id);
          const anchor = latest.current;
          if (anchor) ids.push(anchor);
          const checked = await readHistoryByIds(ids, (query) =>
            api<Row[]>(`/sessions/${sid}/messages?${query}`, { signal: request.signal }), currentPage);
          if (!checked || !currentPage()) return;
          const rows = displayed.flatMap((row) => checked.get(row.id) || []);
          showMessages(rows);
          if (anchor && !checked.has(anchor)) latest.current = rows.at(-1)?.id || null;
          historyNeedsCheck.current = false;
          setHistoryCheckError("");
          setHistoryChecking(false);
        }
        if (!current.current.busy && !historyInFlight.current) {
          const anchor = latest.current;
          if (adapter.mode === "demo") {
            const capturedIds = messagesRef.current.slice(-100).map((message) => message.id);
            const checked = await api<Row[]>(`/sessions/${sid}/messages?${historyIdsQuery(capturedIds, true)}`, { signal: request.signal });
            if (!currentPage() || current.current.busy) return;
            showMessages(reconcileDemoHistory(messagesRef.current, checked, capturedIds));
          }
          const rows = await api<Row[]>(
            `/sessions/${sid}/messages?${anchor ? "limit=100&after=" + encodeURIComponent(anchor) : "limit=50&offset=0"}`,
            { signal: request.signal },
          );
          if (!currentPage() || current.current.busy) return;
          if (rows.length) {
            latest.current = rows.at(-1)!.id;
            more = Boolean(anchor) && rows.length === 100;
            if (current.current.offset === 0)
              showMessages(anchor ? appendHistory(messagesRef.current, rows) : rows);
            setNewMessages(current.current.offset !== 0 || !scroll.nearBottom.current);
          }
          if (!more && (runningCall.current || rows.some((row) => row.source === "agent"))) void runtime();
        }
        if (current.current.closed) setClosed(true);
        failures = 0;
      } catch (e: any) {
        if (currentPage()) {
          if (e.code === "history_cursor_unavailable") {
            if (adapter.mode === "demo") latest.current = null;
            else requireHistoryCheck();
            wakeRequested = true;
          } else if (
            [
              "visitor_authentication_required",
              "conversation_closed",
              "publication_revoked",
              "visitor_access_revoked",
            ].includes(e.code) ||
            [401, 403, 404, 410].includes(e.status)
          ) {
            stopped = true;
            fail(e);
          } else {
            if (!e.status || e.status >= 500) requireHistoryCheck();
            if (historyNeedsCheck.current) setHistoryCheckError(errorText(e));
            failures = Math.min(4, failures + 1);
          }
        }
      } finally {
        inFlight = false;
        schedule(wakeRequested ? 0 : more ? 100 : Math.min(60000, (current.current.closed ? 30000 : 5000) * 2 ** failures));
      }
    }
    const hide = () => {
      clearTimeout(timer);
      ctrl?.abort();
    };
    const visible = () => {
      if (document.hidden) hide();
      else reconnect();
    };
    const wake = () => {
      if (!active()) return;
      wakeRequested = true;
      if (!inFlight) schedule(0);
    };
    wakeHistory.current = wake;
    const reconnect = () => {
      if (!active()) return;
      if (adapter.mode !== "demo") {
        ctrl?.abort();
        requireHistoryCheck();
      }
      if (!current.current.busy) {
        setPreview("");
        void runtime();
      }
      wake();
    };
    const pagehide = () => {
      paused = true;
      hide();
      sendController.current?.abort();
      setPreview("");
    };
    const pageshow = () => {
      paused = false;
      reconnect();
    };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("pagehide", pagehide);
    window.addEventListener("pageshow", pageshow);
    window.addEventListener("online", reconnect);
    schedule();
    return () => {
      stopped = true;
      wakeHistory.current = () => {};
      hide();
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("pagehide", pagehide);
      window.removeEventListener("pageshow", pageshow);
      window.removeEventListener("online", reconnect);
    };
  }, [session?.id, info, endPending]);
  async function start() {
    if (busy || fatal) return;
    setBusy(true);
    setError("");
    try {
      const signal = life.current.signal;
      const token = await websiteBootstrap(pid, signal);
      const next = await api<Row>("/sessions", { method: "POST", body: { bootstrap_token: token }, signal });
      if (signal.aborted) return;
      pending.current = {};
      sessionRef.current = next;
      setSession(next);
      setContent("");
      setOffset(0);
      setClosed(false);
      setFeedback("");
      setPreview("");
      save(next);
    } catch (e) {
      fail(e);
    } finally {
      if (!life.current.signal.aborted) setBusy(false);
    }
  }
  async function end(restart = false) {
    const active = sessionRef.current;
    if (!active || current.current.busy || ratingBusy || endPendingRef.current) return;
    current.current.busy = true;
    setBusy(true);
    setError("");
    const persisted = markEndPending(active, true);
    try {
      try {
        const receipt = await api(`/sessions/${active.id}/end`, { method: "POST" });
        if (receipt !== null) throw new Error("结束回执不完整。");
      } catch (e: any) {
        if (life.current.signal.aborted || sessionRef.current !== active) return;
        if (!e.status || e.status >= 500 || e.status === 401) {
          setError("结束结果未知，请先核对会话状态。" + (persisted ? "" : " 浏览器未能保存核对状态，请先留在本页。"));
        } else {
          markEndPending(active, false);
          fail(e);
        }
        return;
      }
      reset();
      setContent("");
      if (restart) {
        const signal = life.current.signal;
        const token = await websiteBootstrap(pid, signal);
        const next = await api<Row>("/sessions", { method: "POST", body: { bootstrap_token: token }, signal });
        if (signal.aborted) return;
        sessionRef.current = next;
        setSession(next);
        setOffset(0);
        save(next);
      }
    } catch (e) {
      fail(e);
    } finally {
      current.current.busy = false;
      if (!life.current.signal.aborted) setBusy(false);
    }
  }
  async function checkEnd() {
    const active = sessionRef.current;
    if (!active || !endPendingRef.current || current.current.busy) return;
    current.current.busy = true;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ status: "active" | "ended" }>(`/sessions/${active.id}/lifecycle`);
      if (result?.status === "ended") {
        reset();
        setContent("");
        setFeedback("已核对，会话已结束。");
      } else if (result?.status === "active") {
        markEndPending(active, false);
        setFeedback("当前会话仍有效，可以继续会话或再次结束。");
      } else {
        setError("会话状态仍无法确认，请重新核对。");
      }
    } catch (e) {
      if (!life.current.signal.aborted && sessionRef.current === active)
        setError("当前无法核对会话状态。 " + errorText(e));
    } finally {
      current.current.busy = false;
      if (!life.current.signal.aborted) setBusy(false);
    }
  }
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (current.current.busy || endPendingRef.current || !session || closed || !supportState || !content.trim()) return;
    const send = new AbortController();
    sendController.current = send;
    runtimeEpoch.current++;
    const submitted = content.trim();
    current.current.busy = true;
    setBusy(true);
    setError("");
    setFeedback("");
    setPreview("");
    let digest: string | undefined;
    let persisted = true;
    try {
      const identity = await requestIdentity({ content: submitted });
      if (send.signal.aborted || sessionRef.current !== session) return;
      digest = identity.digest;
      const previous = pending.current[digest];
      const mode = previous?.mode || (["waiting", "human"].includes(supportState) ? "human" : "ai");
      const manual = mode === "human";
      const requestKey = previous?.key || identity.key;
      pending.current[digest] = { key: requestKey, mode };
      persisted = save(session);
      const result = await api<any>(`/sessions/${session.id}/${manual ? "messages" : "turns/stream"}`, {
        method: "POST",
        body: { content: submitted, idempotency_key: requestKey },
        signal: send.signal,
        onEvent: manual ? undefined : (event, value) => {
          if (send.signal.aborted) return;
          if (event === "stage") setPhase(phases[value.phase] || value.phase);
          if (event === "delta") setPreview((old) => old + value.text);
          if (event === "discard") setPreview("");
        },
      });
      if (send.signal.aborted || sessionRef.current !== session) return;
      if (
        (manual && result?.status !== "received") ||
        !["running", "received", "failed", "answered", "unresolved"].includes(result?.status) ||
        (result.status === "received" && typeof result.message_id !== "string") ||
        (result.status === "failed" && result.result_unknown === true)
      )
        throw new Error("发送回执不完整。已保留原请求标识。");
      if (result.status !== "running") {
        delete pending.current[digest];
        save(session);
        if (result.status !== "failed")
          setContent((old) => (old.trim() === submitted ? "" : old));
        setPreview("");
      }
      setFeedback(
        result.status === "received"
          ? "消息已发送，等待人工客服回复。"
          : result.status === "failed"
            ? "回复失败：" + explain(result.error_category)
            : result.status === "running"
              ? "请求仍在执行。请稍后刷新消息或重试相同问题。"
              : result.status === "unresolved"
                ? "资料不足以确认，请补充问题或联系企业。"
                : "已收到客服回复。",
      );
      if (result.status === "received") setPhase("等待人工客服回复");
      else await runtime();
    } catch (e: any) {
      if (send.signal.aborted || sessionRef.current !== session) return;
      if (e.resultUnknown || !e.status || e.status >= 500 || ["delivery_changed", "evidence_changed"].includes(e.code)) requireHistoryCheck();
      if (digest && e.resultUnknown !== true && ["human_handling_active", "human_handling_required"].includes(e.code)) {
        // The server confirmed the old route did not accept the request.
        pending.current[digest] = { key: pending.current[digest].key };
        save(session);
      }
      fail(e);
      if (sessionRef.current === session) {
        if (!persisted) setError(errorText(e) + " 浏览器未能持久保存请求标识，刷新前请先核对消息。");
        void runtime();
      }
    } finally {
      if (sendController.current === send) sendController.current = null;
      if (!life.current.signal.aborted) {
        current.current.busy = false;
        setBusy(false);
        if (sessionRef.current === session) wakeHistory.current();
      }
    }
  }
  async function rate(e: React.FormEvent) {
    e.preventDefault();
    if (ratingBusy || current.current.busy || endPendingRef.current || !session) return;
    setRatingBusy(true);
    setRatingError("");
    try {
      const saved = await api<Row>(`/sessions/${session.id}/feedback`, {
        method: "POST",
        body: { rating: ratingValue, comment: comment.trim() || null },
      });
      if (!["satisfied", "dissatisfied"].includes(saved?.rating))
        throw new Error("评价回执不完整。");
      setRating(saved);
    } catch (e: any) {
      if (life.current.signal.aborted || sessionRef.current !== session || endPendingRef.current) return;
      setRatingLoaded(false);
      setRatingError(!e.status || e.status >= 500 ? "评价结果可能已保存。请先核对当前评价。" : errorText(e));
    } finally {
      if (!life.current.signal.aborted) setRatingBusy(false);
    }
  }
  return (
    <main
      className={`visitor-shell${window.parent !== window ? " visitor-shell--embedded" : ""}`}
    >
      <header className="visitor-header">
        <div className="brand-mark" aria-hidden="true">
          S
        </div>
        <h1>{info?.name || "在线客服"}</h1>
        <p>
          {info?.mode === "demo" || adapter.mode === "demo"
            ? "离线演示 · 确定性响应，未连接真实模型"
            : "在线客服 · 回答请结合引用来源核实"}
        </p>
      </header>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {!info && !fatal ? (
        <p>正在加载客服入口…</p>
      ) : fatal ? (
        <section className="panel">
          <h2>客服暂不可用</h2>
          <p>入口可能尚未发布、已下线或配置已变更。</p>
        </section>
      ) : !session ? (
        <section className="panel">
          {feedback && <p role="status">{feedback}</p>}
          <p>
            开始后会创建独立访客会话。令牌仅保存在当前浏览器标签页，有效期由企业入口设置。
          </p>
          <Button
            variant="primary"
            className="primary"
            isDisabled={busy}
            onPress={start}
          >
            {busy ? "正在创建…" : "开始会话"}
          </Button>
        </section>
      ) : endPending ? (
        <section className="panel">
          <h2>核对会话是否结束</h2>
          <p>核对需要原访客凭证及当前网站授权。</p>
          <div className="actions">
            <Button variant="primary" isDisabled={busy} onPress={checkEnd}>核对会话状态</Button>
            <Button variant="secondary" isDisabled={busy} onPress={() => {
              reset();
              setContent("");
              setError("");
              setFeedback("已退出本页会话，服务端结束状态未确认。");
            }}>返回入口</Button>
          </div>
        </section>
      ) : (
        <>
          <p className="note">
            本次会话令牌有效至 {date(session.expires_at)}。
          </p>
          <div className="visitor-actions actions">
            <Button
              variant="secondary"
              isDisabled={busy}
              onPress={() => {
                setOffset(0);
                setHistoryReload((v) => v + 1);
              }}
            >
              刷新消息
            </Button>
            <Button
              variant="secondary"
              isDisabled={busy || ratingBusy}
              onPress={() => end(true)}
            >
              重新开始
            </Button>
            <Button variant="secondary" isDisabled={busy || ratingBusy} onPress={() => end()}>
              结束会话
            </Button>
          </div>
          {historyChecking ? (
            <p role="status">{historyCheckError || "正在重新核验历史消息…"} {historyCheckError && <Button variant="secondary" onPress={() => wakeHistory.current()}>重试核验</Button>}</p>
          ) : historyError ? (
            <p role="alert" className="error">{historyError} <Button variant="secondary" onPress={() => setHistoryReload((v) => v + 1)}>重试消息</Button></p>
          ) : loading ? (
            <p>正在加载消息…</p>
          ) : (
            <div className="thread" ref={scroll.thread} onScroll={scroll.onScroll} role="log" aria-label="会话消息">
              {messages.length ? (
                messages.map((m) => <Message key={m.id} message={m} visitor />)
              ) : (
                <p className="empty-state">您好，请描述您需要帮助的问题。</p>
              )}
            </div>
          )}
          <Pager
            offset={offset}
            count={messages.length}
            size={50}
            onChange={setOffset}
          />
          {newMessages && (
            <Button
              variant="secondary"
              onPress={() => {
                scroll.jumpToLatest();
                setOffset(0);
                setNewMessages(false);
                setHistoryReload((v) => v + 1);
              }}
            >
              有新消息，查看最新
            </Button>
          )}
          {closed && <p className="note">会话已结束，可查看历史或重新开始。</p>}
          {session && <FileAttachments key={session.id} api={adapter} prefix={`/public/${pid}/sessions/${session.id}`} visitorToken={session.token} disabled={closed || busy} />}
          <form className="composer" onSubmit={submit}>
            <label>
              您的问题
              <textarea
                required
                maxLength={2000}
                rows={3}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                disabled={closed}
                placeholder="请描述需要帮助的问题"
              />
            </label>
            <div className="composer-footer">
              <span aria-live="polite" className="run-state">
                {phase}
              </span>
              <Button
                variant="primary"
                className="primary"
                type="submit"
                isDisabled={busy || closed || !supportState}
              >
                {busy ? "正在发送…" : "发送"}
              </Button>
            </div>
          </form>
          {!historyChecking && preview && (
            <article className="message assistant" aria-live="polite">
              {preview}
            </article>
          )}
          {feedback && <p role="status">{feedback}</p>}
          <details className="public-rating panel">
            <summary>服务评价</summary>
            {ratingError ? (
              <p className="error">
                {ratingError}
                <Button variant="secondary" onPress={loadRating}>
                  核对当前评价
                </Button>
              </p>
            ) : !ratingLoaded ? (
              <p>正在加载评价…</p>
            ) : (
              <>
                <p className="note">
                  {rating
                    ? "已评价 · " + date(rating.created_at)
                    : "您的反馈会帮助企业改善服务。"}
                </p>
                <form onSubmit={rate}>
                  <label>
                    服务评价
                    <select
                      value={ratingValue}
                      onChange={(e) => setRatingValue(e.target.value)}
                      required
                    >
                      <option value="satisfied">满意</option>
                      <option value="dissatisfied">不满意</option>
                    </select>
                  </label>
                  <label>
                    评价内容（选填）
                    <textarea
                      maxLength={1000}
                      rows={2}
                      value={comment}
                      onChange={(e) => setComment(e.target.value)}
                    />
                  </label>
                  <Button
                    variant="secondary"
                    type="submit"
                    isDisabled={ratingBusy}
                  >
                    {rating ? "更新评价" : "提交评价"}
                  </Button>
                </form>
              </>
            )}
          </details>
        </>
      )}
      <footer>请勿发送密码、API Key 或其他敏感凭证。</footer>
    </main>
  );
}
