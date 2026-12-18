import React from 'react';

interface Props {
  status: string;
}

export const StatusChip: React.FC<Props> = ({ status }) => {
  const styles: Record<string, string> = {
    PENDING_APPROVAL: 'bg-amber-50 text-amber-700 border-amber-200',
    APPROVED: 'bg-emerald-50 text-emerald-700 border-emerald-200',
    REJECTED: 'bg-rose-50 text-rose-700 border-rose-200',
    QUEUED: 'bg-blue-50 text-blue-700 border-blue-200',
    RUNNING: 'bg-indigo-50 text-indigo-700 border-indigo-200 animate-pulse',
    COMPLETED: 'bg-emerald-50 text-emerald-700 border-emerald-200',
    FAILED: 'bg-rose-50 text-rose-700 border-rose-200',
  };

  const currentStyle = styles[status] || 'bg-slate-100 text-slate-700 border-slate-200';

  return (
    <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold border ${currentStyle}`}>
      {status.replace('_', ' ')}
    </span>
  );
};
