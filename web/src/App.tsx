import { Link, Navigate, Route, Routes } from "react-router-dom";
import { ArrowLeft } from "lucide-react";
import { PageHeader } from "./components/ui";
import { Shell } from "./components/Shell";
import Activity from "./pages/Activity";
import Agents from "./pages/Agents";
import FaqBot from "./pages/FaqBot";
import Chat from "./pages/Chat";
import SettingsPage from "./pages/Settings";
import Tasks from "./pages/Tasks";
import Today from "./pages/Today";

export default function App() {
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
