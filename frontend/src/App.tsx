import React, { useState, useEffect } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom';
import { Navbar } from './components/Navbar';
import { DashboardPage } from './pages/DashboardPage';
import { ChatPage } from './pages/ChatPage';
import { ApprovalsPage } from './pages/ApprovalsPage';
import { IntegrationsPage } from './pages/IntegrationsPage';
import { GitHubDevOpsPage } from './pages/GitHubDevOpsPage';
import { AuditPage } from './pages/AuditPage';
import { CompanyManagementPage } from './pages/CompanyManagementPage';
import { LoginPage } from './pages/LoginPage';
import { AcceptInvitePage } from './pages/AcceptInvitePage';
import { ErrorBoundary } from './components/ErrorBoundary';
import { api } from './services/api';
import { User } from './types';

export const App: React.FC = () => {
  const [user, setUser] = useState<User | null>(null);
  const [pendingApprovalsCount, setPendingApprovalsCount] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);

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
        {user && (
          <Navbar
            user={user}
            pendingApprovalsCount={pendingApprovalsCount}
            onLogout={handleLogout}
          />
        )}

        <main className="flex-1">
          <ErrorBoundary>
            <Routes>
              <Route
                path="/login"
                element={
                  user ? <Navigate to="/" replace /> : <LoginPage onLoginSuccess={handleLoginSuccess} />
                }
              />
              <Route path="/accept-invite" element={<AcceptInvitePage />} />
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
          </ErrorBoundary>
        </main>
      </div>
    </Router>
  );
};

export default App;
