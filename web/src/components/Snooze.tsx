/** Snooze something until a day: tomorrow, next Monday or a week from today (company dates). */

export function addDays(iso: string, n: number) {
  const d = new Date(iso + "T00:00:00");
  d.setDate(d.getDate() + n);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function snoozeChoices(today: string) {
  const day = new Date(today + "T00:00:00").getDay(); // 0 Sun … 6 Sat
  const toMonday = ((8 - day) % 7) || 7;
  return [
    { label: "Tomorrow", value: addDays(today, 1) },
    ...(toMonday > 1 ? [{ label: "Monday", value: addDays(today, toMonday) }] : []),
    { label: "In a week", value: addDays(today, 7) },
  ];
}

export function untilLabel(iso?: string | null) {
  if (!iso) return "";
  return new Date(iso.slice(0, 10) + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

export function SnoozePick({ today, onPick, disabled, label = "Snooze" }: { today: string; onPick: (day: string) => void; disabled?: boolean; label?: string }) {
  return (
    <select className="select snooze-pick" aria-label={label} value="" disabled={disabled} onChange={(e) => e.target.value && onPick(e.target.value)} onClick={(e) => e.stopPropagation()}>
      <option value="">{label}</option>
      {snoozeChoices(today).map((c) => <option key={c.value} value={c.value}>{c.label} · {untilLabel(c.value)}</option>)}
    </select>
  );
}
