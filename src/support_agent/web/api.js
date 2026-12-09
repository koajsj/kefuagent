import { readEvents } from "./stream.js";
import { sessionState } from "./storage.js";

export async function readHistoryByIds(ids, load, isCurrent) {
  const unique = [...new Set(ids)];
  const checked = new Map();
  for (let start = 0; start < unique.length && isCurrent(); start += 100) {
    const query = new URLSearchParams();
    for (const id of unique.slice(start, start + 100)) query.append("id", id);
    for (const row of await load(query)) checked.set(row.id, row);
  }
  return isCurrent() ? checked : null;
}

const errors = {
  idempotency_conflict: "请求标识已用于其他输入，请先核对原操作，不要盲目更换标识重试。",
  storage_unavailable: "文档存储不可用或内容不匹配，请保留原文件并联系管理员检查。",
  http_limit_exceeded: "请求或连接过于频繁，请稍后重试。",
  ingress_unavailable: "请求准入暂不可用，请稍后重试。",
  public_rate_key_unavailable:
    "部署管理员尚未配置 PUBLIC_RATE_KEY，暂不能创建访客会话。",
  invalid_provider_url:
    "模型地址必须为批准白名单中的 HTTPS 主机，不允许私网、IP、查询参数或用户信息。",
  visitor_authentication_required: "访客会话已过期或无效，请重新开始会话。",
  visitor_limit_exceeded: "访客访问达到限制，请稍后再试。",
  public_tool_denied: "此工具未获公开使用授权。",
  publication_revoked: "入口已撤销，请创建新入口。",
  visitor_access_revoked: "公开访问授权已失效，请联系管理员检查并重新发布。",
  demo_modified: "演示资源已被修改或删除，系统不会覆盖现有数据；请检查现有资源。",
  agent_disabled: "关联 Agent 已停用，请先启用再发布。",
  model_configuration_unavailable: "模型配置不可用：请启用 Agent，并填写兼容服务地址与凭证引用。",
  credential_ref_immutable: "凭证引用不可改名，请创建新的凭证引用。",
  provider_unavailable: "模型服务暂不可用，请检查服务配置并稍后重试。",
  provider_busy: "模型服务繁忙，请稍后重试。",
  provider_dispatch_window_expired: "付费派发窗口已结束，模型请求尚未发送。",
  conversation_closed: "会话已结束，请重新开始。",
  base_url_not_allowed:
    "模型地址未被部署方批准。请检查 HTTPS 地址和主机白名单。",
  authentication_required: "登录已过期，请重新登录。",
  invalid_credentials: "账号或密码错误，或账号暂时被锁定。",
  permission_denied: "当前账号没有此操作权限。",
  origin_denied: "当前浏览器地址与 WEB_ORIGIN 不一致，请按部署配置的地址访问。",
  external_models_disabled:
    "外部模型调用已关闭。可使用离线演示 Agent；真实调用须另行授权。",
  credential_key_unavailable: "服务器未配置有效的凭证主密钥。",
  credential_unavailable: "凭证不可用，请由管理员检查。",
  version_conflict: "配置已被更新，请重新打开后保存。",
  conversation_busy: "该会话仍在执行，请等待后使用原请求重试。",
  source_review_busy: "来源正在更新，请稍后重试。本次复核未完成。",
  database_unavailable: "数据库暂不可用，请核对当前记录后再重试。",
  transaction_outcome_unknown: "本次提交结果未知。请先核对当前状态，再决定是否重试。",
  user_memory_changed: "个人记忆已变化或过期，请重新读取近期消息。",
  human_handling_active: "当前会话正在等待或由人工处理，AI 回复已暂停。",
  token_budget_exceeded: "保守 Token 预算不足，请检查用量限制。",
  summary_source_too_large:
    "一条完整历史消息超出摘要输入预算，原文和待处理边界均已保留。请由企业管理员提高 Agent 的 max_input_tokens 后重试；系统不会截断该消息后假装已处理。",
  memory_access_revoked: "会话、模型或凭证授权已变化，摘要和回复已停止交付，请刷新配置。",
  request_limit_exceeded: "请求过于频繁，请稍后重试。",
  concurrency_limit_exceeded: "并发调用已达上限，请等待已有调用结束。",
  insufficient_evidence: "资料不足，无法确认答案。",
  conflicting_evidence: "资料存在冲突，请联系人工核实。",
  interrupted_result_unknown:
    "执行中断，结果未知。请检查记录，不要盲目创建新请求。",
  resource_conflict: "资源已存在或关联冲突，请刷新列表。",
};
export function explain(code, fallback = "") {
  return errors[code] || fallback || code || "请求失败，请检查服务状态。";
}
export class StaleResponse extends Error {
  constructor() {
    super("上下文已切换");
    this.name = "StaleResponse";
  }
}
export function createClient() {
  let tenant = "",
    generation = 0,
    unauthorized = () => {};
  const pending = new Set();
  return {
    setTenant(value) {
      tenant = value || "";
      generation++;
      for (const c of pending) c.abort();
      pending.clear();
    },
    onUnauthorized(fn) {
      unauthorized = fn;
    },
    async request(path, options = {}) {
      const epoch = generation,
        controller = new AbortController();
      const abort = () => controller.abort();
      if (options.signal?.aborted) abort();
      else options.signal?.addEventListener("abort", abort, { once: true });
      pending.add(controller);
      const assertCurrent = () => {
        if (epoch !== generation) throw new StaleResponse();
        if (controller.signal.aborted)
          throw new DOMException("请求已取消，结果可能未知。", "AbortError");
      };
      const headers = { ...options.headers };
      if (tenant) headers["X-Tenant-ID"] = tenant;
      let body = options.body;
      if (body && !(body instanceof FormData)) {
        headers["Content-Type"] = "application/json";
        body = JSON.stringify(body);
      }
      try {
        const response = await globalThis.fetch("/api/v1" + path, {
          ...options,
          body,
          headers,
          signal: controller.signal,
          credentials: "same-origin",
          cache: "no-store",
        });
        assertCurrent();
        if (response.ok && options.onEvent) {
          const result = await readEvents(response, (event, value) => {
            assertCurrent();
            options.onEvent(event, value);
          }).catch((error) => {
            assertCurrent();
            if (error.status === 401) unauthorized();
            throw error;
          });
          assertCurrent();
          return result;
        }
        const value = response.status === 204 ? null : await response.json();
        assertCurrent();
        if (!response.ok) {
          const error = new Error(
            explain(value?.error?.code, value?.error?.message),
          );
          error.status = response.status;
          error.code = value?.error?.code;
          error.requestId = value?.request_id;
          if ((response.status === 401 && path !== "/web-session") ||
              error.code === "authentication_required") unauthorized();
          throw error;
        }
        return value;
      } catch (error) {
        assertCurrent();
        if (error instanceof TypeError)
          throw new Error(
            "网络连接中断，操作结果可能未知。请检查记录，重试发送将复用原请求标识。",
          );
        throw error;
      } finally {
        pending.delete(controller);
        options.signal?.removeEventListener("abort", abort);
      }
    },
  };
}
export async function requestIdentity(payload, previous) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload));
  const digest = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (b) => b.toString(16).padStart(2, "0"),
  ).join("");
  return previous?.digest === digest
    ? previous
    : { digest, key: crypto.randomUUID() };
}

function readSend(key) {
  try {
    return JSON.parse(sessionState.get(key));
  } catch {
    return null;
  }
}

export async function staffSendIdentity(prefix, content, human, agent) {
  const { digest, key } = await requestIdentity({ content });
  const storageKey = `${prefix}.${digest}`;
  const stored = readSend(storageKey);
  const legacy = readSend(prefix);
  let send = stored || { key, mode: human ? "human" : "ai", agent: human ? undefined : agent };
  if (!stored && legacy?.digest) {
    for (const mode of legacy.mode ? [legacy.mode] : ["human", "ai"]) {
      const priorAgent = legacy.agent || agent;
      const payload = mode === "human" ? { role: "assistant", content } : { agent_config_id: priorAgent, content };
      if ((await requestIdentity(payload)).digest === legacy.digest) {
        send = { key: legacy.key, mode, agent: mode === "ai" ? priorAgent : undefined };
        break;
      }
    }
  }
  return { send, storageKey, retireLegacy: legacy?.key === send.key };
}
