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
    <div className="flex min-h-screen flex-col bg-[#0b0f14] text-slate-100 lg:h-screen lg:overflow-hidden">
      {/* Top Enterprise Header */}
      <header className="sticky top-0 z-20 flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-[#1f2937] bg-[#121821] px-3.5 py-2.5 sm:px-5">
        <div className="flex items-center gap-2.5 sm:gap-3">
          {/* Logo mark */}
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-[#86bc25] font-black text-[#0b0f14] shadow-sm">
            D
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="truncate text-sm font-bold tracking-tight text-white">
                Dellivery NDR Rescue
              </h1>
              <span className="shrink-0 rounded border border-[#86bc25]/35 bg-[#86bc25]/10 px-1.5 py-0.5 font-mono-id text-[9px] font-semibold uppercase text-[#a9e34b]">
                Pilot v1
              </span>
            </div>
            <p className="text-[10px] leading-tight text-slate-400 sm:truncate">
              Multilingual AI Rescue · Zero-PII · Idempotent TMS
            </p>
          </div>
        </div>

        {/* 3-Tab Switcher */}
        <nav className="flex w-full items-center gap-1 rounded-xl border border-[#1f2937] bg-[#0b0f14] p-1 sm:w-auto">
          {TABS.map((t) => {
            const active = activeTab === t.key;
            const shortLabel = t.key === 'ops' ? 'Ops' : t.key === 'whatsapp' ? 'WhatsApp' : 'Brands & Eval';
            return (
              <button
                key={t.key}
                onClick={() => setActiveTab(t.key)}
                className={`flex-1 whitespace-nowrap rounded-lg px-2 py-1.5 text-[11px] font-medium transition sm:flex-none sm:px-3.5 sm:text-xs ${
                  active
                    ? 'bg-[#86bc25] font-semibold text-[#0b0f14] shadow-sm'
                    : 'text-slate-400 hover:bg-[#17202c] hover:text-slate-200'
                }`}
              >
                <span className="sm:hidden">{shortLabel}</span>
                <span className="hidden sm:inline">{t.label}</span>
              </button>
            );
          })}
        </nav>
      </header>

      {/* Main Content Area */}
      <main className="min-h-0 flex-1 lg:overflow-hidden">
        {activeTab === 'ops' && <OpsConsole />}
        {activeTab === 'whatsapp' && <WhatsAppSim />}
        {activeTab === 'brands' && <BrandsAndEval />}
      </main>
    </div>
  );
}
