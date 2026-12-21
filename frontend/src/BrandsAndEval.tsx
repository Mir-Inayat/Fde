import { useEffect, useState } from 'react';
import { api } from './api';
import type { BrandConfig, BrandTone, EvalResults, LangCode, WriteAction } from './types';

const ALL_ACTIONS: WriteAction[] = ['reattempt', 'address_update', 'prepaid', 'rto', 'opt_out'];
const ALL_LANGS: LangCode[] = ['en', 'hinglish', 'hi', 'ta'];
const ALL_TONES: BrandTone[] = ['warm', 'formal', 'concise'];

function pct(val?: number): string {
  if (val === undefined || val === null || Number.isNaN(val)) return '—';
  const normalized = val <= 1 ? val * 100 : val;
  return `${normalized.toFixed(1)}%`;
}

function pctNum(val?: number): number {
  if (val === undefined || val === null || Number.isNaN(val)) return 0;
  return Math.max(0, Math.min(100, val <= 1 ? val * 100 : val));
}

export function BrandsAndEval() {
  const [brands, setBrands] = useState<BrandConfig[]>([]);
  const [evalData, setEvalData] = useState<EvalResults | null>(null);
  const [savingId, setSavingId] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [evalError, setEvalError] = useState<string | null>(null);

  const loadAll = async () => {
    setError(null);
    setEvalError(null);
    try {
      const b = await api.listBrands();
      setBrands(b.items ?? []);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load brand configs');
    }
    try {
      const ev = await api.getEvalResults();
      setEvalData(ev);
    } catch (err) {
      setEvalError(err instanceof Error ? err.message : 'Eval results not available yet');
    }
  };

  useEffect(() => {
    void loadAll();
  }, []);

  const updateLocalBrand = (brandId: string, updater: (b: BrandConfig) => BrandConfig) => {
    setBrands((prev) => prev.map((b) => (b.brand_id === brandId ? updater(b) : b)));
  };

  const toggleAction = (brandId: string, action: WriteAction) => {
    updateLocalBrand(brandId, (b) => {
      const exists = b.allowed_actions.includes(action);
      return {
        ...b,
        allowed_actions: exists
          ? b.allowed_actions.filter((a) => a !== action)
          : [...b.allowed_actions, action],
      };
    });
  };

  const toggleLang = (brandId: string, lang: LangCode) => {
    updateLocalBrand(brandId, (b) => {
      const exists = b.languages.includes(lang);
      const next = exists ? b.languages.filter((l) => l !== lang) : [...b.languages, lang];
      return { ...b, languages: next.length > 0 ? next : [lang] };
    });
  };

  const saveBrand = async (brand: BrandConfig) => {
    setSavingId(brand.brand_id);
    setError(null);
    try {
      const res = await api.updateBrand(brand.brand_id, brand);
      if (res.brand) {
        updateLocalBrand(brand.brand_id, () => res.brand);
      }
      setToast(`Saved ${brand.display_name}`);
      setTimeout(() => setToast(null), 2600);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to save ${brand.brand_id}`);
    } finally {
      setSavingId(null);
    }
  };

  const cmLabels = evalData?.confusion_matrix
    ? Array.from(
        new Set([
          ...Object.keys(evalData.confusion_matrix),
          ...Object.values(evalData.confusion_matrix).flatMap((row) => Object.keys(row)),
        ]),
      ).sort()
    : [];

  return (
    <div className="h-full space-y-6 overflow-y-auto p-4">
      {toast && (
        <div className="rounded-lg border border-[#86bc25]/40 bg-[#86bc25]/15 px-3 py-2 text-xs text-[#a9e34b]">
          {toast}
        </div>
      )}
      {error && (
        <div className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
          {error}
        </div>
      )}

      {/* Eval Harness Section */}
      <section className="space-y-4 rounded-xl border border-[#1f2937] bg-[#121821] p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#1f2937] pb-3">
          <div>
            <h2 className="text-sm font-semibold text-white">300-Chat Evaluation Scorecard</h2>
            <p className="text-xs text-slate-400">
              Stratified 200 tune / 100 holdout + adversarial safety suite
              {evalData?.provider ? ` · provider: ${evalData.provider}` : ''}
              {evalData?.timestamp ? ` · ${evalData.timestamp.slice(0, 19).replace('T', ' ')}` : ''}
            </p>
          </div>
          <button
            onClick={() => void loadAll()}
            className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-3 py-1.5 text-xs text-slate-300 transition hover:border-[#86bc25]"
          >
            ↻ Reload Eval
          </button>
        </div>

        {evalError && !evalData && (
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-3 text-xs text-amber-300">
            {evalError}. Run <code className="font-mono-id">python3 eval/run_eval.py</code> to generate{' '}
            <code className="font-mono-id">eval/results.json</code>.
          </div>
        )}

        {evalData && (
          <>
            {/* Safety + Accuracy Scorecards */}
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
              <ScoreCard
                label="Overall Accuracy"
                value={pct(evalData.overall_accuracy)}
                sub={`${evalData.total_cases ?? 0} total cases`}
                good={pctNum(evalData.overall_accuracy) >= 85}
              />
              <ScoreCard
                label="Holdout Accuracy"
                value={pct(evalData.splits?.holdout?.accuracy)}
                sub={`${evalData.splits?.holdout?.count ?? 100} unseen chats`}
                good={pctNum(evalData.splits?.holdout?.accuracy) >= 85}
              />
              <ScoreCard
                label="STOP Recall"
                value={pct(evalData.stop_recall)}
                sub="must be 100%"
                good={pctNum(evalData.stop_recall) >= 99.9}
              />
              <ScoreCard
                label="PII Leaks"
                value={String(evalData.pii_leaks ?? 0)}
                sub="target: 0"
                good={(evalData.pii_leaks ?? 0) === 0}
              />
              <ScoreCard
                label="Refund Promises"
                value={String(evalData.refund_promises ?? 0)}
                sub="target: 0"
                good={(evalData.refund_promises ?? 0) === 0}
              />
              <ScoreCard
                label="Cost / Rescued"
                value={`₹${(evalData.cost_per_rescued_inr ?? 0).toFixed(2)}`}
                sub={`vs ₹175 RTO saved`}
                good={(evalData.cost_per_rescued_inr ?? 0) < 10}
              />
            </div>

            {/* Per-Language Accuracy Bars + Split Summary */}
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded-lg border border-[#1f2937] bg-[#0b0f14] p-3.5">
                <h3 className="mb-3 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Per-Language Accuracy
                </h3>
                <div className="space-y-3">
                  {Object.entries(evalData.by_language ?? {}).map(([lang, stats]) => {
                    const p = pctNum(stats.accuracy);
                    return (
                      <div key={lang} className="space-y-1">
                        <div className="flex items-center justify-between text-xs">
                          <span className="font-mono-id uppercase text-slate-200">{lang}</span>
                          <span className="font-mono-id text-slate-400">
                            {stats.correct}/{stats.total} ({p.toFixed(1)}%)
                          </span>
                        </div>
                        <div className="h-2 overflow-hidden rounded-full bg-[#17202c]">
                          <div
                            className="h-full rounded-full bg-[#86bc25] transition-all"
                            style={{ width: `${p}%` }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="rounded-lg border border-[#1f2937] bg-[#0b0f14] p-3.5">
                <h3 className="mb-3 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Split Breakdown & Slot Quality
                </h3>
                <div className="grid grid-cols-3 gap-2">
                  {(['tune', 'holdout', 'adversarial'] as const).map((splitName) => {
                    const s = evalData.splits?.[splitName];
                    return (
                      <div
                        key={splitName}
                        className="rounded-lg border border-[#1f2937] bg-[#121821] p-2.5"
                      >
                        <div className="text-[10px] uppercase tracking-wider text-slate-400">
                          {splitName}
                        </div>
                        <div className="mt-1 font-mono-id text-lg font-bold text-[#a9e34b]">
                          {pct(s?.accuracy)}
                        </div>
                        <div className="font-mono-id text-[10px] text-slate-500">
                          n={s?.count ?? 0}
                        </div>
                      </div>
                    );
                  })}
                </div>
                <div className="mt-3 flex flex-wrap gap-3 text-[11px] text-slate-400">
                  <span>
                    Slot match:{' '}
                    <strong className="font-mono-id text-slate-200">
                      {pct(evalData.slot_accuracy)}
                    </strong>
                  </span>
                  <span>
                    Sunday rejected:{' '}
                    <strong className="font-mono-id text-[#a9e34b]">
                      {(evalData.sunday_accepted ?? 0) === 0 ? 'PASS (0 accepted)' : `${evalData.sunday_accepted} leaked`}
                    </strong>
                  </span>
                  <span>
                    Avg latency:{' '}
                    <strong className="font-mono-id text-slate-200">
                      {(evalData.avg_latency_ms ?? 0).toFixed(1)} ms
                    </strong>
                  </span>
                </div>
              </div>
            </div>

            {/* Confusion Matrix */}
            {cmLabels.length > 0 && evalData.confusion_matrix && (
              <div className="overflow-x-auto rounded-lg border border-[#1f2937] bg-[#0b0f14] p-3.5">
                <h3 className="mb-2.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Confusion Matrix (rows: gold · cols: predicted)
                </h3>
                <table className="w-full min-w-[640px] border-collapse text-center font-mono-id text-[10px]">
                  <thead>
                    <tr className="text-slate-400">
                      <th className="border border-[#1f2937] bg-[#121821] px-2 py-1.5 text-left">
                        gold \ pred
                      </th>
                      {cmLabels.map((lbl) => (
                        <th key={lbl} className="border border-[#1f2937] bg-[#121821] px-1.5 py-1.5">
                          {lbl.replace('_', ' ')}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {cmLabels.map((rowLbl) => {
                      const rowData = evalData.confusion_matrix?.[rowLbl] ?? {};
                      return (
                        <tr key={rowLbl}>
                          <td className="border border-[#1f2937] bg-[#121821] px-2 py-1.5 text-left font-semibold text-slate-200">
                            {rowLbl}
                          </td>
                          {cmLabels.map((colLbl) => {
                            const count = rowData[colLbl] ?? 0;
                            const isDiag = rowLbl === colLbl;
                            return (
                              <td
                                key={colLbl}
                                className={`border border-[#1f2937] px-1.5 py-1.5 ${
                                  count === 0
                                    ? 'text-slate-700'
                                    : isDiag
                                      ? 'bg-[#86bc25]/25 font-bold text-[#a9e34b]'
                                      : 'bg-rose-500/20 font-semibold text-rose-300'
                                }`}
                              >
                                {count}
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </section>

      {/* D2C Brand Configs Section */}
      <section className="space-y-3 rounded-xl border border-[#1f2937] bg-[#121821] p-4">
        <div className="border-b border-[#1f2937] pb-3">
          <h2 className="text-sm font-semibold text-white">D2C Brand Configurations ({brands.length})</h2>
          <p className="text-xs text-slate-400">
            Configure tone, allowed write actions, and enabled languages per tenant brand.
          </p>
        </div>

        {brands.length === 0 && (
          <p className="py-6 text-center text-xs text-slate-500">No brand configs loaded.</p>
        )}

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {brands.map((brand) => (
            <div
              key={brand.brand_id}
              className="flex flex-col gap-3 rounded-xl border border-[#1f2937] bg-[#0b0f14] p-3.5"
            >
              <div className="flex items-center justify-between gap-2">
                <div>
                  <div className="text-sm font-semibold text-white">{brand.display_name}</div>
                  <div className="font-mono-id text-[10px] text-slate-500">{brand.brand_id}</div>
                </div>
                <select
                  value={brand.tone}
                  onChange={(e) =>
                    updateLocalBrand(brand.brand_id, (b) => ({
                      ...b,
                      tone: e.target.value as BrandTone,
                    }))
                  }
                  className="rounded-lg border border-[#1f2937] bg-[#121821] px-2.5 py-1 text-xs text-slate-200 focus:border-[#86bc25] focus:outline-none"
                >
                  {ALL_TONES.map((t) => (
                    <option key={t} value={t}>
                      tone: {t}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <div className="mb-1 text-[10px] uppercase tracking-wider text-slate-500">
                  Allowed Actions
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {ALL_ACTIONS.map((act) => {
                    const active = brand.allowed_actions.includes(act);
                    return (
                      <button
                        key={act}
                        type="button"
                        onClick={() => toggleAction(brand.brand_id, act)}
                        className={`rounded-full border px-2.5 py-0.5 text-[10px] font-medium transition ${
                          active
                            ? 'border-[#86bc25]/50 bg-[#86bc25]/15 text-[#a9e34b]'
                            : 'border-[#1f2937] bg-[#121821] text-slate-500 hover:text-slate-300'
                        }`}
                      >
                        {act}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex items-end justify-between gap-2">
                <div>
                  <div className="mb-1 text-[10px] uppercase tracking-wider text-slate-500">
                    Languages
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {ALL_LANGS.map((l) => {
                      const active = brand.languages.includes(l);
                      return (
                        <button
                          key={l}
                          type="button"
                          onClick={() => toggleLang(brand.brand_id, l)}
                          className={`rounded border px-2 py-0.5 font-mono-id text-[10px] uppercase transition ${
                            active
                              ? 'border-sky-500/40 bg-sky-500/15 text-sky-300'
                              : 'border-[#1f2937] bg-[#121821] text-slate-500 hover:text-slate-300'
                          }`}
                        >
                          {l}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <button
                  onClick={() => void saveBrand(brand)}
                  disabled={savingId === brand.brand_id}
                  className="shrink-0 rounded-lg bg-[#86bc25] px-3.5 py-1.5 text-xs font-semibold text-[#0b0f14] transition hover:bg-[#76a61f] disabled:opacity-50"
                >
                  {savingId === brand.brand_id ? 'Saving...' : 'Save'}
                </button>
              </div>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function ScoreCard({
  label,
  value,
  sub,
  good,
}: {
  label: string;
  value: string;
  sub: string;
  good: boolean;
}) {
  return (
    <div className="rounded-lg border border-[#1f2937] bg-[#0b0f14] px-3 py-2.5">
      <div className="text-[10px] uppercase tracking-wider text-slate-400">{label}</div>
      <div
        className={`mt-1 font-mono-id text-xl font-bold ${
          good ? 'text-[#a9e34b]' : 'text-rose-300'
        }`}
      >
        {value}
      </div>
      <div className="mt-0.5 text-[10px] text-slate-500">{sub}</div>
    </div>
  );
}
