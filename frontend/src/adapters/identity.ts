import { sessionState } from "./storage";

export async function requestIdentity(
  payload: unknown,
  previous?: { digest: string; key: string } | null,
) {
  const bytes = new TextEncoder().encode(JSON.stringify(payload));
  const digest = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (b) => b.toString(16).padStart(2, "0"),
  ).join("");
  return previous?.digest === digest
    ? previous
    : { digest, key: crypto.randomUUID() };
}

type StaffSend = { key: string; mode: "human" | "ai"; agent?: string };

function readSend(key: string): (StaffSend & { digest?: string }) | null {
  try {
    return JSON.parse(sessionState.get(key) || "null");
  } catch {
    return null;
  }
}

export async function staffSendIdentity(prefix: string, content: string, human: boolean, agent: string) {
  const { digest, key } = await requestIdentity({ content });
  const storageKey = `${prefix}.${digest}`;
  const stored = readSend(storageKey);
  const legacy = readSend(prefix);
  const currentMode = human ? "human" : "ai";
  let send: StaffSend = stored || { key, mode: currentMode, agent: human ? undefined : agent };
  if (!stored && legacy?.digest) {
    const modes = legacy.mode ? [legacy.mode] : ["human", "ai"] as const;
    for (const mode of modes) {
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
