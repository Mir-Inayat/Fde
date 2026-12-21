import { useState } from 'react';
import { BrandsAndEval } from './BrandsAndEval';
import { OpsConsole } from './OpsConsole';
import { WhatsAppSim } from './WhatsAppSim';

type TabKey = 'ops' | 'whatsapp' | 'brands';

const TABS: Array<{ key: TabKey; label: string }> = [
  { key: 'ops', label: 'Ops Control Tower' },
  { key: 'whatsapp', label: 'WhatsApp Simulator' },
  { key: 'brands', label: 'Brands & Eval' },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<TabKey>('ops');

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-[#0b0f14] text-slate-100">
      {/* Top Enterprise Header */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[#1f2937] bg-[#121821] px-5 py-2.5">
        <div className="flex items-center gap-3">
          {/* Logo mark */}
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#86bc25] font-black text-[#0b0f14] shadow-sm">
            D
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-bold tracking-tight text-white">
                Dellivery NDR Rescue
              </h1>
              <span className="rounded border border-[#86bc25]/35 bg-[#86bc25]/10 px-1.5 py-0.5 font-mono-id text-[9px] font-semibold uppercase text-[#a9e34b]">
                Pilot v1
              </span>
            </div>
            <p className="text-[10px] text-slate-400">
              Multilingual AI Rescue · Zero-PII Firewall · Idempotent TMS Ledger
            </p>
          </div>
        </div>

        {/* 3-Tab Switcher */}
        <nav className="flex items-center gap-1 rounded-xl border border-[#1f2937] bg-[#0b0f14] p-1">
          {TABS.map((t) => {
            const active = activeTab === t.key;
            return (
              <button
                key={t.key}
                onClick={() => setActiveTab(t.key)}
                className={`rounded-lg px-3.5 py-1.5 text-xs font-medium transition ${
                  active
                    ? 'bg-[#86bc25] font-semibold text-[#0b0f14] shadow-sm'
                    : 'text-slate-400 hover:bg-[#17202c] hover:text-slate-200'
                }`}
              >
                {t.label}
              </button>
            );
          })}
        </nav>
      </header>

      {/* Main Content Area */}
      <main className="min-h-0 flex-1 overflow-hidden">
        {activeTab === 'ops' && <OpsConsole />}
        {activeTab === 'whatsapp' && <WhatsAppSim />}
        {activeTab === 'brands' && <BrandsAndEval />}
      </main>
    </div>
  );
}
