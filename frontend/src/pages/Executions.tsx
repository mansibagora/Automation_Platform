import React, { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { History, RefreshCw, ExternalLink, Terminal } from 'lucide-react';
import type { AutomationRequest, Execution } from '../types';
import api from '../api';
import { StatusChip } from '../components/StatusChip';

type ExecutionsTab = 'executions' | 'rejected' | 'pending';

export const Executions: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get('tab');
  const initialTab: ExecutionsTab =
    tabParam === 'rejected' || tabParam === 'pending' ? tabParam : 'executions';

  const [activeTab, setActiveTab] = useState<ExecutionsTab>(initialTab);
  const [executions, setExecutions] = useState<Execution[]>([]);
  const [requests, setRequests] = useState<AutomationRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedExec, setSelectedExec] = useState<Execution | null>(null);
  const [syncingId, setSyncingId] = useState<string | null>(null);

  useEffect(() => {
    if (tabParam === 'rejected' || tabParam === 'pending' || tabParam === 'executions') {
      setActiveTab(tabParam);
    }
  }, [tabParam]);

  const handleTabChange = (tab: ExecutionsTab) => {
    setActiveTab(tab);
    setSearchParams(tab === 'executions' ? {} : { tab });
  };

  const fetchExecutions = () => {
    setLoading(true);
    Promise.all([
      api.get('/api/v1/executions'),
      api.get('/api/v1/requests'),
    ])
      .then(([execRes, reqRes]) => {
        setExecutions(execRes.data);
        setRequests(reqRes.data);
        setLoading(false);
      })
      .catch(() => setLoading(false));
  };

  useEffect(() => {
    fetchExecutions();
  }, []);

  useEffect(() => {
    const activeExecs = executions.filter(
      (e) => e.status === 'QUEUED' || e.status === 'RUNNING'
    );
    if (activeExecs.length === 0) return;

    const timer = setInterval(async () => {
      await Promise.allSettled(
        activeExecs.map((e) => api.post(`/api/v1/executions/${e.id}/sync`))
      );
      fetchExecutions();
    }, 10000);

    return () => clearInterval(timer);
  }, [executions]);

  const handleSync = async (execId: string) => {
    setSyncingId(execId);
    try {
      await api.post(`/api/v1/executions/${execId}/sync`);
      fetchExecutions();
    } catch (err) {
      console.error(err);
    } finally {
      setSyncingId(null);
    }
  };

  const getWorkflowName = (exec: Execution) =>
    exec.workflow_file || exec.github_workflow || 'workflow.yml';

  const getTriggeredBy = (exec: Execution) =>
    exec.reviewed_by || exec.requested_by || exec.triggered_by || 'operator';

  const getFormattedDate = (exec: Execution) => {
    const rawDate = exec.dispatched_at || exec.triggered_at;
    if (!rawDate) return '-';
    try {
      return new Date(rawDate).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    } catch {
      return String(rawDate);
    }
  };

  const getExecutionLogs = (exec: Execution) =>
    exec.log_summary || exec.execution_logs || 'No logs generated yet.';

  const activeSelectedExec = selectedExec
    ? executions.find((e) => e.id === selectedExec.id) || selectedExec
    : null;

  const openLogsModal = (exec: Execution) => {
    setSelectedExec(exec);
    if (exec.status === 'QUEUED' || exec.status === 'RUNNING') {
      handleSync(exec.id);
    }
  };

  const rejectedRequests = requests.filter((r) => r.status === 'REJECTED');
  const pendingRequests = requests.filter((r) => r.status === 'PENDING_APPROVAL');

  const formatTimestamp = (rawDate?: string) => {
    if (!rawDate) return '-';
    try {
      return new Date(rawDate).toLocaleString([], {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return String(rawDate);
    }
  };

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-slate-200 pb-5">
        <div>
          <h2 className="text-xl font-bold text-slate-900 tracking-tight flex items-center gap-2">
            <History className="text-indigo-600" size={22} />
            Execution Monitor & History
          </h2>
          <p className="text-xs text-slate-500 mt-1">
            Real-time GitHub Actions workflow execution tracking, pending requests, and rejected workflows.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="flex bg-white border border-slate-200 rounded-lg p-1 shadow-sm">
            <button
              onClick={() => handleTabChange('executions')}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-all ${
                activeTab === 'executions'
                  ? 'bg-indigo-600 text-white shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              Executions ({executions.length})
            </button>
            <button
              onClick={() => handleTabChange('rejected')}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-all ${
                activeTab === 'rejected'
                  ? 'bg-rose-600 text-white shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              Rejected ({rejectedRequests.length})
            </button>
            <button
              onClick={() => handleTabChange('pending')}
              className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-all ${
                activeTab === 'pending'
                  ? 'bg-amber-600 text-white shadow-sm'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              Pending ({pendingRequests.length})
            </button>
          </div>

          <button
            onClick={fetchExecutions}
            className="bg-white border border-slate-200 hover:border-slate-300 text-slate-700 hover:text-slate-900 px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-2 transition-all shadow-sm"
          >
            <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
            Refresh
          </button>
        </div>
      </div>

      {/* Table */}
      <div className="bg-white border border-slate-200 rounded-xl overflow-hidden shadow-sm">
        <div className="overflow-x-auto">
          {activeTab === 'executions' && (
            <table className="w-full text-left text-xs text-slate-700">
            <thead className="bg-slate-50 uppercase text-[10px] tracking-wider text-slate-500 border-b border-slate-200">
              <tr>
                <th className="py-3 px-4">Execution ID</th>
                <th className="py-3 px-4">Automation</th>
                <th className="py-3 px-4">SID</th>
                <th className="py-3 px-4">Status</th>
                <th className="py-3 px-4">GitHub Run</th>
                <th className="py-3 px-4">Triggered By</th>
                <th className="py-3 px-4">Started At</th>
                <th className="py-3 px-4 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {loading ? (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-slate-500">
                    Loading execution history...
                  </td>
                </tr>
              ) : executions.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-slate-500">
                    No executions recorded yet.
                  </td>
                </tr>
              ) : (
                executions.map((exec) => (
                  <tr key={exec.id} className="hover:bg-slate-50 transition-colors">
                    <td className="py-3.5 px-4 font-mono font-medium text-slate-800">
                      #{exec.id.slice(0, 8)}
                    </td>
                    <td className="py-3.5 px-4 font-medium text-slate-900">
                      <div>{exec.automation_name || 'Automation'}</div>
                      <div className="text-[10px] text-slate-500 font-mono">{getWorkflowName(exec)}</div>
                    </td>
                    <td className="py-3.5 px-4 font-mono font-bold text-slate-800">
                      {exec.sid || '-'}
                    </td>
                    <td className="py-3.5 px-4">
                      <StatusChip status={exec.status} />
                    </td>
                    <td className="py-3.5 px-4">
                      {exec.github_run_url ? (
                        <a
                          href={exec.github_run_url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 text-indigo-600 hover:text-indigo-500 hover:underline font-mono text-[11px]"
                        >
                          Run #{exec.github_run_id || 'View'}
                          <ExternalLink size={10} />
                        </a>
                      ) : (
                        <span className="text-[11px] text-slate-500 font-mono">
                          {exec.github_run_id ? `#${exec.github_run_id}` : 'Dispatched'}
                        </span>
                      )}
                    </td>
                    <td className="py-3.5 px-4 text-slate-600">
                      {getTriggeredBy(exec)}
                    </td>
                    <td className="py-3.5 px-4 text-slate-500">
                      {getFormattedDate(exec)}
                    </td>
                    <td className="py-3.5 px-4 text-right">
                      <div className="flex items-center justify-end gap-2">
                        <button
                          onClick={() => openLogsModal(exec)}
                          className="bg-slate-100 hover:bg-slate-200 text-slate-700 hover:text-slate-900 px-2 py-1 rounded text-xs transition-colors flex items-center gap-1"
                          title="View Execution Logs"
                        >
                          <Terminal size={12} /> Logs
                        </button>
                        <button
                          onClick={() => handleSync(exec.id)}
                          disabled={syncingId === exec.id}
                          className="bg-slate-100 hover:bg-indigo-600 text-slate-700 hover:text-white px-2 py-1 rounded text-xs transition-colors flex items-center gap-1 disabled:opacity-50"
                          title="Sync status with GitHub API"
                        >
                          <RefreshCw size={12} className={syncingId === exec.id ? 'animate-spin' : ''} />
                          Sync
                        </button>
                      </div>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
          )}

          {activeTab === 'rejected' && (
            <table className="w-full text-left text-xs text-slate-700">
              <thead className="bg-slate-50 uppercase text-[10px] tracking-wider text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-3 px-4">Request ID</th>
                  <th className="py-3 px-4">Automation</th>
                  <th className="py-3 px-4">SID</th>
                  <th className="py-3 px-4">Action</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4">Requested By</th>
                  <th className="py-3 px-4">Rejected By</th>
                  <th className="py-3 px-4">Reason</th>
                  <th className="py-3 px-4">Rejected At</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200">
                {loading ? (
                  <tr>
                    <td colSpan={9} className="py-8 text-center text-slate-500">
                      Loading rejected workflows...
                    </td>
                  </tr>
                ) : rejectedRequests.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="py-8 text-center text-slate-500">
                      No rejected workflows found.
                    </td>
                  </tr>
                ) : (
                  rejectedRequests.map((req) => (
                    <tr key={req.id} className="hover:bg-slate-50 transition-colors">
                      <td className="py-3.5 px-4 font-mono font-medium text-slate-800">
                        #{req.id.slice(0, 8)}
                      </td>
                      <td className="py-3.5 px-4 font-medium text-slate-900">
                        <div>{req.automation_name}</div>
                        <div className="text-[10px] text-slate-500">{req.category} • {req.os}</div>
                      </td>
                      <td className="py-3.5 px-4 font-mono font-bold text-slate-800">
                        {req.sid}
                      </td>
                      <td className="py-3.5 px-4">
                        <span className={`text-[11px] font-bold px-2 py-0.5 rounded ${
                          req.action === 'START'
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                            : 'bg-rose-50 text-rose-700 border border-rose-200'
                        }`}>
                          {req.action}
                        </span>
                      </td>
                      <td className="py-3.5 px-4">
                        <StatusChip status={req.status} />
                      </td>
                      <td className="py-3.5 px-4 text-slate-600">
                        {req.requested_by}
                      </td>
                      <td className="py-3.5 px-4 text-slate-600">
                        {req.reviewed_by || '-'}
                      </td>
                      <td className="py-3.5 px-4 text-rose-700 max-w-xs">
                        {req.review_comment || 'Rejected by approver'}
                      </td>
                      <td className="py-3.5 px-4 text-slate-500">
                        {formatTimestamp(req.reviewed_at || req.requested_at)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}

          {activeTab === 'pending' && (
            <table className="w-full text-left text-xs text-slate-700">
              <thead className="bg-slate-50 uppercase text-[10px] tracking-wider text-slate-500 border-b border-slate-200">
                <tr>
                  <th className="py-3 px-4">Request ID</th>
                  <th className="py-3 px-4">Automation</th>
                  <th className="py-3 px-4">SID</th>
                  <th className="py-3 px-4">Action</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4">Requested By</th>
                  <th className="py-3 px-4">Submitted At</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200">
                {loading ? (
                  <tr>
                    <td colSpan={7} className="py-8 text-center text-slate-500">
                      Loading pending requests...
                    </td>
                  </tr>
                ) : pendingRequests.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-8 text-center text-slate-500">
                      No pending approval requests.
                    </td>
                  </tr>
                ) : (
                  pendingRequests.map((req) => (
                    <tr key={req.id} className="hover:bg-slate-50 transition-colors">
                      <td className="py-3.5 px-4 font-mono font-medium text-slate-800">
                        #{req.id.slice(0, 8)}
                      </td>
                      <td className="py-3.5 px-4 font-medium text-slate-900">
                        <div>{req.automation_name}</div>
                        <div className="text-[10px] text-slate-500">{req.category} • {req.os}</div>
                      </td>
                      <td className="py-3.5 px-4 font-mono font-bold text-slate-800">
                        {req.sid}
                      </td>
                      <td className="py-3.5 px-4">
                        <span className={`text-[11px] font-bold px-2 py-0.5 rounded ${
                          req.action === 'START'
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                            : 'bg-rose-50 text-rose-700 border border-rose-200'
                        }`}>
                          {req.action}
                        </span>
                      </td>
                      <td className="py-3.5 px-4">
                        <StatusChip status={req.status} />
                      </td>
                      <td className="py-3.5 px-4 text-slate-600">
                        {req.requested_by}
                      </td>
                      <td className="py-3.5 px-4 text-slate-500">
                        {formatTimestamp(req.requested_at)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* Execution Logs Modal */}
      {activeSelectedExec && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 backdrop-blur-sm p-4">
          <div className="bg-white border border-slate-200 rounded-xl max-w-4xl w-full p-6 shadow-xl flex flex-col max-h-[85vh]">
            <div className="flex items-center justify-between pb-4 border-b border-slate-200">
              <div>
                <h3 className="text-base font-bold text-slate-900 flex items-center gap-2">
                  <Terminal size={16} className="text-indigo-600" />
                  Execution Logs: #{activeSelectedExec.id.slice(0, 8)}
                </h3>
                <p className="text-xs text-slate-500 font-mono mt-0.5">
                  Workflow: {getWorkflowName(activeSelectedExec)} • SID: {activeSelectedExec.sid || '-'}
                </p>
              </div>
              <button
                onClick={() => setSelectedExec(null)}
                className="text-slate-400 hover:text-slate-700 text-sm p-1"
              >
                ✕
              </button>
            </div>

            <div className="flex-1 overflow-auto bg-slate-50 rounded-lg p-4 font-mono text-xs text-slate-800 my-4 border border-slate-200 whitespace-pre-wrap">
              {getExecutionLogs(activeSelectedExec)}
            </div>

            <div className="flex justify-between items-center pt-2">
              <StatusChip status={activeSelectedExec.status} />
              <div className="flex items-center gap-2">
                <button
                  onClick={() => handleSync(activeSelectedExec.id)}
                  disabled={syncingId === activeSelectedExec.id}
                  className="px-3 py-1.5 text-xs font-semibold bg-indigo-600 hover:bg-indigo-500 text-white rounded-lg transition-colors flex items-center gap-1.5 disabled:opacity-50"
                >
                  <RefreshCw size={12} className={syncingId === activeSelectedExec.id ? 'animate-spin' : ''} />
                  Refresh Logs
                </button>
                <button
                  onClick={() => setSelectedExec(null)}
                  className="px-4 py-1.5 text-xs font-semibold bg-slate-100 hover:bg-slate-200 text-slate-800 rounded-lg transition-colors"
                >
                  Close
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
