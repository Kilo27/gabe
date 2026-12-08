import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Trash2, Zap } from "lucide-react";
import { Link } from "react-router-dom";
import { api, type Schedule } from "../api";
import { Chip, useToast } from "./ui";

function nextRun(ts: string) {
  const d = new Date(ts);
  const t = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return new Date().toDateString() === d.toDateString() ? t : `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}, ${t}`;
}

/** The bots' recurring jobs: what runs on a timetable, kept apart from tasks. */
export function Schedules() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery({ queryKey: ["schedules"], queryFn: () => api.get<Schedule[]>("/api/schedules"), refetchInterval: 15000 });
  const done = () => qc.invalidateQueries({ queryKey: ["schedules"] });
  const fail = (e: Error) => toast(e.message, "danger");
  const pause = useMutation({ mutationFn: (s: Schedule) => api.patch(`/api/schedules/${s.id}`, { paused: !s.paused }), onSuccess: done, onError: fail });
  const run = useMutation({ mutationFn: (s: Schedule) => api.post(`/api/schedules/${s.id}/run`), onSuccess: () => { done(); toast("Running", "agents"); }, onError: fail });
  const remove = useMutation({ mutationFn: (s: Schedule) => api.del(`/api/schedules/${s.id}`), onSuccess: done, onError: fail });
  if (!data?.length) return null;
  return (
    <section className="panel" aria-labelledby="schedules-title" data-area="agents">
      <div className="panel-head">
        <h2 id="schedules-title">Schedules</h2>
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr><th>Job</th><th>Who</th><th>When</th><th>Next</th><th /></tr>
          </thead>
          <tbody>
            {data.map((s) => (
              <tr key={s.id} data-done={s.paused}>
                <td>
                  {s.session_id ? <Link className="link-btn" to={`/ask/${s.session_id}`}>{s.name}</Link> : s.name}
                  <div className="faint">{s.instruction}</div>
                </td>
                <td>{s.member_name ?? "Gabe"}</td>
                <td>{s.when}</td>
                <td>{s.paused ? <Chip hue="neutral">Paused</Chip> : s.next_run ? nextRun(s.next_run) : <span className="faint">—</span>}</td>
                <td>
                  <div className="row gap-4 end nowrap">
                    <button className="btn btn-ghost" title="Run now" aria-label={`Run ${s.name} now`} onClick={() => run.mutate(s)} disabled={run.isPending}><Zap size={15} /></button>
                    <button className="btn btn-ghost" title={s.paused ? "Resume" : "Pause"} aria-label={`${s.paused ? "Resume" : "Pause"} ${s.name}`} onClick={() => pause.mutate(s)}>{s.paused ? <Play size={15} /> : <Pause size={15} />}</button>
                    <button className="btn btn-ghost" title="Delete" aria-label={`Delete ${s.name}`} onClick={() => confirm(`Delete “${s.name}”?`) && remove.mutate(s)}><Trash2 size={15} /></button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
