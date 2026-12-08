import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Loader2, Send } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, type AgentsData, type Job, type Task } from "../api";
import { agentHue, agentLabel } from "../lib/agents";
import { AttachedTask, TaskPicker } from "./TaskPicker";
import { useToast } from "./ui";

/** One place to give work, on every page: ask Gabe, or send a job straight to any agent. */
export function AskBar() {
  const qc = useQueryClient();
  const nav = useNavigate();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const { data } = useQuery({ queryKey: ["agents"], queryFn: () => api.get<AgentsData>("/api/agents"), refetchInterval: 5000 });
  const agents = useMemo(() => (data?.agents ?? []).map((a, _, all) => ({ ...a, hue: agentHue(a, all) })), [data]);
  const [to, setTo] = useState("");
  const [text, setText] = useState("");
  const [task, setTask] = useState<Task | null>(null);
  const a = agents.find((x) => x.id === to) ?? agents.find((x) => x.kind === "chief") ?? agents[0];

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); input.current?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const give = useMutation({
    mutationFn: () => api.post<{ session_id?: string; job?: Job }>(`/api/agents/${a!.id}/jobs`, { text: text.trim(), task_id: task?.id }),
    onSuccess: (r) => {
      setText("");
      setTask(null);
      qc.invalidateQueries({ queryKey: ["agents"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["sessions"] });
      if (r.job) { qc.setQueryData(["job", "brief"], r.job); toast("Writing a fresh brief", a!.hue); return; }
      if (a!.kind === "chief" && r.session_id) { nav(`/ask/${r.session_id}`); return; }
      toast(`${agentLabel(a!)} is on it`, a!.hue, r.session_id ? { label: "Open", onClick: () => nav(`/ask/${r.session_id}`) } : undefined);
    },
    onError: (e: Error) => toast(e.message, "danger"),
  });

  if (!a) return null;
  const brief = a.kind === "briefing";
  const busy = give.isPending || (brief && a.status === "working");
  const ready = brief || !!text.trim() || !!task;

  return (
    <form className="ask-bar job-bar" data-area={a.hue} onSubmit={(e) => { e.preventDefault(); if (ready && !busy) give.mutate(); }}>
      <label className="sr-only" htmlFor="ask-bar-to">To</label>
      <select id="ask-bar-to" className="select job-to" value={a.id} onChange={(e) => setTo(e.target.value)}>
        {agents.map((x) => <option key={x.id} value={x.id} disabled={x.paused}>{x.kind === "chief" ? `To ${agentLabel(x)}` : agentLabel(x)}{x.paused ? " (paused)" : ""}</option>)}
      </select>
      {brief ? (
        <button className="btn btn-primary" disabled={busy || a.paused}>
          {busy ? <Loader2 size={16} className="spin" /> : <FileText size={16} />} Write brief now
        </button>
      ) : (
        <>
          <div className="job-input">
            {task && <AttachedTask task={task} onRemove={() => setTask(null)} />}
            <label className="sr-only" htmlFor="ask-bar-text">{a.kind === "chief" ? `Ask ${agentLabel(a)}` : `Job for ${agentLabel(a)}`}</label>
            <input id="ask-bar-text" ref={input} className="input" autoComplete="off"
              placeholder={task ? "Add a note (optional)" : a.kind === "chief" ? `Ask ${agentLabel(a)} or give it a job` : `Give ${agentLabel(a)} a job`}
              value={text} onChange={(e) => setText(e.target.value)} />
          </div>
          <TaskPicker value={task} onChange={setTask} />
          <button className="btn btn-primary" disabled={!ready || busy}>
            {busy ? <Loader2 size={16} className="spin" /> : <Send size={16} />} Send
          </button>
        </>
      )}
    </form>
  );
}
