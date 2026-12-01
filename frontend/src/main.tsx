import { StrictMode, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AllCommunityModule, ModuleRegistry } from "ag-grid-community";
import "./index.css";
import { AuthProvider, useAuth } from "./auth";
import Layout from "./components/Layout";
import { Spinner } from "./components/ui";
import Admin from "./pages/Admin";
import Audit from "./pages/Audit";
import Compare from "./pages/Compare";
import Dashboard from "./pages/Dashboard";
import FinalRound from "./pages/FinalRound";
import IdeaDetail from "./pages/IdeaDetail";
import Ideas from "./pages/Ideas";
import ImportPage from "./pages/Import";
import Login from "./pages/Login";
import Outbox from "./pages/Outbox";
import PromptStudio from "./pages/PromptStudio";
import Runs from "./pages/Runs";
import External from "./pages/External";
import { JobsPage } from "./pages/Admin";
import Insights from "./pages/Insights";
import PublicSubmit from "./pages/PublicSubmit";

ModuleRegistry.registerModules([AllCommunityModule]);

function Protected({ children }: { children: ReactNode }) {
  const { user, loading } = useAuth();
  if (loading) return <Spinner />;
  return user ? <>{children}</> : <Navigate to="/login" replace />;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AuthProvider>
      <BrowserRouter basename={import.meta.env.BASE_URL.replace(/\/$/, "")}>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/submit/:token" element={<PublicSubmit />} />
          <Route path="/final/preview/:id" element={<Protected><PublicSubmit preview /></Protected>} />
          <Route element={<Protected><Layout /></Protected>}>
            <Route index element={<Dashboard />} />
            <Route path="ideas" element={<Ideas />} />
            <Route path="ideas/:id" element={<IdeaDetail />} />
            <Route path="final" element={<FinalRound />} />
            <Route path="compare" element={<Compare />} />
            <Route path="prompts" element={<PromptStudio />} />
            <Route path="runs" element={<Runs />} />
            <Route path="external" element={<External />} />
            <Route path="jobs" element={<JobsPage />} />
            <Route path="insights" element={<Insights />} />
            <Route path="import" element={<ImportPage />} />
            <Route path="outbox" element={<Outbox />} />
            <Route path="admin" element={<Admin />} />
            <Route path="audit" element={<Audit />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  </StrictMode>,
);
