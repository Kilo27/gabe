import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Loader2 } from "lucide-react";
import { useState } from "react";
import { api, native, type Setup } from "../api";
import { BrandMark } from "../components/BrandMark";

const KEYS_URL = "https://console.anthropic.com/settings/keys";
const open = (url: string) => (native() ? native()!.open_url(url) : window.open(url, "_blank", "noopener"));

/** First run: Gabe needs a key for its model before anything else works. */
export default function Welcome({ onOtherProvider }: { onOtherProvider: () => void }) {
  const qc = useQueryClient();
  const [key, setKey] = useState("");
  const save = useMutation({
    mutationFn: (k: string) => api.post<Setup>("/api/setup/key", { key: k }),
    onSuccess: (d) => {
      qc.setQueryData(["setup"], d);
      qc.invalidateQueries();
    },
  });
  return (
    <main className="welcome" data-area="ask">
      <form
        className="welcome-card"
        onSubmit={(e) => {
          e.preventDefault();
          if (key.trim()) save.mutate(key.trim());
        }}
      >
        <BrandMark size={56} />
        <h1>Welcome to Gabe</h1>
        <label className="field">
          <span>Anthropic API key</span>
          <input
            className="input"
            type="password"
            autoComplete="off"
            spellCheck={false}
            autoFocus
            placeholder="sk-ant-…"
            value={key}
            onChange={(e) => { setKey(e.target.value); save.reset(); }}
            aria-invalid={save.isError || undefined}
            aria-describedby={save.isError ? "welcome-error" : undefined}
          />
        </label>
        {save.isError && <p id="welcome-error" className="welcome-error" role="alert">{save.error.message}</p>}
        <button className="btn btn-primary" disabled={!key.trim() || save.isPending}>
          {save.isPending ? <Loader2 size={16} className="spin" /> : <ArrowRight size={16} />}
          {save.isPending ? "Checking" : "Continue"}
        </button>
        <div className="welcome-links">
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => open(KEYS_URL)}>Get a key</button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onOtherProvider}>Other providers</button>
        </div>
      </form>
    </main>
  );
}
