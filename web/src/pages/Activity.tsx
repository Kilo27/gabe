import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { ChevronDown, Download, History } from "lucide-react";
import { api, getText, native, type AgentsData, type AuditRow } from "../api";
import { agentHue } from "../lib/agents";
import { Timelines } from "./Agents";
import { useOverview } from "../components/Shell";
import { Chip, Empty, PageHeader, Segmented, SkeletonList, useToast } from "../components/ui";
import { clock } from "../lib/format";
import { LOOKUPS, agentName, humanize, outcome, showValue, tool } from "../lib/tools";

export function ActivityRow({ row, compact }: { row: AuditRow; compact?: boolean }) {
  const { data: ov } = useOverview();
  const [open, setOpen] = useState(false);
  const t = tool(row.tool);
  const o = outcome(row.outcome);
  const input = row.input && typeof row.input === "object" ? Object.entries(row.input) : [];
  return (
    <li className="activity-row" data-area={t.area}>
      <span className="dot" aria-hidden />
      <div className="grow">
        <div className="activity-line">
          <span className="activity-what">{row.outcome === "ok" ? t.past(row.input) : t.label}</span>
          {row.outcome !== "ok" && <Chip hue={o.area} title={o.help}>{o.label}</Chip>}
        </div>
        <div className="faint">
          {clock(row.ts)} · {agentName(row.agent, ov?.assistant)}
        </div>
        {open && (
          <div className="activity-detail">
            {row.outcome !== "ok" && <p className="muted">{o.help}</p>}
            {input.length > 0 && (
              <dl className="kv">
                {input.map(([k, v]) => (
                  <div key={k}>
                    <dt>{humanize(k)}</dt>
                    <dd>{showValue(row.tool, k, v)}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        )}
      </div>
      {!compact && (
        <button className="btn btn-ghost btn-sm btn-icon" onClick={() => setOpen(!open)} aria-expanded={open} aria-label={open ? "Hide details" : "Show details"}>
          <ChevronDown size={17} className="chev" data-open={open} />
        </button>
      )}
    </li>
  );
}

type Show = "done" | "all" | "problem";

export default function Activity() {
  const toast = useToast();
  const { data: ov } = useOverview();
  const [who, setWho] = useState("");
  const [show, setShow] = useState<Show>("done");
  const [what, setWhat] = useState("");
  const [limit, setLimit] = useState(150);
  const params = new URLSearchParams({ limit: String(limit) });
  if (who) params.set("who", who);
  if (show === "problem") params.set("outcome", "problem");
  if (what) params.set("tool", what);
  const { data, isLoading } = useQuery({
    queryKey: ["activity", who, show, what, limit],
    queryFn: () => api.get<{ total: number; rows: AuditRow[]; agents: string[]; tools: string[] }>(`/api/activity?${params}`),
    refetchInterval: 8000,
  });

  const team = useQuery({ queryKey: ["agents"], queryFn: () => api.get<AgentsData>("/api/agents"), refetchInterval: 8000 });
  const agents = useMemo(() => (team.data?.agents ?? []).map((a, _, all) => ({ ...a, hue: agentHue(a, all) })), [team.data]);
  // "What was done": things someone could see or would want to undo, plus anything that went wrong.
  const rows = (data?.rows ?? []).filter((r) => show !== "done" || !LOOKUPS.has(r.tool) || r.outcome !== "ok");
  const folded = (data?.rows.length ?? 0) - rows.length;

  const days: [string, AuditRow[]][] = [];
  for (const r of rows) {
    const d = new Date(r.ts).toDateString();
    const last = days[days.length - 1];
    if (last && last[0] === d) last[1].push(r);
    else days.push([d, [r]]);
  }

  return (
    <>
      <PageHeader area="activity" actions={
        <button className="btn" onClick={async () => {
          const app = native();
          if (!app) { location.href = "/api/activity.csv"; return; }
          try {
            if (await app.save_text("gabe-activity.csv", await getText("/api/activity.csv"))) toast("Exported", "activity");
          } catch (e) { toast((e as Error).message, "danger"); }
        }}>
          <Download size={16} /> Export CSV
        </button>
      } />
      <div className="toolbar">
        <Segmented<Show> label="Show" value={show} onChange={setShow} options={[{ value: "done", label: "What was done" }, { value: "all", label: "Every step" }, { value: "problem", label: "Only problems" }]} />
        <select className="select toolbar-select" value={who} onChange={(e) => setWho(e.target.value)} aria-label="Who did it">
          <option value="">Every agent</option>
          {data?.agents.map((a) => <option key={a} value={a}>{agentName(a, ov?.assistant)}</option>)}
        </select>
        <select className="select toolbar-select" value={what} onChange={(e) => setWhat(e.target.value)} aria-label="What kind of action">
          <option value="">Any action</option>
          {data?.tools.map((t) => <option key={t} value={t}>{tool(t).label}</option>)}
        </select>
      </div>
      {team.data && !who && (
        <section className="panel mb-16" aria-labelledby="today-lanes" data-area="activity">
          <div className="panel-head">
            <span className="swatch" />
            <h2 id="today-lanes">Today by agent</h2>
          </div>
          <Timelines agents={agents} timeline={team.data.timeline} isToday={team.data.day === team.data.today} />
        </section>
      )}
      <div className="panel">
        {isLoading ? <SkeletonList rows={6} /> : !rows.length ? (
          <Empty hue="activity" icon={History} title={show === "problem" ? "No problems" : "Nothing here yet"} action={show === "done" && folded > 0 ? <button className="btn" onClick={() => setShow("all")}>Show every step</button> : undefined}>
          </Empty>
        ) : (
          <>
            {days.map(([d, rows]) => (
              <section key={d}>
                <h2 className="day-head">{d === new Date().toDateString() ? "Today" : new Date(d).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}</h2>
                <ul className="activity-list">{rows.map((r, i) => <ActivityRow key={r.ts + i} row={r} />)}</ul>
              </section>
            ))}
            {folded > 0 && (
              <p className="faint pad-y-8">{folded} lookups hidden. <button className="link-btn" onClick={() => setShow("all")}>Show every step</button></p>
            )}
            {data && data.total > data.rows.length && (
              <div className="pad-16 center">
                <button className="btn" onClick={() => setLimit(limit + 200)}>Show older ({data.total - data.rows.length} more)</button>
              </div>
            )}
          </>
        )}
      </div>
    </>
  );
}
