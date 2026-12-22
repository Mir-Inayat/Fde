import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, type ConversationFilters } from './api';
import type {
  ConversationDetailResponse,
  ConversationSummary,
  LedgerRow,
  MetricsResponse,
} from './types';
import { VoiceModal } from './VoiceModal';

const REASON_OPTIONS = [
  'CUSTOMER_NOT_REACHABLE',
  'ADDRESS_ISSUE',
  'FUTURE_DELIVERY_REQUESTED',
  'CUSTOMER_REFUSED',
  'COD_NOT_READY',
];

const LANG_OPTIONS = ['en', 'hinglish', 'hi', 'ta'];

const STATUS_OPTIONS = [
  'OPEN',
  'INIT',
  'AWAITING_REPLY',
  'AWAITING_CONFIRM',
  'AWAITING_ADDRESS',
  'AWAITING_SLOT',
  'RESCUED',
  'RTO',
  'OPTED_OUT',
  'ESCALATED',
  'CLOSED',
  'REMINDER_SENT',
];

function stateBadgeClass(state: string): string {
  const s = (state || '').toUpperCase();
  if (s.includes('RESCUED') || s.includes('RESOLVED') || s === 'CONFIRMED' || s === 'WRITTEN' || s === 'SUCCESS' || s === 'COMMITTED') {
    return 'border-[#86bc25]/40 bg-[#86bc25]/15 text-[#a9e34b]';
  }
  if (s.includes('OPT_OUT') || s.includes('OPTED_OUT')) {
    return 'border-amber-500/40 bg-amber-500/15 text-amber-300';
  }
  if (s.includes('RTO') || s.includes('FAIL') || s.includes('ERROR') || s.includes('ESCALATED')) {
    return 'border-rose-500/40 bg-rose-500/15 text-rose-300';
  }
  if (s.includes('UNKNOWN') || s.includes('PENDING')) {
    return 'border-orange-500/40 bg-orange-500/15 text-orange-300';
  }
  if (s.includes('AWAITING') || s.includes('REMINDER') || s.includes('OPEN')) {
    return 'border-sky-500/40 bg-sky-500/15 text-sky-300';
  }
  return 'border-[#1f2937] bg-[#17202c] text-slate-300';
}

