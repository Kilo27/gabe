import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, Navigate, Route, Routes, useNavigate } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { api, type Setup } from "./api";
import { PageHeader } from "./components/ui";
import { Shell } from "./components/Shell";
import Activity from "./pages/Activity";
import Agents from "./pages/Agents";
import FaqBot from "./pages/FaqBot";
import Chat from "./pages/Chat";
import SettingsPage from "./pages/Settings";
import Tasks from "./pages/Tasks";
import Today from "./pages/Today";
import Welcome from "./pages/Welcome";

export default function App() {
  const navigate = useNavigate();
  const [skipped, setSkipped] = useState(false);
  // Until Gabe's model has a key, the welcome screen asks for one. While the keychain is still
  // being read ("checking"), the app shows as usual rather than asking for a key it may have.
  const { data: setup } = useQuery({
    queryKey: ["setup"],
    queryFn: () => api.get<Setup>("/api/setup"),
    refetchInterval: (q) => (q.state.data?.checking ? 1000 : false),
  });
  if (setup?.needs_key && !skipped) {
    return <Welcome onOtherProvider={() => { setSkipped(true); navigate("/settings/advanced"); }} />;
  }
  return (
    <Shell>
      <Routes>
        <Route path="/" element={<Today />} />
        <Route path="/today" element={<Navigate to="/" replace />} />
        <Route path="/agents" element={<Agents />} />
        <Route path="/agents/faq" element={<>
          <PageHeader area="agents" title="FAQ bot" actions={<Link to="/agents" className="btn btn-ghost"><ArrowLeft size={16} /> Agents</Link>} />
          <FaqBot />
        </>} />
        <Route path="/ask" element={<Chat />} />
        <Route path="/ask/:id" element={<Chat />} />
        {/* Pages folded into others; old addresses still land somewhere sensible. */}
        <Route path="/approvals" element={<Navigate to="/" replace />} />
        <Route path="/tasks" element={<Tasks />} />
        <Route path="/inbox" element={<Navigate to="/" replace />} />
        <Route path="/notes" element={<Navigate to="/settings/notes" replace />} />
        <Route path="/activity" element={<Activity />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/settings/:tab" element={<SettingsPage />} />
        <Route path="*" element={<Today />} />
      </Routes>
    </Shell>
  );
}
