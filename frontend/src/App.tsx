import React, { useState, useEffect, Suspense, lazy } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate, Link } from 'react-router-dom';
import { Navbar } from './components/Navbar';
import { LoginPage } from './pages/LoginPage';
import { ErrorBoundary } from './components/ErrorBoundary';
import { api } from './services/api';
import { User } from './types';

const DashboardPage = lazy(() => import('./pages/DashboardPage').then((m) => ({ default: m.DashboardPage })));
const ChatPage = lazy(() => import('./pages/ChatPage').then((m) => ({ default: m.ChatPage })));
const ApprovalsPage = lazy(() => import('./pages/ApprovalsPage').then((m) => ({ default: m.ApprovalsPage })));
const IntegrationsPage = lazy(() => import('./pages/IntegrationsPage').then((m) => ({ default: m.IntegrationsPage })));
const GitHubDevOpsPage = lazy(() => import('./pages/GitHubDevOpsPage').then((m) => ({ default: m.GitHubDevOpsPage })));
const AuditPage = lazy(() => import('./pages/AuditPage').then((m) => ({ default: m.AuditPage })));
const CompanyManagementPage = lazy(() => import('./pages/CompanyManagementPage').then((m) => ({ default: m.CompanyManagementPage })));
const AcceptInvitePage = lazy(() => import('./pages/AcceptInvitePage').then((m) => ({ default: m.AcceptInvitePage })));
const DevInboxPage = lazy(() => import('./pages/DevInboxPage').then((m) => ({ default: m.DevInboxPage })));

export const App: React.FC = () => {
  const [user, setUser] = useState<User | null>(null);
  const [pendingApprovalsCount, setPendingApprovalsCount] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [devEnv, setDevEnv] = useState<{ is_dev_or_demo: boolean; email_provider: string; dns_provider: string } | null>(null);

  useEffect(() => {
    void api.getDevEnvironment().then(setDevEnv).catch(() => {});
  }, []);

  useEffect(() => {
    let isMounted = true;
    const initSession = async () => {
      const token = localStorage.getItem('opspilot_token');
      if (!token) {
        if (isMounted) {
          setUser(null);
          setLoading(false);
        }
        return;
      }

      try {
        const u = await api.getMe();
        if (isMounted) {
          const ownerKey = `${u.id}:${u.workspace_id || 'default-ops'}`;
          const prevOwner = localStorage.getItem('opspilot_chat_owner');
          if (prevOwner && prevOwner !== ownerKey) {
            localStorage.removeItem('opspilot_active_chat_id');
            localStorage.removeItem('opspilot_new_chat_requested');
          }
          localStorage.setItem('opspilot_chat_owner', ownerKey);
          setUser(u);
        }
      } catch {
        localStorage.removeItem('opspilot_token');
        if (isMounted) setUser(null);
      } finally {
        if (isMounted) setLoading(false);
      }
    };

    void initSession();
    return () => {
      isMounted = false;
    };
  }, []);

  useEffect(() => {
    if (!user) return;
    let isMounted = true;
    const pollPending = async () => {
      if (!localStorage.getItem('opspilot_token')) {
        if (isMounted) setPendingApprovalsCount(0);
        return;
      }
      try {
        const apps = await api.getApprovals('pending');
        if (isMounted) setPendingApprovalsCount(apps.length);
      } catch {
        // ignore
      }
    };

    void pollPending();
    const interval = setInterval(() => {
      void pollPending();
    }, 10000);
    return () => {
      isMounted = false;
      clearInterval(interval);
    };
  }, [user]);

  const handleLogout = () => {
    void api.logout().catch(() => {});
    localStorage.removeItem('opspilot_token');
    localStorage.removeItem('opspilot_active_chat_id');
    localStorage.removeItem('opspilot_new_chat_requested');
    localStorage.removeItem('opspilot_chat_owner');
    setUser(null);
    setPendingApprovalsCount(0);
  };

  const handleLoginSuccess = (loggedInUser: User) => {
    const ownerKey = `${loggedInUser.id}:${loggedInUser.workspace_id || 'default-ops'}`;
    const prevOwner = localStorage.getItem('opspilot_chat_owner');
    if (prevOwner !== ownerKey) {
      localStorage.removeItem('opspilot_active_chat_id');
      localStorage.removeItem('opspilot_new_chat_requested');
    }
    localStorage.setItem('opspilot_chat_owner', ownerKey);
    setUser(loggedInUser);
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-[#070b14] flex items-center justify-center">
        <div className="w-8 h-8 border-4 border-emerald-500/20 border-t-emerald-400 rounded-full animate-spin"></div>
      </div>
    );
  }

  return (
    <Router>
      <div className="min-h-screen bg-[#070b14] flex flex-col text-slate-100">
        {devEnv?.is_dev_or_demo && (
          <div className="bg-amber-500/10 border-b border-amber-500/20 px-4 py-1.5 text-center text-xs text-amber-200 flex flex-wrap items-center justify-center gap-3">
            <span className="font-semibold">Development / Demo Environment — Simulated Verification</span>
            <span className="text-amber-300/80">
              (Email: {devEnv.email_provider} • DNS: {devEnv.dns_provider})
            </span>
            <Link to="/dev-inbox" className="underline text-emerald-300 hover:text-emerald-200 font-medium">
              Open Local Verification Inbox
            </Link>
          </div>
        )}
        {user && (
          <Navbar
            user={user}
            pendingApprovalsCount={pendingApprovalsCount}
            onLogout={handleLogout}
          />
        )}

        <main className="flex-1">
          <ErrorBoundary>
            <Suspense
              fallback={
                <div className="min-h-[60vh] flex items-center justify-center">
                  <div className="w-8 h-8 border-4 border-emerald-500/20 border-t-emerald-400 rounded-full animate-spin"></div>
                </div>
              }
            >
              <Routes>
              <Route
                path="/login"
                element={
                  user ? <Navigate to="/" replace /> : <LoginPage onLoginSuccess={handleLoginSuccess} />
                }
              />
              <Route path="/accept-invite" element={<AcceptInvitePage />} />
              <Route path="/dev-inbox" element={<DevInboxPage />} />
              {user ? (
                <>
                  <Route path="/" element={<DashboardPage />} />
                  <Route path="/chat" element={<ChatPage />} />
                  <Route path="/approvals" element={<ApprovalsPage currentUser={user} />} />
                  <Route path="/github" element={<GitHubDevOpsPage currentUser={user} />} />
                  <Route path="/integrations" element={<IntegrationsPage currentUser={user} />} />
                  <Route path="/audit" element={<AuditPage currentUser={user} />} />
                  <Route
                    path="/company"
                    element={
                      user.role === 'admin' ? (
                        <CompanyManagementPage currentUser={user} />
                      ) : (
                        <Navigate to="/" replace />
                      )
                    }
                  />
                  <Route path="*" element={<Navigate to="/" replace />} />
                </>
              ) : (
                <Route path="*" element={<Navigate to="/login" replace />} />
              )}
            </Routes>
            </Suspense>
          </ErrorBoundary>
        </main>
      </div>
    </Router>
  );
};

export default App;