function formatDuration(sec: number): string {
  if (!Number.isFinite(sec) || sec <= 0) return '—';
  if (sec < 60) return `${Math.round(sec)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return s > 0 ? `${m}m ${s}s` : `${m}m`;
}

function truncateKey(key: string): string {
  if (!key) return '—';
  if (key.length <= 16) return key;
  return `${key.slice(0, 8)}…${key.slice(-6)}`;
}

export function OpsConsole() {
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetailResponse | null>(null);

  const [filters, setFilters] = useState<ConversationFilters>({
    status: '',
    reason_code: '',
    brand: '',
    lang: '',
    owner: '',
    search: '',
  });

  const [loadingList, setLoadingList] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const [showMasked, setShowMasked] = useState(false);
  const [replyText, setReplyText] = useState('');
  const [voiceOpen, setVoiceOpen] = useState(false);

  const notify = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((cur) => (cur === msg ? null : cur)), 3200);
  };

  const fetchMetricsAndList = useCallback(async () => {
    setLoadingList(true);
    setError(null);
    try {
      const [m, list] = await Promise.all([
        api.getMetrics().catch(() => null),
        api.listConversations(filters),
      ]);
      if (m) setMetrics(m);
      const rows = list.items ?? [];
      setItems(rows);
      setSelectedId((prev) => {
        if (prev && rows.some((r) => r.id === prev)) return prev;
        return rows.length > 0 ? rows[0].id : null;
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load Ops queue');
    } finally {
      setLoadingList(false);
    }
  }, [filters]);

  const fetchDetail = useCallback(async (id: string) => {
    setLoadingDetail(true);
    try {
      const d = await api.getConversation(id);
      setDetail(d);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load conversation');
    } finally {
      setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void fetchMetricsAndList();
  }, [fetchMetricsAndList]);

  useEffect(() => {
    if (selectedId) {
      void fetchDetail(selectedId);
    } else {
      setDetail(null);
    }
  }, [selectedId, fetchDetail]);

  const brandOptions = useMemo(() => {
    const s = new Set<string>();
    items.forEach((i) => {
      if (i.brand) s.add(i.brand);
    });
    return Array.from(s).sort();
  }, [items]);

  const handleTakeoverToggle = async () => {
    if (!detail) return;
    setActionBusy(true);
    try {
      const isHuman = detail.conversation.owner === 'human';
      if (isHuman) {
        await api.releaseConversation(detail.conversation.id);
        notify('Released conversation back to bot');
      } else {
        await api.takeoverConversation(detail.conversation.id);
        notify('Human operator took over conversation');
      }
      await Promise.all([fetchDetail(detail.conversation.id), fetchMetricsAndList()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update ownership');
    } finally {
      setActionBusy(false);
    }
  };

  const handleSendReply = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !replyText.trim()) return;
    setActionBusy(true);
    try {
      await api.replyAsOperator(detail.conversation.id, replyText.trim());
      setReplyText('');
      notify('Operator reply sent');
      await fetchDetail(detail.conversation.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send reply');
    } finally {
      setActionBusy(false);
    }
  };

  const handleSendReminder = async () => {
    if (!detail) return;
    setActionBusy(true);
    try {
      await api.sendReminder(detail.conversation.id);
      notify('Reminder dispatched');
      await Promise.all([fetchDetail(detail.conversation.id), fetchMetricsAndList()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send reminder');
    } finally {
      setActionBusy(false);
    }
  };

  const handleReconcile = async (row: LedgerRow) => {
    setActionBusy(true);
    try {
      await api.reconcileLedger(row.idempotency_key);
      notify(`Reconciled ${truncateKey(row.idempotency_key)}`);
      if (detail) {
        await Promise.all([fetchDetail(detail.conversation.id), fetchMetricsAndList()]);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Reconciliation failed');
    } finally {
      setActionBusy(false);
    }
  };

  const isHumanOwner = detail?.conversation.owner === 'human';

  return (
    <div className="flex flex-col gap-3 p-3 sm:gap-4 sm:p-4 lg:h-full lg:overflow-hidden">
      {/* KPI Strip */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
        <KpiCard
          label="Contacted"
          value={metrics ? String(metrics.contacted) : '—'}
          sub={metrics ? `${metrics.resolved} resolved` : 'loading'}
        />
        <KpiCard
          label="Rescue Pending %"
          value={metrics ? `${metrics.rescue_pending_pct.toFixed(1)}%` : '—'}
          sub="open / awaiting"
          accent={metrics && metrics.rescue_pending_pct < 30 ? 'green' : 'sky'}
        />
        <KpiCard
          label="Median Resolve"
          value={metrics ? formatDuration(metrics.median_resolve_sec) : '—'}
          sub="first NDR to action"
        />
        <KpiCard
          label="Opted-Out"
          value={metrics ? String(metrics.opted_out) : '—'}
          sub="STOP honoured"
          accent={metrics && metrics.opted_out > 0 ? 'amber' : 'neutral'}
        />
        <KpiCard
          label="Unknown Writes"
          value={metrics ? String(metrics.unknown_writes) : '—'}
          sub="needs reconcile"
          accent={metrics && metrics.unknown_writes > 0 ? 'rose' : 'green'}
        />
        <KpiCard
          label="Cost / Rescued"
          value={metrics ? `₹${metrics.cost_per_rescued_inr.toFixed(2)}` : '—'}
          sub={
            metrics
              ? `vs ₹175 RTO · ₹${Math.round(metrics.total_saved_inr).toLocaleString('en-IN')} saved`
              : 'vs ₹175 RTO saved'
          }
          accent="green"
        />
      </div>

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[#1f2937] bg-[#121821] px-3 py-2.5">
        <input
          type="text"
          value={filters.search ?? ''}
          onChange={(e) => setFilters((f) => ({ ...f, search: e.target.value }))}
          placeholder="Search AWB, customer, city..."
          className="min-w-[180px] flex-1 rounded-lg border border-[#1f2937] bg-[#0b0f14] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-[#86bc25] focus:outline-none"
        />
        <FilterSelect
          value={filters.status ?? ''}
          onChange={(v) => setFilters((f) => ({ ...f, status: v }))}
          placeholder="All States"
          options={STATUS_OPTIONS}
        />
        <FilterSelect
          value={filters.reason_code ?? ''}
          onChange={(v) => setFilters((f) => ({ ...f, reason_code: v }))}
          placeholder="All Reasons"
          options={REASON_OPTIONS}
        />
        <FilterSelect
          value={filters.brand ?? ''}
          onChange={(v) => setFilters((f) => ({ ...f, brand: v }))}
          placeholder="All Brands"
          options={brandOptions}
        />
        <FilterSelect
          value={filters.lang ?? ''}
          onChange={(v) => setFilters((f) => ({ ...f, lang: v }))}
          placeholder="All Langs"
          options={LANG_OPTIONS}
        />
        <FilterSelect
          value={filters.owner ?? ''}
          onChange={(v) => setFilters((f) => ({ ...f, owner: v }))}
          placeholder="All Owners"
          options={['bot', 'human']}
        />
        <button
          onClick={() => void fetchMetricsAndList()}
          disabled={loadingList}
          className="flex items-center gap-1.5 rounded-lg border border-[#86bc25]/40 bg-[#86bc25]/15 px-3 py-1.5 text-xs font-medium text-[#a9e34b] transition hover:bg-[#86bc25]/25 disabled:opacity-50"
        >
          <span className={loadingList ? 'animate-spin' : ''}>↻</span>
          Refresh
        </button>
      </div>

      {/* Status Banners */}
      {error && (
        <div className="flex items-center justify-between rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          <span>{error}</span>
          <button onClick={() => setError(null)} className="text-rose-200 hover:underline">
            Dismiss
          </button>
        </div>
      )}
      {toast && (
        <div className="rounded-lg border border-[#86bc25]/40 bg-[#86bc25]/15 px-3 py-1.5 text-xs text-[#a9e34b]">
          {toast}
        </div>
      )}

      {/* Main Split View */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Left: NDR Queue Table */}
        <div className="flex max-h-[42vh] min-h-[220px] flex-col overflow-hidden rounded-xl border border-[#1f2937] bg-[#121821] lg:col-span-5 lg:max-h-none lg:min-h-0">
          <div className="flex items-center justify-between border-b border-[#1f2937] px-4 py-2.5">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              NDR Queue ({items.length})
            </h2>
            <span className="font-mono-id text-[11px] text-slate-500">live</span>
          </div>
          <div className="min-h-0 flex-1 overflow-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 z-10 border-b border-[#1f2937] bg-[#0b0f14] text-[10px] uppercase tracking-wider text-slate-400">
                <tr>
                  <th className="px-3 py-2">AWB</th>
                  <th className="px-3 py-2">Brand</th>
                  <th className="px-3 py-2">Reason</th>
                  <th className="px-3 py-2">Lang</th>
                  <th className="px-3 py-2">State</th>
                  <th className="px-3 py-2">Owner</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#1f2937]/70">
                {items.length === 0 && (
                  <tr>
                    <td colSpan={6} className="px-4 py-10 text-center text-slate-500">
                      {loadingList ? 'Loading conversations...' : 'No conversations match filters.'}
                    </td>
                  </tr>
                )}
                {items.map((row) => {
                  const selected = row.id === selectedId;
                  return (
                    <tr
                      key={row.id}
                      onClick={() => setSelectedId(row.id)}
                      className={`cursor-pointer transition ${
                        selected
                          ? 'bg-[#86bc25]/10 hover:bg-[#86bc25]/15'
                          : 'hover:bg-[#17202c]'
                      }`}
                    >
                      <td className="px-3 py-2.5 font-mono-id text-[11px] font-medium text-white">
                        {row.awb}
                      </td>
                      <td className="px-3 py-2.5 text-slate-300">{row.brand}</td>
                      <td className="px-3 py-2.5 text-[11px] text-slate-400">
                        {row.reason_code.replace(/_/g, ' ')}
                      </td>
                      <td className="px-3 py-2.5 font-mono-id text-[11px] uppercase text-slate-300">
                        {row.lang}
                      </td>
                      <td className="px-3 py-2.5">
                        <span
                          className={`inline-block rounded-full border px-2 py-0.5 text-[10px] font-medium ${stateBadgeClass(
                            row.state,
                          )}`}
                        >
                          {row.state}
                        </span>
                      </td>
                      <td className="px-3 py-2.5">
                        <span
                          className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                            row.owner === 'human'
                              ? 'bg-amber-500/20 text-amber-300'
                              : 'bg-slate-700/60 text-slate-300'
                          }`}
                        >
                          {row.owner}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>

        {/* Right: Detail Split Drawer */}
        <div className="flex min-h-[420px] flex-col overflow-hidden rounded-xl border border-[#1f2937] bg-[#121821] lg:col-span-7 lg:min-h-0">
          {!detail && (
            <div className="flex h-full items-center justify-center p-8 text-sm text-slate-500">
              {loadingDetail ? 'Loading shipment details...' : 'Select an NDR conversation from the queue.'}
            </div>
          )}
          {detail && (
            <>
              {/* Drawer Header */}
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1f2937] bg-[#0b0f14]/80 px-4 py-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono-id text-sm font-semibold text-white">
                      {detail.conversation.awb}
                    </span>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${stateBadgeClass(
                        detail.conversation.state,
                      )}`}
                    >
                      {detail.conversation.state}
                    </span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                        isHumanOwner
                          ? 'bg-amber-500/20 text-amber-300'
                          : 'bg-[#86bc25]/15 text-[#a9e34b]'
                      }`}
                    >
                      owner: {detail.conversation.owner}
                    </span>
                  </div>
                  <p className="mt-0.5 text-[11px] text-slate-400">
                    {detail.shipment?.brand || detail.conversation.brand} ·{' '}
                    {detail.shipment?.customer_name || detail.conversation.customer_name || 'Customer'} ·{' '}
                    {detail.shipment?.city || detail.conversation.city || '—'} ·{' '}
                    {detail.conversation.reason_code}
                  </p>
                </div>

                {/* Action buttons */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    onClick={() => setVoiceOpen(true)}
                    className="rounded-lg border border-sky-500/40 bg-sky-500/15 px-2.5 py-1.5 text-[11px] font-medium text-sky-300 transition hover:bg-sky-500/25"
                  >
                    Voice Fallback
                  </button>
                  <button
                    onClick={() => void handleSendReminder()}
                    disabled={actionBusy}
                    className="rounded-lg border border-[#1f2937] bg-[#17202c] px-2.5 py-1.5 text-[11px] font-medium text-slate-200 transition hover:border-slate-500 disabled:opacity-50"
                  >
                    Send Reminder
                  </button>
                  <button
                    onClick={() => void handleTakeoverToggle()}
                    disabled={actionBusy}
                    className={`rounded-lg px-2.5 py-1.5 text-[11px] font-semibold transition disabled:opacity-50 ${
                      isHumanOwner
                        ? 'bg-[#86bc25] text-[#0b0f14] hover:bg-[#76a61f]'
                        : 'border border-amber-500/40 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25'
                    }`}
                  >
                    {isHumanOwner ? 'Release to Bot' : 'Take Over'}
                  </button>
                </div>
              </div>

              {/* Scrollable body */}
              <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
                {/* Transcript Section */}
                <section className="overflow-hidden rounded-xl border border-[#1f2937] bg-[#0b0f14]/60">
                  <div className="flex items-center justify-between border-b border-[#1f2937] px-3.5 py-2">
                    <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                      Conversation Transcript ({detail.messages.length})
                    </h3>
                    <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-400">
                      <input
                        type="checkbox"
                        checked={showMasked}
                        onChange={(e) => setShowMasked(e.target.checked)}
                        className="accent-[#86bc25]"
                      />
                      Show masked LLM text
                    </label>
                  </div>

                  <div className="max-h-64 space-y-2 overflow-y-auto p-3.5">
                    {detail.messages.length === 0 && (
                      <p className="text-center text-xs text-slate-500">No messages recorded yet.</p>
                    )}
                    {detail.messages.map((m, idx) => {
                      const isCust = m.role === 'customer' || m.direction === 'inbound';
                      const isOp = m.role === 'operator' || m.role === 'human';
                      const display =
                        showMasked && isCust && m.masked_text ? m.masked_text : m.text;
                      return (
                        <div
                          key={m.id ?? idx}
                          className={`flex ${isCust ? 'justify-end' : 'justify-start'}`}
                        >
                          <div
                            className={`max-w-[82%] rounded-xl border px-3 py-2 text-xs leading-relaxed ${
                              isCust
                                ? 'border-[#86bc25]/35 bg-[#86bc25]/15 text-emerald-50'
                                : isOp
                                  ? 'border-amber-500/35 bg-amber-500/15 text-amber-100'
                                  : 'border-[#1f2937] bg-[#17202c] text-slate-200'
                            }`}
                          >
                            <div className="mb-0.5 flex items-center gap-2 text-[10px] uppercase tracking-wider text-slate-400">
                              <span>{isCust ? 'Customer' : isOp ? 'Operator' : 'Bot'}</span>
                              {m.lang && <span className="font-mono-id">{m.lang}</span>}
                              {showMasked && isCust && m.masked_text && (
                                <span className="rounded bg-[#86bc25]/20 px-1 text-[9px] text-[#a9e34b]">
                                  MASKED
                                </span>
                              )}
                            </div>
                            <div className="whitespace-pre-wrap break-words">{display}</div>
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  {/* Operator Reply Composer */}
                  <form
                    onSubmit={handleSendReply}
                    className="flex items-center gap-2 border-t border-[#1f2937] bg-[#121821] p-2.5"
                  >
                    <input
                      type="text"
                      value={replyText}
                      onChange={(e) => setReplyText(e.target.value)}
                      disabled={!isHumanOwner || actionBusy}
                      placeholder={
                        isHumanOwner
                          ? 'Type operator message to customer...'
                          : 'Click "Take Over" above to reply as a human operator'
                      }
                      className="flex-1 rounded-lg border border-[#1f2937] bg-[#0b0f14] px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500 focus:border-[#86bc25] focus:outline-none disabled:cursor-not-allowed disabled:opacity-50"
                    />
                    <button
                      type="submit"
                      disabled={!isHumanOwner || actionBusy || !replyText.trim()}
                      className="rounded-lg bg-amber-500 px-3.5 py-1.5 text-xs font-semibold text-[#0b0f14] transition hover:bg-amber-400 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      Send
                    </button>
                  </form>
                </section>

                {/* Bottom Grid: Timeline + Write Ledger */}
                <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                  {/* Timeline */}
                  <section className="overflow-hidden rounded-xl border border-[#1f2937] bg-[#0b0f14]/60">
                    <div className="border-b border-[#1f2937] px-3.5 py-2">
                      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                        Per-Shipment Timeline ({detail.timeline.length})
                      </h3>
                    </div>
                    <div className="max-h-56 space-y-2 overflow-y-auto p-3.5">
                      {detail.timeline.length === 0 && (
                        <p className="text-xs text-slate-500">No timeline events yet.</p>
                      )}
                      {detail.timeline.map((ev, idx) => (
                        <div key={ev.id ?? idx} className="flex items-start gap-2.5 text-xs">
                          <span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-[#86bc25]" />
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-medium text-slate-200">
                                {ev.event || ev.event_type || ev.type || 'event'}
                              </span>
                              <span className="font-mono-id text-[10px] text-slate-500">
                                {(ev.ts || ev.created_at || '').slice(11, 19)}
                              </span>
                            </div>
                            {(ev.detail || ev.summary || ev.actor) && (
                              <p className="truncate font-mono-id text-[10px] text-slate-400">
                                {typeof ev.detail === 'object' && ev.detail !== null
                                  ? Object.entries(ev.detail as Record<string, unknown>)
                                      .map(([k, v]) => `${k}=${String(v)}`)
                                      .join(' · ')
                                  : ev.detail || ev.summary || `by ${ev.actor}`}
                              </p>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </section>

                  {/* Write Ledger */}
                  <section className="overflow-hidden rounded-xl border border-[#1f2937] bg-[#0b0f14]/60">
                    <div className="border-b border-[#1f2937] px-3.5 py-2">
                      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                        Write Ledger ({detail.ledger.length})
                      </h3>
                    </div>
                    <div className="max-h-56 overflow-auto">
                      <table className="w-full text-left text-[11px]">
                        <thead className="sticky top-0 border-b border-[#1f2937] bg-[#121821] text-[10px] uppercase text-slate-400">
                          <tr>
                            <th className="px-3 py-1.5">Idem Key</th>
                            <th className="px-2 py-1.5">Action</th>
                            <th className="px-2 py-1.5">Status</th>
                            <th className="px-2 py-1.5 text-right">Tries</th>
                            <th className="px-2 py-1.5 text-right">Ops</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#1f2937]/70">
                          {detail.ledger.length === 0 && (
                            <tr>
                              <td colSpan={5} className="px-3 py-6 text-center text-slate-500">
                                No TMS writes recorded yet.
                              </td>
                            </tr>
                          )}
                          {detail.ledger.map((row) => {
                            const statusUpper = (row.status || '').toUpperCase();
                            const needsReconcile =
                              statusUpper === 'UNKNOWN' || statusUpper === 'PENDING';
                            return (
                              <tr key={row.idempotency_key} className="hover:bg-[#17202c]">
                                <td
                                  className="px-3 py-2 font-mono-id text-slate-300"
                                  title={row.idempotency_key}
                                >
                                  {truncateKey(row.idempotency_key)}
                                </td>
                                <td className="px-2 py-2 text-slate-200">{row.action}</td>
                                <td className="px-2 py-2">
                                  <span
                                    className={`inline-block rounded-full border px-1.5 py-0.5 text-[9px] font-semibold ${stateBadgeClass(
                                      row.status,
                                    )}`}
                                  >
                                    {row.status}
                                  </span>
                                </td>
                                <td className="px-2 py-2 text-right font-mono-id text-slate-400">
                                  {row.attempts}
                                </td>
                                <td className="px-2 py-2 text-right">
                                  {needsReconcile ? (
                                    <button
                                      onClick={() => void handleReconcile(row)}
                                      disabled={actionBusy}
                                      className="rounded border border-orange-500/40 bg-orange-500/15 px-2 py-0.5 text-[10px] font-semibold text-orange-300 transition hover:bg-orange-500/25 disabled:opacity-50"
                                    >
                                      Reconcile
                                    </button>
                                  ) : (
                                    <span className="text-[10px] text-slate-600">—</span>
                                  )}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
              </div>
            </>
          )}
        </div>
      </div>

      {voiceOpen && detail && (
        <VoiceModal
          conversationId={detail.conversation.id}
          awb={detail.conversation.awb}
          initialLang={detail.conversation.lang}
          onClose={() => setVoiceOpen(false)}
          onTurnComplete={() => {
            void fetchDetail(detail.conversation.id);
            void fetchMetricsAndList();
          }}
        />
      )}
    </div>
  );
}

function KpiCard({
  label,
  value,
  sub,
  accent = 'neutral',
}: {
  label: string;
  value: string;
  sub: string;
  accent?: 'green' | 'amber' | 'rose' | 'sky' | 'neutral';
}) {
  const valueColor =
    accent === 'green'
      ? 'text-[#a9e34b]'
      : accent === 'amber'
        ? 'text-amber-300'
        : accent === 'rose'
          ? 'text-rose-300'
          : accent === 'sky'
            ? 'text-sky-300'
            : 'text-white';
  return (
    <div className="rounded-xl border border-[#1f2937] bg-[#121821] px-3.5 py-2.5">
      <div className="text-[10px] font-medium uppercase tracking-wider text-slate-400">{label}</div>
      <div className={`mt-1 font-mono-id text-xl font-bold tracking-tight ${valueColor}`}>
        {value}
      </div>
      <div className="mt-0.5 truncate text-[10px] text-slate-500">{sub}</div>
    </div>
  );
}

function FilterSelect({
  value,
  onChange,
  placeholder,
  options,
}: {
  value: string;
  onChange: (v: string) => void;
  placeholder: string;
  options: string[];
}) {
  return (
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 text-xs text-slate-200 focus:border-[#86bc25] focus:outline-none"
    >
      <option value="">{placeholder}</option>
      {options.map((opt) => (
        <option key={opt} value={opt}>
          {opt}
        </option>
      ))}
    </select>
  );
}
