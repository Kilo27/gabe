import type { Agent } from "../api";
import type { Area } from "./areas";
import { tool } from "./tools";

export type AgentHue = Area | "neutral";

/** Each agent's colour: Gabe blue, the brief writer yellow, a specialist the colour of the work it mostly does.
 *  A specialist whose kind of work already has an agent stays neutral rather than borrowing an unrelated area's hue. */
export function agentHue(a: Agent, all: Agent[]): AgentHue {
  if (a.kind === "chief") return "ask";
  if (a.kind === "briefing") return "today";
  const counts: Record<string, number> = {};
  for (const t of a.tools) {
    const area = tool(t).area;
    if (area !== "neutral") counts[area] = (counts[area] ?? 0) + 1;
  }
  const best = Object.entries(counts).sort((x, y) => y[1] - x[1])[0]?.[0] as Area | undefined;
  // Earlier agents keep their colour when new ones are added: only look at those listed before this one.
  const before = all.slice(0, all.indexOf(a)).filter((o) => o.kind === "member");
  const taken = new Set(before.map((o) => agentHue(o, all)));
  return best && !taken.has(best) ? best : "neutral";
}

export function agentLabel(a: Agent) {
  return a.name;
}

export function nowText(a: Agent): string {
  if (a.status === "paused") return a.held ? "Paused (its manager is paused)" : "Paused";
  if (a.status === "waiting") return a.asking ? "Has a question for you" : "Waiting for your OK";
  if (!a.now) return a.status === "working" ? "Working…" : a.never_used ? "Never used" : "Idle";
  if (a.now.kind === "tool") return tool(a.now.tool).past(a.now.input);
  return a.now.text;
}

export const MODELS: Record<string, string> = { haiku: "Haiku", sonnet: "Sonnet", opus: "Opus" };
/** One word on what each model is for, shown beside its name where you pick one. */
export const MODEL_HINT: Record<string, string> = { haiku: "fastest", sonnet: "balanced", opus: "most capable" };
/** A tier's name, or a model on a provider ("zai:glm-5.3") as "glm-5.3 · zai". */
export const modelLabel = (m?: string | null) => {
  if (!m) return "Default";
  if (MODELS[m]) return MODELS[m];
  const i = m.indexOf(":");
  return i > 0 ? `${m.slice(i + 1)} · ${m.slice(0, i)}` : m;
};
