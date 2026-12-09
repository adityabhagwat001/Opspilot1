import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Mail, RefreshCw, Trash2, ExternalLink, ShieldAlert, ArrowLeft, CheckCircle2 } from 'lucide-react';
import { api } from '../services/api';

interface DevEmailItem {
  id: string;
  to_email: string;
  subject: string;
  body_text: string;
  email_type: string;
  action_url?: string | null;
  token?: string | null;
  is_read: boolean;
  provider: string;
  created_at: string;
}

export const DevInboxPage: React.FC = () => {
  const [messages, setMessages] = useState<DevEmailItem[]>([]);
  const [filterEmail, setFilterEmail] = useState('');
  const [loading, setLoading] = useState(true);
  const [disabledProd, setDisabledProd] = useState(false);
  const [error, setError] = useState('');

  const loadInbox = async () => {
    setLoading(true);
    setError('');
    try {
      const env = await api.getDevEnvironment();
      if (!env.is_dev_or_demo && env.environment === 'production') {
        setDisabledProd(true);
        setMessages([]);
        return;
      }
      const res = await api.getDevInbox(filterEmail.trim() || undefined);
      setMessages(res.messages || []);
    } catch (err: any) {
      if (err?.response?.status === 404) {
        setDisabledProd(true);
      } else {
        setError(err?.response?.data?.detail || 'Failed to load local development inbox.');
      }
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadInbox();
  }, []);

  const handleClear = async () => {
    try {
      await api.clearDevInbox();
      setMessages([]);
    } catch {
      // ignore
    }
  };

  return (
    <div className="max-w-5xl mx-auto px-4 py-8 space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-800 pb-4">
        <div className="flex items-center gap-3">
          <div className="p-2.5 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-400">
            <Mail className="w-5 h-5" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-white">Local Development Email Inbox</h1>
            <p className="text-xs text-slate-400">
              Simulated email delivery for verification links, employee invitations, and password resets (non-production only)
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Link
            to="/login"
            className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-800 text-xs text-slate-300 hover:bg-slate-800 flex items-center gap-1.5"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            Back to Login
          </Link>
          {!disabledProd && (
            <>
              <button
                onClick={() => void loadInbox()}
                className="px-3 py-1.5 rounded-lg bg-slate-900 border border-slate-800 text-xs text-slate-200 hover:bg-slate-800 flex items-center gap-1.5"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                Refresh
              </button>
              <button
                onClick={() => void handleClear()}
                className="px-3 py-1.5 rounded-lg bg-rose-500/10 border border-rose-500/20 text-xs text-rose-300 hover:bg-rose-500/20 flex items-center gap-1.5"
              >
                <Trash2 className="w-3.5 h-3.5" />
                Clear
              </button>
            </>
          )}
        </div>
      </div>

      {disabledProd ? (
        <div className="p-6 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-200 flex items-center gap-3 text-sm">
          <ShieldAlert className="w-5 h-5 text-rose-400 shrink-0" />
          <span>The local development inbox is disabled in production environments.</span>
        </div>
      ) : (
        <>
          <div className="flex gap-2">
            <input
              type="text"
              value={filterEmail}
              onChange={(e) => setFilterEmail(e.target.value)}
              placeholder="Filter by recipient email (e.g. admin@acme.example)"
              className="flex-1 px-3.5 py-2 bg-slate-900 border border-slate-800 rounded-lg text-xs text-white placeholder-slate-500 focus:outline-none focus:border-emerald-500"
            />
            <button
              onClick={() => void loadInbox()}
              className="px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold"
            >
              Filter
            </button>
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-300 text-xs">{error}</div>
          )}

          {!loading && messages.length === 0 && (
            <div className="p-10 text-center bg-slate-900/50 border border-slate-800 rounded-xl text-slate-400 text-sm">
              No messages in the local development inbox yet. Register an organization, resend verification, or invite an employee to see messages here.
            </div>
          )}

          <div className="space-y-4">
            {messages.map((msg) => (
              <div key={msg.id} className="bg-[#0b1120] border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="px-2 py-0.5 rounded bg-sky-500/10 border border-sky-500/20 text-sky-300 text-[10px] font-mono uppercase">
                        {msg.email_type}
                      </span>
                      <span className="text-sm font-semibold text-white">{msg.subject}</span>
                    </div>
                    <div className="text-xs text-slate-400 mt-1">
                      To: <span className="font-mono text-emerald-300">{msg.to_email}</span> • {new Date(msg.created_at).toLocaleString()}
                    </div>
                  </div>
                  {msg.action_url && (
                    <a
                      href={msg.action_url}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold shrink-0"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      Open Action Link
                      <ExternalLink className="w-3 h-3" />
                    </a>
                  )}
                </div>
                <pre className="p-3 rounded-lg bg-slate-950 border border-slate-800 text-xs text-slate-300 whitespace-pre-wrap font-mono">
                  {msg.body_text}
                </pre>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
};

