import React from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import { LayoutDashboard, Layers, CheckSquare, History, Shield, Users, KeyRound, LogOut } from 'lucide-react';
import type { User } from '../types';
import api, { clearAuthSession } from '../api';

interface Props {
  user: User;
}

export const Sidebar: React.FC<Props> = ({ user }) => {
  const navigate = useNavigate();

  const canApprove = user.role === 'approver' || user.role === 'admin';

  const navItems = [
    { to: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { to: '/catalogue', label: 'Catalogue', icon: Layers },
    ...(canApprove ? [{ to: '/approvals', label: 'Approvals', icon: CheckSquare }] : []),
    { to: '/executions', label: 'Executions', icon: History },
    ...(user.role === 'admin' ? [{ to: '/users', label: 'Users', icon: Users }] : []),
  ];

  const handleLogout = async () => {
    try {
      await api.post('/api/v1/auth/logout');
    } catch {
      // Clear local session even if token already expired
    } finally {
      clearAuthSession();
      navigate('/login', { replace: true });
    }
  };

  const roleBadgeClass =
    user.role === 'admin'
      ? 'bg-rose-50 text-rose-700 border border-rose-200'
      : user.role === 'approver'
      ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
      : 'bg-indigo-50 text-indigo-700 border border-indigo-200';

  return (
    <aside className="w-64 flex flex-col h-screen bg-white border-r border-slate-200">
      {/* Brand Header */}
      <div className="px-6 py-5 border-b border-slate-200">
        <div className="flex items-center gap-2.5">
          <div className="w-9 h-9 rounded-lg bg-indigo-600 flex items-center justify-center text-white font-bold text-sm shadow-sm shadow-indigo-500/20">
            IA
          </div>
          <div>
            <h1 className="text-base font-bold text-slate-900 tracking-wide">Infra Portal</h1>
            <p className="text-xs text-slate-500">Lightweight Automation</p>
          </div>
        </div>
      </div>

      {/* Main Navigation */}
      <nav className="flex-1 px-3 py-4 space-y-1">
        {navItems.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            className={({ isActive }) =>
              `flex items-center gap-3 px-3.5 py-2.5 rounded-lg text-sm font-medium transition-colors ${
                isActive
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
              }`
            }
          >
            <Icon size={18} />
            {label}
          </NavLink>
        ))}
      </nav>

      {/* Authenticated User Session Panel */}
      <div className="px-4 py-4 border-t border-slate-200 bg-slate-50 space-y-3">
        <div className="flex items-center justify-between">
          <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider flex items-center gap-1.5">
            <Shield size={13} className="text-indigo-600" /> Session
          </span>
          <span className={`text-[10px] font-semibold px-2 py-0.5 rounded-full uppercase ${roleBadgeClass}`}>
            {user.role}
          </span>
        </div>

        <div className="text-xs">
          <p className="font-semibold text-slate-900 truncate">{user.name}</p>
          <p className="text-[11px] text-slate-500 truncate font-mono">{user.email || user.username}</p>
        </div>

        <div className="flex flex-col gap-1.5 pt-1">
          <button
            type="button"
            onClick={() => navigate('/change-password')}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-white border border-slate-200 hover:bg-slate-100 text-slate-700 text-xs font-medium transition-colors"
          >
            <KeyRound size={13} /> Change Password
          </button>
          <button
            type="button"
            onClick={handleLogout}
            className="w-full flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-white border border-slate-200 hover:bg-rose-50 hover:border-rose-200 hover:text-rose-700 text-slate-700 text-xs font-medium transition-colors"
          >
            <LogOut size={13} /> Sign Out
          </button>
        </div>
      </div>
    </aside>
  );
};
