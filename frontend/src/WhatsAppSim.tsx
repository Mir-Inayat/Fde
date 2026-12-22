import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import type { AwbListItem, ChatMessage, TurnResponse } from './types';

const REASON_CODES = [
  'CUSTOMER_NOT_REACHABLE',
  'ADDRESS_ISSUE',
  'FUTURE_DELIVERY_REQUESTED',
  'CUSTOMER_REFUSED',
  'COD_NOT_READY',
];

const LANGUAGES = [
  { code: 'en', label: 'English' },
  { code: 'hinglish', label: 'Hinglish' },
  { code: 'hi', label: 'Hindi (Devanagari)' },
  { code: 'ta', label: 'Tamil' },
];

const QUICK_REPLIES = [
  'Yes, correct',
  'Tomorrow evening',
  'Parso subah',
  'Pay online',
  'STOP',
];

interface PiiInspectionEntry {
  raw: string;
  masked: string;
  lang: string;
  script: string;
  state: string;
  intent?: string;
  actionTaken?: string | null;
  writeStatus?: string | null;
  ts: string;
}

export function WhatsAppSim() {
  const [awbs, setAwbs] = useState<AwbListItem[]>([]);
  const [selectedAwb, setSelectedAwb] = useState('');
  const [reasonCode, setReasonCode] = useState('ADDRESS_ISSUE');
  const [language, setLanguage] = useState('hinglish');
  const [customerName, setCustomerName] = useState('Aarav Sharma');

  const [conversationId, setConversationId] = useState<string | null>(null);
  const [activeAwb, setActiveAwb] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [inputText, setInputText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [activeState, setActiveState] = useState('—');
  const [activeLang, setActiveLang] = useState('—');
  const [activeScript, setActiveScript] = useState('—');
  const [activeWriteStatus, setActiveWriteStatus] = useState<string | null>(null);
  const [activeAction, setActiveAction] = useState<string | null>(null);
  const [inspections, setInspections] = useState<PiiInspectionEntry[]>([]);

  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api
      .listAwbs()
      .then((res) => {
        const items = res.items ?? [];
        setAwbs(items);
        if (items.length > 0) setSelectedAwb(items[0].awb);
      })
      .catch(() => {
        // user can still create sandbox NDR
      });
  }, []);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const resetInspector = (lang = '—') => {
    setInspections([]);
    setActiveState('AWAITING_REPLY');
    setActiveLang(lang);
    setActiveScript('latin');
    setActiveWriteStatus(null);
    setActiveAction(null);
  };

  const handleCreateSandbox = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.createSandboxNdr({
        reason_code: reasonCode,
        language,
        customer_name: customerName.trim() || 'Demo Customer',
      });
      setConversationId(res.conversation_id);
      setActiveAwb(res.awb);
      setMessages(res.messages ?? []);
      resetInspector(language);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create sandbox NDR');
    } finally {
      setBusy(false);
    }
  };

  const handleStartExistingAwb = async () => {
    if (!selectedAwb) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.startChatByAwb(selectedAwb);
      setConversationId(res.conversation_id);
      setActiveAwb(selectedAwb);
      setMessages(res.messages ?? []);
      const found = awbs.find((a) => a.awb === selectedAwb);
      resetInspector(found?.language || 'en');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to start conversation');
    } finally {
      setBusy(false);
    }
  };

  const sendText = async (text: string) => {
    const trimmed = text.trim();
    if (!conversationId || !trimmed) return;
    setBusy(true);
    setError(null);
    setInputText('');

    try {
      const res: TurnResponse = await api.sendChatMessage(conversationId, trimmed);
      setMessages(res.messages ?? []);
      setActiveState(res.state || '—');
      setActiveLang(res.lang || '—');
      setActiveScript(res.script || '—');
      setActiveAction(res.action_taken ?? null);
      setActiveWriteStatus(res.write_status ?? null);

      const latestInbound = [...(res.messages ?? [])]
        .reverse()
        .find((m) => m.role === 'customer' || m.direction === 'inbound');

      const masked =
        res.masked_text ??
        latestInbound?.masked_text ??
        redactPreview(trimmed);

      setInspections((prev) => [
        {
          raw: trimmed,
          masked,
          lang: res.lang,
          script: res.script,
          state: res.state,
          intent: res.nlu?.intent,
          actionTaken: res.action_taken,
          writeStatus: res.write_status,
          ts: new Date().toLocaleTimeString(),
        },
        ...prev,
      ]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send message');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-3 p-3 sm:gap-4 sm:p-4 lg:h-full lg:overflow-hidden">
      {/* Top Session Launcher */}
      <div className="grid grid-cols-1 gap-3 rounded-xl border border-[#1f2937] bg-[#121821] p-3.5 lg:grid-cols-12">
        <div className="flex flex-wrap items-end gap-2 lg:col-span-7">
          <div className="flex flex-col gap-1">
            <label className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Reason Code
            </label>
            <select
              value={reasonCode}
              onChange={(e) => setReasonCode(e.target.value)}
              className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 text-xs text-slate-100 focus:border-[#86bc25] focus:outline-none"
            >
              {REASON_CODES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <label className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Language
            </label>
            <select
              value={language}
              onChange={(e) => setLanguage(e.target.value)}
              className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 text-xs text-slate-100 focus:border-[#86bc25] focus:outline-none"
            >
              {LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <label className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Customer Name
            </label>
            <input
              type="text"
              value={customerName}
              onChange={(e) => setCustomerName(e.target.value)}
              className="w-36 rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 text-xs text-slate-100 focus:border-[#86bc25] focus:outline-none"
            />
          </div>
          <button
            onClick={() => void handleCreateSandbox()}
            disabled={busy}
            className="rounded-lg bg-[#86bc25] px-4 py-1.5 text-xs font-semibold text-[#0b0f14] transition hover:bg-[#76a61f] disabled:opacity-50"
          >
            + New Sandbox NDR
          </button>
        </div>

        <div className="flex flex-wrap items-end gap-2 border-t border-[#1f2937] pt-3 lg:col-span-5 lg:border-l lg:border-t-0 lg:pl-4 lg:pt-0">
          <div className="flex min-w-[160px] flex-1 flex-col gap-1">
            <label className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
              Or Open Existing AWB
            </label>
            <select
              value={selectedAwb}
              onChange={(e) => setSelectedAwb(e.target.value)}
              className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-2.5 py-1.5 font-mono-id text-xs text-slate-100 focus:border-[#86bc25] focus:outline-none"
            >
              {awbs.length === 0 && <option value="">No AWBs loaded</option>}
              {awbs.map((a) => (
                <option key={a.awb} value={a.awb}>
                  {a.awb} {a.brand ? `· ${a.brand}` : ''} {a.reason_code ? `(${a.reason_code})` : ''}
                </option>
              ))}
            </select>
          </div>
          <button
            onClick={() => void handleStartExistingAwb()}
            disabled={busy || !selectedAwb}
            className="rounded-lg border border-[#1f2937] bg-[#17202c] px-3.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-[#86bc25] disabled:opacity-50"
          >
            Load AWB
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Side-by-side Chat + PII Firewall Inspector */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-12">
        {/* WhatsApp Chat Panel */}
        <div className="flex h-[480px] flex-col overflow-hidden rounded-xl border border-[#1f2937] bg-[#121821] lg:col-span-7 lg:h-auto lg:min-h-0">
          <div className="flex items-center justify-between border-b border-[#1f2937] bg-[#0b0f14] px-4 py-2.5">
            <div className="flex items-center gap-2.5">
              <div className="flex h-8 w-8 items-center justify-center rounded-full bg-[#86bc25]/20 text-xs font-bold text-[#a9e34b]">
                D
              </div>
              <div>
                <div className="text-xs font-semibold text-white">Dellivery NDR Assistant</div>
                <div className="font-mono-id text-[10px] text-slate-400">
                  {activeAwb ? `AWB ${activeAwb} · ${conversationId?.slice(0, 10)}` : 'No active session'}
                </div>
              </div>
            </div>
            <div className="flex items-center gap-1.5">
              <span className="h-2 w-2 rounded-full bg-[#86bc25]" />
              <span className="text-[10px] text-slate-400">WhatsApp Sandbox</span>
            </div>
          </div>

          {/* Messages */}
          <div className="min-h-0 flex-1 space-y-2.5 overflow-y-auto bg-[#0b0f14]/80 p-4">
            {!conversationId && (
              <div className="flex h-full flex-col items-center justify-center text-center text-xs text-slate-500">
                <p>Click <strong className="text-[#a9e34b]">+ New Sandbox NDR</strong> above to start a simulated WhatsApp rescue thread.</p>
              </div>
            )}
            {messages.map((m, idx) => {
              const isCustomer = m.role === 'customer' || m.direction === 'inbound';
              return (
                <div
                  key={m.id ?? idx}
                  className={`flex ${isCustomer ? 'justify-end' : 'justify-start'}`}
                >
                  <div
                    className={`max-w-[78%] rounded-2xl px-3.5 py-2 text-xs leading-relaxed shadow ${
                      isCustomer
                        ? 'rounded-tr-sm border border-[#86bc25]/40 bg-[#1e3514] text-emerald-50'
                        : 'rounded-tl-sm border border-[#1f2937] bg-[#17202c] text-slate-100'
                    }`}
                  >
                    <div className="whitespace-pre-wrap break-words">{m.text}</div>
                    <div className="mt-1 flex items-center justify-end gap-1.5 font-mono-id text-[9px] text-slate-400">
                      {m.lang && <span>{m.lang}</span>}
                      <span>{isCustomer ? '✓✓' : 'bot'}</span>
                    </div>
                  </div>
                </div>
              );
            })}
            <div ref={endRef} />
          </div>

          {/* Quick-reply chips */}
          <div className="flex flex-wrap gap-1.5 border-t border-[#1f2937] bg-[#121821] px-3 pt-2.5">
            {QUICK_REPLIES.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={!conversationId || busy}
                onClick={() => void sendText(chip)}
                className="rounded-full border border-[#1f2937] bg-[#0b0f14] px-3 py-1 text-[11px] text-slate-300 transition hover:border-[#86bc25] hover:text-[#a9e34b] disabled:opacity-40"
              >
                {chip}
              </button>
            ))}
          </div>

          {/* Composer */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void sendText(inputText);
            }}
            className="flex items-center gap-2 bg-[#121821] p-3"
          >
            <input
              type="text"
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              disabled={!conversationId || busy}
              placeholder={
                conversationId
                  ? 'Type customer reply (try including a phone number 9876543210 or PIN 560038)...'
                  : 'Create or load a conversation first'
              }
              className="flex-1 rounded-full border border-[#1f2937] bg-[#0b0f14] px-4 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-[#86bc25] focus:outline-none disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={!conversationId || busy || !inputText.trim()}
              className="rounded-full bg-[#86bc25] px-5 py-2 text-xs font-semibold text-[#0b0f14] transition hover:bg-[#76a61f] disabled:opacity-40"
            >
              {busy ? '...' : 'Send'}
            </button>
          </form>
        </div>

        {/* PII Firewall Inspector */}
        <div className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-[#1f2937] bg-[#121821] lg:col-span-5">
          <div className="flex items-center justify-between border-b border-[#1f2937] bg-[#0b0f14] px-4 py-2.5">
            <div>
              <h3 className="text-xs font-semibold text-white">PII Firewall Inspector</h3>
              <p className="text-[10px] text-slate-400">
                Live comparison: raw customer input vs. masked LLM tokens
              </p>
            </div>
            <span className="shrink-0 whitespace-nowrap rounded border border-[#86bc25]/40 bg-[#86bc25]/15 px-2 py-0.5 font-mono-id text-[10px] font-semibold text-[#a9e34b]">
              ZERO-PII
            </span>
          </div>

          {/* Active telemetry badges */}
          <div className="grid grid-cols-2 gap-2 border-b border-[#1f2937] bg-[#0b0f14]/50 p-3 sm:grid-cols-4">
            <Badge label="State" value={activeState} />
            <Badge label="Lang" value={activeLang} />
            <Badge label="Script" value={activeScript} />
            <Badge label="Write" value={activeWriteStatus || activeAction || 'none'} accent={Boolean(activeWriteStatus)} />
          </div>

          {/* Inspection cards */}
          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
            {inspections.length === 0 && (
              <div className="flex h-48 flex-col items-center justify-center rounded-lg border border-dashed border-[#1f2937] p-4 text-center text-xs text-slate-500">
                <p>Send a message in the WhatsApp panel to inspect redaction.</p>
                <p className="mt-1 text-[11px] text-slate-600">
                  Try pasting a phone number, PIN code, email, or landmark.
                </p>
              </div>
            )}
            {inspections.map((entry, idx) => (
              <div
                key={idx}
                className="space-y-2 rounded-lg border border-[#1f2937] bg-[#0b0f14] p-3 text-xs"
              >
                <div className="flex items-center justify-between text-[10px] text-slate-500">
                  <span className="font-mono-id">
                    {entry.lang}/{entry.script}
                    {entry.intent ? ` · intent: ${entry.intent}` : ''}
                  </span>
                  <span className="font-mono-id">{entry.ts}</span>
                </div>
                <div>
                  <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider text-rose-400">
                    Raw Customer Text
                  </div>
                  <div className="rounded border border-rose-500/20 bg-rose-500/5 px-2.5 py-1.5 font-mono-id text-[11px] text-slate-200 break-words">
                    {entry.raw}
                  </div>
                </div>
                <div>
                  <div className="mb-0.5 text-[10px] font-semibold uppercase tracking-wider text-[#a9e34b]">
                    Masked Text Seen by LLM
                  </div>
                  <div className="rounded border border-[#86bc25]/25 bg-[#86bc25]/5 px-2.5 py-1.5 font-mono-id text-[11px] text-emerald-100 break-words">
                    {entry.masked}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

function Badge({
  label,
  value,
  accent = false,
}: {
  label: string;
  value: string;
  accent?: boolean;
}) {
  return (
    <div className="rounded-lg border border-[#1f2937] bg-[#121821] px-2.5 py-1.5">
      <div className="text-[9px] uppercase tracking-wider text-slate-500">{label}</div>
      <div
        className={`mt-0.5 truncate font-mono-id text-[11px] font-semibold ${
          accent ? 'text-[#a9e34b]' : 'text-slate-200'
        }`}
      >
        {value}
      </div>
    </div>
  );
}

/** Lightweight client fallback only if backend does not return masked_text in turn payload. */
function redactPreview(text: string): string {
  return text
    .replace(/\b[6-9]\d{9}\b/g, '[PHONE]')
    .replace(/\b\d{6}\b/g, '[PINCODE]')
    .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, '[EMAIL]');
}
