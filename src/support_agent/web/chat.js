import { operationFilters, operationsPanel } from "./operations.js";
import { sessionState } from "./storage.js";
import { requestIdentity, staffSendIdentity, explain, readHistoryByIds } from "./api.js";
import {
  el,
  button,
  label,
  input,
  select,
  heading,
  panel,
  form,
  empty,
  actions,
  status,
  date,
  json,
  message,
  pager,
} from "./ui.js";

const PHASES = {
  pending: "等待执行",
  retrieving: "知识检索中",
  model_running: "模型请求中",
  tool_running: "工具执行中",
  completed: "已完成",
  failed: "失败",
};
export async function chatPage(ctx) {
  const root = el("div");
  let selected = null,
    offset = 0,
    historyOffset = 0,
    busy = false,
    creating = false,
    openEpoch = 0;
  let operators = null;
  let stopPolling = () => {};
  let filters = {}, listEpoch = 0;
  ctx.onDispose(() => { ++openEpoch; ++listEpoch; stopPolling(); });
  const list = el("div", { class: "panel flush conversation-list" }),
    main = el("section", { class: "chat-main" });
  const listPager = el("div");
  const filterArea = el("div");
  const operatorsState = el("div", {"aria-live":"polite"});
  const showError = (error) => {
    if (
      ctx.isCurrent() &&
      !["StaleResponse", "AbortError"].includes(error.name)
    )
      ctx.notify(error.code === "version_conflict" ? "会话已被其他人更新，请重新打开会话后再操作。" : error.message);
  };
  function renderFilters() {
    filterArea.replaceChildren(operationFilters(operators || [], values => { filters = values; offset = 0; loadList().catch(showError); }));
  }
  async function loadOperators() {
    operatorsState.replaceChildren(message("正在加载负责人…"));
    try {
      const rows = await ctx.api("/workspace/operators");
      if (!ctx.isCurrent()) return;
      operators = rows;
      renderFilters();
      operatorsState.replaceChildren(...(selected ? [message("负责人已加载，重新打开会话可编辑负责人。")] : []));
    } catch (error) {
      if (ctx.isCurrent()) operatorsState.replaceChildren(message("负责人加载失败：" + error.message, "error"), button("重试", loadOperators));
    }
  }
  async function createConversation() {
    if (creating) return;
    const subject = prompt("会话标题", "新会话");
    if (!subject?.trim()) return;
    creating = true;
    let persisted = true;
    let acknowledged = false;
    try {
      const payload = { subject: subject.trim(), channel: "web" };
      const identity = await requestIdentity(payload);
      if (!ctx.isCurrent()) return;
      const keyName = `support.pending.conversation-create.api.${ctx.tenant}.${ctx.user.id}.${identity.digest}`;
      const requestKey = sessionState.get(keyName) || identity.key;
      persisted = sessionState.set(keyName, requestKey);
      const created = await ctx.api("/conversations", {
        method: "POST",
        body: { ...payload, idempotency_key: requestKey },
      });
      if (!ctx.isCurrent()) return;
      if (
        !created || typeof created.id !== "string" ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(created.id) ||
        created.tenant_id !== ctx.tenant || created.created_by !== ctx.user.id
      )
        throw new Error("会话创建响应不完整或归属不符，结果仍未知。已保留原请求标识，请核对列表或使用相同标题重试。");
      acknowledged = true;
      sessionState.remove(keyName);
      ctx.notify("会话已就绪。后续加载失败时，请从列表重新打开，无需再次创建。");
      offset = 0;
      await loadList().catch(() => {
        if (ctx.isCurrent()) ctx.notify("会话已创建，但列表刷新失败，正在尝试打开会话。无需再次创建。");
      });
      if (!ctx.isCurrent()) return;
      await open(created);
    } catch (error) {
      if (acknowledged) {
        if (ctx.isCurrent() && !["StaleResponse", "AbortError"].includes(error.name)) ctx.notify("会话已创建，后续加载失败。请刷新列表后打开，无需再次创建。 " + error.message);
      } else {
        showError(error);
        if (!persisted && ctx.isCurrent()) ctx.notify("浏览器无法持久保存请求标识；请勿刷新，先核对会话列表。");
      }
    } finally {
      creating = false;
    }
  }
  async function loadList() {
    const ticket = ++listEpoch;
    const params = new URLSearchParams({limit: "20", offset: String(offset), ...Object.fromEntries(Object.entries(filters).filter(([, value]) => value))});
    const rows = await ctx.api(`/conversations?${params}`);
    if (!ctx.isCurrent() || ticket !== listEpoch) return;
    list.replaceChildren(
      ...rows.map((row) =>
        el(
          "div",
          { class: "item" + (selected?.id === row.id ? " selected" : "") },
          el(
            "div",
            {},
            button(row.subject, () => open(row).catch(showError), "link"),
            el("p", {}, status(row.support_state)),
            el("small", {}, date(row.updated_at) + " · " + (row.priority || "normal") + " · " + (row.sla?.state || "未知")),
          ),
        ),
      ),
    );
    if (!rows.length) list.append(empty("还没有会话。新建一条，开始咨询。"));
    listPager.replaceChildren(
      pager(offset, rows.length, 20, (next) => {
        offset = next;
        loadList().catch(showError);
      }),
    );
  }
  async function open(row) {
    if (busy) {
      ctx.notify("当前发送尚未结束，请等待或查看运行状态。");
      return;
    }
    stopPolling();
    const ticket = ++openEpoch;
    const next = await ctx.api("/conversations/" + row.id);
    if (!ctx.isCurrent() || ticket !== openEpoch) return;
    selected = next;
    historyOffset = 0;
    const cid = selected.id;
    const agent = select("agent", []);
    const search = input("agent_search", "", {placeholder:"搜索 Agent", maxLength:120});
    const agentPager = el("div", {"aria-live":"polite"});
    let agentOffset = 0, agentEpoch = 0, agentQuery = "", searchTimer;
    const choices = new Map();
    async function loadAgents() {
      const request = ++agentEpoch;
      agentPager.replaceChildren(message("正在加载 Agent…"));
      let rows;
      try { rows = await ctx.api(`/agent-configs?${new URLSearchParams({q:agentQuery, limit:'50', offset:String(agentOffset)})}`); }
      catch (error) { if (ctx.isCurrent() && ticket === openEpoch && request === agentEpoch) agentPager.replaceChildren(message('Agent 加载失败：' + error.message, 'error'), button('重试', loadAgents)); return; }
      if (!ctx.isCurrent() || ticket !== openEpoch || request !== agentEpoch) return;
      const previous = agent.value;
      for (const a of rows) choices.set(a.id, a);
      const selectedAgent = choices.get(previous);
      const visible = selectedAgent && !rows.some(a => a.id === previous) ? [selectedAgent, ...rows] : rows;
      agent.replaceChildren(...visible.map(a => el('option', {value:a.id, disabled:!a.enabled}, a.name + (a.provider === 'demo' ? ' · 离线演示' : ' · 真实模型配置') + (a.enabled ? '' : '（停用）'))));
      if (selectedAgent) agent.value = previous;
      agentPager.replaceChildren(...(rows.length ? [] : [message(agentQuery ? "没有匹配的 Agent。" : "暂无 Agent，请联系管理员配置。")]), pager(agentOffset, rows.length, 50, next => { agentOffset = next; loadAgents(); }));
      send.disabled = busy || !canSend();
    }
    search.addEventListener('input', () => {
      clearTimeout(searchTimer); ++agentEpoch;
      searchTimer = setTimeout(() => { agentQuery = search.value.trim(); agentOffset = 0; loadAgents().catch(showError); }, 300);
    });
    const runState = el("span", { class: "run-state" }, "尚未发送");
    const thread = el("div", {
      class: "thread",
      role: "log",
      "aria-label": "对话历史",
    });
    const historyPager = el("div");
    const historyCheck = el("p", {role: "status", hidden: true});
    let historyEpoch = 0, latestId = null, historyRequest;
    let historyNeedsCheck = false;
    let sendController;
    const displayedIds = new Set();
    const newMessages = button("有新消息，查看最新", () => readHistory(0).catch(showError));
    newMessages.hidden = true;
    async function readHistory(pageOffset = historyOffset) {
      const historyTicket = ++historyEpoch;
      historyRequest?.abort();
      const controller = new AbortController();
      historyRequest = controller;
      const currentPage = () => ctx.isCurrent() && !controller.signal.aborted && ticket === openEpoch && historyTicket === historyEpoch && selected?.id === cid;
      let rows;
      try { rows = await ctx.api(`/conversations/${cid}/messages?newest=true&limit=50&offset=${pageOffset}`, {signal:controller.signal}); }
      catch (error) {
        if (currentPage()) {
          if ([401, 403, 404, 410].includes(error.status)) { stopPolling(); clearDelivery(); }
          throw error;
        }
        return;
      }
      finally {
        if (historyRequest === controller) historyRequest = null;
        if (currentPage() && historyNeedsCheck) wake();
      }
      if (!currentPage()) return;
      paintHistory(rows, pageOffset);
    }
    function paintHistory(rows, pageOffset) {
      historyOffset = pageOffset;
      if (pageOffset === 0) { latestId = rows.at(-1)?.id || null; newMessages.hidden = true; }
      displayedIds.clear();
      rows.forEach(m => displayedIds.add(m.id));
      if (!historyNeedsCheck) thread.replaceChildren(...rows.map(renderMessage));
      if (!historyNeedsCheck && !rows.length)
        thread.append(
          empty("输入问题后发送。答案、知识来源和工具结果会保存在本会话。"),
        );
      historyPager.replaceChildren(
        pager(pageOffset, rows.length, 50, (next) => readHistory(next).catch(showError)),
      );
      thread.scrollTop = thread.scrollHeight;
    }
    function renderMessage(m) {
          const name =
            m.role === "user"
              ? "用户"
              : m.role === "tool"
                ? "工具"
                : m.source === "manual"
                  ? "人工/录入"
                  : "助手";
          const node = el(
            "article",
            { class: "message " + m.role },
            el(
              "div",
              { class: "message-label" },
              name + " · " + date(m.created_at),
            ),
            el("p", {}, m.content || "工具调用请求"),
          );
          if (m.metadata?.citations?.length)
            node.append(
              el(
                "div",
                { class: "citations" },
                m.metadata.citations.map((c) =>
                  el(
                    "div",
                    {},
                    c.document_name + (c.page ? " · 第 " + c.page + " 页" : ""),
                    el("div", {}, c.quote),
                  ),
                ),
              ),
            );
          if (m.metadata?.tool_calls)
            node.append(
              el(
                "details",
                {},
                el("summary", {}, "调用信息"),
                json(m.metadata.tool_calls),
              ),
            );
          return node;
    }
    let runsEpoch = 0, runningCall = false;
    const runs = el("div", {"aria-live":"polite"}, message("正在加载运行记录…"));
    async function readRuns() {
      const runTicket = ++runsEpoch;
      let calls;
      try { calls = await ctx.api(`/conversations/${cid}/calls?limit=5`); }
      catch (error) {
        if (!ctx.isCurrent() || ticket !== openEpoch || selected?.id !== cid || runTicket !== runsEpoch) return;
        if ([401, 403, 404, 410].includes(error.status)) { stopPolling(); clearDelivery(); }
        throw error;
      }
      if (!ctx.isCurrent() || ticket !== openEpoch || selected?.id !== cid || runTicket !== runsEpoch) return;
      const current = calls[0];
      runningCall = current?.status === "running";
      if (current)
        runState.textContent =
          (PHASES[current.phase] || current.phase) +
          " · " +
          current.model +
          (current.error_category
            ? " · " + explain(current.error_category)
            : "");
      runs.replaceChildren(
        ...(calls.length ? [] : [empty("暂无运行记录。")]),
        ...calls.map((c) =>
          el(
            "details",
            {},
            el(
              "summary",
              {},
              date(c.created_at) +
                " · " +
                c.model +
                " · " +
                (PHASES[c.phase] || c.phase),
            ),
            el(
              "p",
              { class: "note" },
              "输入 Token：" +
                (c.input_tokens ?? "未知") +
                " / 输出 Token：" +
                (c.output_tokens ?? "未知") +
                "；" +
                (c.usage_complete ? "用量完整" : "可能不完整，不代表账单总量"),
            ),
            json(c.steps),
          ),
        ),
      );
    }
    const composer = el("form", { class: "composer" });
    const content = el("textarea", {
      name: "content",
      required: true,
      maxLength: 4000,
      placeholder:
        selected.support_state === "human"
          ? "输入人工答复…"
          : "咨询企业知识，或使用已授权的只读工具…",
      "aria-label": "消息内容",
    });
    let human = selected.support_state === "human";
    const publicView = selected.channel === "public";
    const canSend = () => selected?.id === cid && selected.status === "open" && (human
      ? selected.support_state === "human" && (ctx.role === "admin" || selected.assignee_id === ctx.user.id)
      : selected.support_state === "ai" && !!agent.value && !agent.selectedOptions[0]?.disabled && !publicView);
    agent.disabled = publicView;
    const send = el(
      "button",
      {
        type: "submit",
        class: "primary",
        disabled: !canSend(),
      },
      human ? "发送人工答复" : "发送消息",
    );
    agent.addEventListener("change", () => { send.disabled = busy || !canSend(); });
    composer.append(
      content,
      el("div", { class: "composer-footer" }, runState, send),
    );
    const inline = el("div");
    let toolPanel;
    if (publicView)
      inline.append(
        message(
          "公开会话的 AI 回复由访客入口发起。管理员或当前负责人可在人工处理时答复；不会使用其他 Agent 的私有配置。",
        ),
      );
    composer.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (busy || send.disabled) return;
      const sending = new AbortController();
      sendController = sending;
      busy = true;
      send.disabled = true;
      agent.disabled = true;
      inline.replaceChildren();
      runState.textContent = "正在提交…";
      const submittedContent = content.value;
      const keyName = "support.pending." + ctx.tenant + "." + ctx.user.id + "." + cid;
      let manual = human, outcome;
      let persisted = true;
      try {
        const manualPayload = { role: "assistant", content: submittedContent };
        const pending = await staffSendIdentity(keyName, submittedContent, human, agent.value);
        if (sending.signal.aborted || !ctx.isCurrent() || selected?.id !== cid || ticket !== openEpoch) return;
        manual = pending.send.mode === "human";
        persisted = sessionState.set(pending.storageKey, JSON.stringify(pending.send));
        if (manual) {
          const receipt = await ctx.api(`/conversations/${cid}/messages`, {
            method: "POST",
            signal: sending.signal,
            body: { ...manualPayload, idempotency_key: pending.send.key },
          });
          if (!receipt?.id || receipt.conversation_id !== cid || receipt.tenant_id !== ctx.tenant || receipt.created_by !== ctx.user.id || receipt.role !== "assistant" || receipt.source !== "manual")
            throw new Error("人工回复回执缺失或归属不符，已保留原请求标识。");
        } else {
          const preview = el("p", { class: "message assistant", "aria-live": "polite" });
          inline.append(preview);
          const response = await ctx.api(`/conversations/${cid}/agent-turns/stream`, {
            method: "POST",
            signal: sending.signal,
            body: { agent_config_id: pending.send.agent, content: submittedContent, idempotency_key: pending.send.key },
            onEvent(event, value) {
              if (sending.signal.aborted || !ctx.isCurrent() || selected?.id !== cid || ticket !== openEpoch) return;
              if (event === "stage") runState.textContent = PHASES[value.phase] || value.phase;
              if (event === "delta") preview.textContent += value.text;
              if (event === "discard") preview.textContent = "";
            },
          });
          outcome = response.status;
          if (outcome === "running") {
            inline.append(message("原请求仍在执行，请稍后使用相同内容重试。"));
          }
          preview.remove();
          if (response.error_category)
            inline.append(
              message(
                explain(response.error_category),
                response.status === "failed" ? "error" : "warning",
              ),
            );
          if (response.executions?.length) {
            toolPanel = el(
                "details",
                { open: true },
                el("summary", {}, "工具执行结果"),
                response.executions.map((e) =>
                  el(
                    "div",
                    {},
                    status(e.status),
                    el("span", {}, " " + e.tool_name),
                    e.data
                      ? json(e.data)
                      : message(explain(e.error_category), "warning"),
                  ),
                ),
            );
            inline.append(toolPanel);
          }
        }
        if (sending.signal.aborted || !ctx.isCurrent() || selected?.id !== cid || ticket !== openEpoch) return;
        if (outcome !== "running") {
          sessionState.remove(pending.storageKey);
          if (pending.retireLegacy) sessionState.remove(keyName);
        }
        if (outcome !== "failed" && outcome !== "running" && content.value === submittedContent) content.value = "";
        await loadList();
        await readRuns();
      } catch (error) {
        if (
          ctx.isCurrent() &&
          !["StaleResponse", "AbortError"].includes(error.name)
        ) {
          if ([401, 403, 404, 410].includes(error.status)) {
            clearDelivery();
          } else {
            if (!error.status || error.status >= 500 || ["delivery_changed", "evidence_changed", "user_memory_changed"].includes(error.code)) requireHistoryCheck();
            readRuns().catch(showError);
          }
          inline.append(
            message(
              error.message +
                (manual
                  ? " 人工回复结果可能未知，请刷新历史核实后再决定是否发送。"
                  : " 可保留相同内容重试。") +
                (persisted ? "" : " 浏览器未能持久保存请求标识，刷新前请先核对历史。"),
              "error",
            ),
          );
        }
      } finally {
        if (sendController === sending) sendController = null;
        busy = false;
        if (!sending.signal.aborted) wake();
      }
    });
    async function handling(state) {
      if (busy) return;
      try {
        await ctx.api(`/conversations/${cid}/handling`, {
          method: "POST",
          body: { state, expected_version: selected.version },
        });
        await loadList();
        await open({ id: cid });
      } catch (error) {
        showError(error);
      }
    }
    const controls = actions();
    function updateControls() {
    controls.replaceChildren();
    if (selected.status === "open" && (selected.support_state !== "human" || ctx.role === "admin" || selected.assignee_id === ctx.user.id))
      controls.append(button("标记待人工", () => handling("waiting")));
    if (ctx.role === "admin") {
      if (selected.support_state !== "human" && selected.status === "open")
        controls.append(button("人工接管", () => handling("human")));
      if (selected.support_state !== "ai" && selected.status === "open")
        controls.append(button("恢复 AI", () => handling("ai")));
      if (selected.status === "closed") controls.append(button("重新打开会话", async () => {
        try {
          await ctx.api(`/conversations/${cid}`, {method:"PATCH",body:{status:"open"}});
          await open({id:cid});
        } catch (error) { showError(error); }
      }));
      if (selected.status === "open")
        controls.append(button("标记已解决", () => handling("resolved")));
    } else if (selected.status === "open") {
      if (selected.support_state === "waiting" && (!selected.assignee_id || selected.assignee_id === ctx.user.id))
        controls.append(button("人工接管", () => handling("human")));
      if (selected.support_state === "human" && selected.assignee_id === ctx.user.id) {
        controls.append(button("恢复 AI", () => handling("ai")));
        controls.append(button("标记已解决", () => handling("resolved")));
      }
    }
    }
    updateControls();
    let stateLabel = status(selected.support_state);
    const operations = await operationsPanel(ctx, selected, operators, () => ctx.isCurrent() && selected?.id === cid && ticket === openEpoch, () => open({id:cid}));
    if (!ctx.isCurrent() || selected?.id !== cid || ticket !== openEpoch) return;
    main.replaceChildren(
      el(
        "div",
        { class: "chat-controls" },
        el("h2", {}, selected.subject),
        stateLabel,
        label("搜索 Agent", search),
        label("当前 Agent", agent), agentPager,
        controls,
      ),
      historyCheck, thread,
      historyPager, newMessages,
      composer,
      inline,
      el("div", { class: "chat-controls" }, el("h3", {}, "最近运行"), runs),
      operations,
    );
    if (selected.support_state === "waiting")
      inline.append(
        message(
          "已标记待人工。管理员或符合权限的成员可接管；当前不会自动发送给外部客服。",
        ),
      );
    let operationsStale = false;
    function updateConversation(current) {
      if (current.version < selected.version) return;
      const changed = selected.support_state !== current.support_state || selected.status !== current.status || selected.assignee_id !== current.assignee_id || selected.version !== current.version;
      selected = current;
      human = current.support_state === "human";
      send.disabled = busy || !canSend();
      agent.disabled = busy || publicView || current.status !== "open";
      if (!changed) return;
      const nextLabel = status(current.support_state);
      stateLabel.replaceWith(nextLabel); stateLabel = nextLabel;
      updateControls();
      send.textContent = human ? "发送人工答复" : "发送消息";
      content.placeholder = human ? "输入人工答复…" : "咨询企业知识，或使用已授权的只读工具…";
      if (!operationsStale) {
        operationsStale = true;
        operations.querySelectorAll('form input, form select, form textarea, form button').forEach(control => { control.disabled = true; });
        operations.prepend(message("会话状态或负责人已变化。草稿已保留，重新打开会话后可更新运营信息。", "warning"), button("重新打开会话", () => open({id:cid}).catch(showError)));
      }
    }
    function clearDelivery() {
      sendController?.abort();
      historyRequest?.abort();
      ++historyEpoch;
      ++runsEpoch;
      runningCall = false;
      latestId = null;
      displayedIds.clear();
      historyNeedsCheck = false;
      historyCheck.hidden = true;
      thread.replaceChildren();
      runs.replaceChildren();
      inline.replaceChildren();
      runState.textContent = "";
      send.disabled = true;
    }
    loadAgents();
    async function loadHistoryView() {
      thread.replaceChildren(message("正在加载消息…"));
      try { await readHistory(); }
      catch (error) { if (ctx.isCurrent() && ticket === openEpoch) thread.replaceChildren(message(error.message, "error"), button("重试加载消息", loadHistoryView)); }
    }
    async function loadRunsView() {
      runs.replaceChildren(message("正在加载运行记录…"));
      try { await readRuns(); }
      catch (error) { if (ctx.isCurrent() && ticket === openEpoch) runs.replaceChildren(message(error.message, "error"), button("重试", loadRunsView)); }
    }
    loadHistoryView();
    loadRunsView();
    loadList().catch(showError);
    let timer, stopped = false, pagePaused = false, failures = 0, polling = false, pollController, wakeRequested = false;
    const active = () => !stopped && ctx.isCurrent() && ticket === openEpoch && selected?.id === cid;
    const schedule = delay => { clearTimeout(timer); if (active() && !document.hidden && !pagePaused) timer = setTimeout(poll, delay); };
    async function poll() {
      if (!active() || document.hidden || pagePaused || polling) return;
      polling = true;
      wakeRequested = false;
      let more = false;
      pollController = new AbortController();
      const signal = pollController.signal;
      const pageEpoch = historyEpoch;
      const currentPage = () => active() && !signal.aborted && !pagePaused && !document.hidden && historyEpoch === pageEpoch;
      try {
        const previous = selected;
        const current = await ctx.api(`/conversations/${cid}`, {signal});
        if (!currentPage()) return;
        if (selected !== previous) return;
        updateConversation(current);
        if (historyNeedsCheck) {
          if (historyRequest) return;
          const ids = [...displayedIds];
          const anchor = latestId;
          const checked = await readHistoryByIds(anchor ? [...ids, anchor] : ids,
            query => ctx.api(`/conversations/${cid}/messages?${query}`, {signal}), currentPage);
          if (!checked || !currentPage()) return;
          const rows = ids.flatMap(id => checked.get(id) || []);
          if (anchor && !checked.has(anchor)) latestId = rows.at(-1)?.id || null;
          displayedIds.clear();
          rows.forEach(row => displayedIds.add(row.id));
          thread.replaceChildren(...rows.map(renderMessage));
          historyNeedsCheck = false;
          historyCheck.hidden = true;
        }
        if (historyRequest || busy) { failures = 0; return; }
        const anchor = latestId;
        const query = anchor ? `limit=100&after=${encodeURIComponent(anchor)}` : "newest=true&limit=50&offset=0";
        const rows = await ctx.api(`/conversations/${cid}/messages?${query}`, {signal});
        if (!currentPage() || busy) return;
        if (!anchor && historyOffset === 0) paintHistory(rows, 0);
        else if (rows.length) {
          latestId = rows.at(-1).id;
          more = Boolean(anchor) && rows.length === 100;
          if (historyOffset === 0) {
            if (!displayedIds.size) thread.replaceChildren();
            for (const row of rows) if (!displayedIds.has(row.id)) { displayedIds.add(row.id); thread.append(renderMessage(row)); }
          } else newMessages.hidden = false;
        }
        if (!more && (runningCall || rows.some(row => row.model_call_id))) readRuns().catch(showError);
        failures = 0;
      }
      catch (error) {
        if (!currentPage() || error.name === "AbortError") return;
        if (error.code === "history_cursor_unavailable") { requireHistoryCheck(); wakeRequested = true; return; }
        if ([401, 403, 404, 410].includes(error.status)) { stopPolling(); clearDelivery(); showError(error); return; }
        if (!error.status || error.status >= 500 || error.code === "user_memory_changed") requireHistoryCheck();
        if (historyNeedsCheck) historyCheck.replaceChildren("历史消息暂时无法核验。", button("重试核验", wake));
        failures = Math.min(failures + 1, 4);
      }
      finally { polling = false; pollController = null; schedule(wakeRequested ? 0 : more ? 100 : Math.min(60000, (selected?.status === "closed" ? 30000 : 5000) * 2 ** failures)); }
    }
    const wake = () => {
      if (!active() || pagePaused || document.hidden) return;
      wakeRequested = true;
      if (!polling) schedule(0);
    };
    function requireHistoryCheck() {
      if (historyNeedsCheck) return;
      historyNeedsCheck = true;
      thread.replaceChildren();
      historyCheck.hidden = false;
      historyCheck.textContent = "正在重新核验历史消息…";
      toolPanel?.remove();
      inline.querySelector(".message.assistant")?.remove();
    }
    const reconnect = () => {
      if (!active() || pagePaused || document.hidden) return;
      pollController?.abort();
      requireHistoryCheck();
      if (!busy) readRuns().catch(showError);
      wake();
    };
    const visibility = () => { if (document.hidden) { clearTimeout(timer); pollController?.abort(); } else reconnect(); };
    const pagehide = () => { pagePaused = true; clearTimeout(timer); pollController?.abort(); };
    const pageshow = () => { pagePaused = false; reconnect(); };
    document.addEventListener('visibilitychange', visibility);
    window.addEventListener('pagehide', pagehide);
    window.addEventListener('pageshow', pageshow);
    window.addEventListener('online', reconnect);
    stopPolling = () => {
      stopped = true; clearTimeout(timer); pollController?.abort(); sendController?.abort(); historyRequest?.abort();
      document.removeEventListener('visibilitychange', visibility);
      window.removeEventListener('pagehide', pagehide);
      window.removeEventListener('pageshow', pageshow);
      window.removeEventListener('online', reconnect);
      clearTimeout(searchTimer);
    };
    schedule(5000);
  }
  root.append(
    heading(
      "客服会话",
      "基于企业知识和已授权工具回答，保留每一步处理记录。",
      button("新建会话", createConversation, "primary"),
    ),
    el("div", { class: "chat-layout" }, el("div", {}, filterArea, operatorsState, list, listPager), main),
  );
  main.append(
    empty("选择会话查看历史，或新建会话。企业成员共享当前企业的工作区。"),
  );
  renderFilters();
  loadOperators();
  await loadList();
  return root;
}
