import {
  Activity, CalendarCheck2, CheckSquare, Inbox, MessageCircle, NotebookPen, Settings, ShieldCheck, Workflow,
  type LucideIcon,
} from "lucide-react";

export type Area = "today" | "ask" | "approvals" | "tasks" | "inbox" | "notes" | "activity" | "agents" | "settings";

/** Every area keeps its hue. `nav` areas are pages in the rail; the rest live inside other pages
 * (approvals and email on Today, notes in Settings). Groups are split by a rule in the rail. */
export const AREAS: { id: Area; path: string; label: string; short: string; icon: LucideIcon; group: 0 | 1; nav: boolean }[] = [
  { id: "today", path: "/", label: "Today", short: "Today", icon: CalendarCheck2, group: 0, nav: true },
  { id: "ask", path: "/ask", label: "Ask Gabe", short: "Ask", icon: MessageCircle, group: 0, nav: true },
  { id: "tasks", path: "/tasks", label: "Tasks", short: "Tasks", icon: CheckSquare, group: 0, nav: true },
  { id: "activity", path: "/activity", label: "Activity", short: "Activity", icon: Activity, group: 0, nav: true },
  { id: "agents", path: "/agents", label: "Agents", short: "Agents", icon: Workflow, group: 1, nav: true },
  { id: "settings", path: "/settings", label: "Settings", short: "Settings", icon: Settings, group: 1, nav: true },
  { id: "approvals", path: "/", label: "Needs you", short: "Needs you", icon: ShieldCheck, group: 0, nav: false },
  { id: "inbox", path: "/", label: "Email", short: "Email", icon: Inbox, group: 0, nav: false },
  { id: "notes", path: "/settings/notes", label: "What Gabe knows", short: "Notes", icon: NotebookPen, group: 1, nav: false },
];

export const NAV = AREAS.filter((a) => a.nav);

export const area = (id: Area) => AREAS.find((a) => a.id === id)!;
