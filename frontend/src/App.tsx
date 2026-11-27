import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { useState, useEffect } from 'react';
import { Sidebar } from './components/Sidebar';
import { Dashboard } from './pages/Dashboard';
import { Catalogue } from './pages/Catalogue';
import { Approvals } from './pages/Approvals';
import { Executions } from './pages/Executions';
import { Login } from './pages/Login';
import { ChangePassword } from './pages/ChangePassword';
import { Users } from './pages/Users';
import api, { getStoredToken, getStoredUser, updateStoredUser, clearAuthSession } from './api';
import type { User } from './types';

function ProtectedShell({ user }: { user: User }) {
  return (
    <div className="flex h-screen bg-slate-900 text-slate-100 font-sans">
      <Sidebar user={user} />
      <main className="flex-1 overflow-auto bg-slate-950 p-8">
        <Routes>
          <Route path="/" element={<Navigate to="/dashboard" replace />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/catalogue" element={<Catalogue />} />
          <Route
            path="/approvals"
            element={
              user.role === 'approver' || user.role === 'admin' ? (
                <Approvals />
              ) : (
                <Navigate to="/dashboard" replace />
              )
            }
          />
          <Route path="/executions" element={<Executions />} />
          <Route
            path="/users"
            element={user.role === 'admin' ? <Users /> : <Navigate to="/dashboard" replace />}
          />
          <Route path="/portal/*" element={<Navigate to="/dashboard" replace />} />
          <Route path="*" element={<Navigate to="/dashboard" replace />} />
        </Routes>
      </main>
    </div>
  );
}

export default function App() {
  const [token, setToken] = useState<string | null>(() => getStoredToken());
  const [user, setUser] = useState<User | null>(() => getStoredUser());

  useEffect(() => {
    const syncAuth = () => {
      setToken(getStoredToken());
      setUser(getStoredUser());
    };
    window.addEventListener('portal_auth_changed', syncAuth);
    return () => window.removeEventListener('portal_auth_changed', syncAuth);
  }, []);

  useEffect(() => {
    if (token) {
      api
        .get('/api/v1/auth/me')
        .then((res) => {
          updateStoredUser(res.data);
        })
        .catch(() => {
          clearAuthSession();
        });
    }
  }, [token]);

  const isAuthenticated = Boolean(token && user);

  return (
    <BrowserRouter>
      <Routes>
        <Route
          path="/login"
          element={
            isAuthenticated ? (
              <Navigate to={user?.must_change_password ? '/change-password' : '/dashboard'} replace />
            ) : (
              <Login />
            )
          }
        />
        <Route
          path="/change-password"
          element={
            isAuthenticated ? <ChangePassword /> : <Navigate to="/login" replace />
          }
        />
        <Route
          path="/*"
          element={
            !isAuthenticated ? (
              <Navigate to="/login" replace />
            ) : user?.must_change_password ? (
              <Navigate to="/change-password" replace />
            ) : (
              <ProtectedShell user={user!} />
            )
          }
        />
      </Routes>
    </BrowserRouter>
  );
}
