"use client";

import React from "react";
import {
  CrmReport,
  DashboardOverview,
  fmtUzs,
  SalesQualityCall,
  SalesQualityPayload,
  Stat,
  WeakStage,
} from "@/components/AnalyticsCrmReport";

function parseDurationSec(raw?: string): number | null {
  if (!raw) return null;
  const fields = raw.split(":");
  if (fields.some((p) => !/^\d+$/.test(p.trim()))) return null;
  const parts = fields.map((p) => Number(p));
  if (parts.some((n, i) => !Number.isFinite(n) || (i > 0 && n >= 60))) return null;
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  return null;
}

function fmtAvgDuration(calls: SalesQualityCall[]): string {
  const secs = calls
    .map((c) => parseDurationSec(c.duration))
    .filter((v): v is number => v !== null && v > 0);
  if (secs.length === 0) return "—";
  const avg = Math.round(secs.reduce((a, b) => a + b, 0) / secs.length);
  return `${Math.floor(avg / 60)}:${String(avg % 60).padStart(2, "0")}`;
}

function groupCallsByDate(calls: SalesQualityCall[]) {
  const byDay = new Map<string, { total: number; scoreSum: number; scored: number }>();
  for (const call of calls) {
    const raw = (call.analyzed_at ?? "").slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw)) continue;
    const prev = byDay.get(raw) ?? { total: 0, scoreSum: 0, scored: 0 };
    prev.total += 1;
    if (typeof call.score === "number") {
      prev.scoreSum += call.score;
      prev.scored += 1;
    }
    byDay.set(raw, prev);
  }
  return Array.from(byDay.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .slice(-10)
    .map(([date, info]) => ({
      date,
      total: info.total,
      avgScore: info.scored > 0 ? Math.round(info.scoreSum / info.scored) : 0,
    }));
}

export function RealQualityTrendCard({ calls, loading }: { calls: SalesQualityCall[]; loading: boolean }) {
  const points = groupCallsByDate(calls);
  const w = 600;
  const h = 180;
  const polyline =
    points.length >= 2
      ? points
          .map((p, idx) => {
            const x = Math.round((idx / (points.length - 1)) * (w - 40) + 20);
            const y = Math.round(h - 20 - (Math.min(100, Math.max(0, p.avgScore)) / 100) * (h - 40));
            return `${x},${y}`;
          })
          .join(" ")
      : "";

  return (
    <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-text">Real suhbat sifati dinamikasi</h3>
        <span className="text-[10px] font-semibold text-text-muted">Manba: call_analyses ({calls.length} ta yozuv)</span>
      </div>
      {loading ? (
        <div className="mt-4 h-44 flex items-center justify-center text-xs text-text-muted">Yuklanmoqda...</div>
      ) : points.length < 2 ? (
        <div className="mt-4 rounded-2xl border border-dashed border-border p-8 text-center text-xs text-text-muted">
          Trend grafigi uchun kamida 2 ta turli kundagi real tahlil qilingan qo&apos;ng&apos;iroq kerak.
        </div>
      ) : (
        <div className="mt-4 space-y-2">
          <div className="relative h-48 w-full bg-bg rounded-2xl border border-border overflow-hidden p-4">
            <svg className="h-full w-full" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
              <line x1="0" y1="45" x2={w} y2="45" stroke="currentColor" strokeOpacity="0.08" strokeWidth="1" />
              <line x1="0" y1="90" x2={w} y2="90" stroke="currentColor" strokeOpacity="0.08" strokeWidth="1" />
              <line x1="0" y1="135" x2={w} y2="135" stroke="currentColor" strokeOpacity="0.08" strokeWidth="1" />
              <polyline fill="none" stroke="var(--brand)" strokeWidth="3" points={polyline} />
            </svg>
          </div>
          <div className="flex justify-between text-[10px] text-text-muted px-2">
            {points.map((p) => (
              <span key={p.date}>
                {p.date.slice(5)}: <strong>{p.avgScore}%</strong>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function CustomerAnalysisTab({
  crmReport,
  overview,
  weakStages,
  weakStagesLoading,
}: {
  crmReport: CrmReport | null;
  overview: DashboardOverview | null;
  weakStages: WeakStage[];
  weakStagesLoading: boolean;
}) {
  const m = crmReport?.available ? crmReport.metrics : undefined;
  const dealTotal = m ? fmtUzs(m.won_amount) : overview?.pipeline.available ? fmtUzs(overview.pipeline.pipeline_value ?? 0) : "Manba ulanmagan";
  const dealCount = m ? `${m.won_count} ta yutilgan` : overview?.pipeline.available ? `${overview.pipeline.leads_total ?? 0} ta faol` : "—";
  const avgDeal = m ? fmtUzs(m.avg_won_deal) : overview?.pipeline.available ? fmtUzs(overview.pipeline.avg_deal_value ?? 0) : "—";
  const maxStageCount = Math.max(1, ...weakStages.map((s) => s.count));

  return (
    <div className="space-y-6">
      <div className="grid md:grid-cols-3 gap-4">
        {[
          { label: "Real bitim summasi", value: dealTotal },
          { label: "Bitimlar soni", value: dealCount },
          { label: "Oʻrtacha bitim qiymati", value: avgDeal },
        ].map((c, i) => (
          <div key={i} className="rounded-3xl border border-border bg-bg-card p-4 text-center">
            <div className="text-[10px] font-bold text-text-muted uppercase tracking-wider">{c.label}</div>
            <div className="text-base font-bold text-text mt-1.5">{c.value}</div>
          </div>
        ))}
      </div>

      <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm">
        <h3 className="text-sm font-bold text-text">Real zaif bosqichlar chastotasi (Sales Playbook)</h3>
        {weakStagesLoading ? (
          <p className="mt-4 text-xs text-text-muted">Yuklanmoqda...</p>
        ) : weakStages.length === 0 ? (
          <div className="mt-4 rounded-2xl border border-dashed border-border p-6 text-center text-xs text-text-muted">
            Baholangan qo&apos;ng&apos;iroqlardan zaif bosqich ma&apos;lumotlari hali shakllanmagan.
          </div>
        ) : (
          <div className="mt-4 space-y-3.5">
            {weakStages.map((stage) => {
              const widthPct = Math.round((stage.count / maxStageCount) * 100);
              return (
                <div key={stage.stage_key} className="space-y-1">
                  <div className="flex justify-between text-xs font-semibold">
                    <span className="text-text">{stage.label}</span>
                    <span className="text-text-muted">{stage.count} ta suhbatda ({stage.rate}%)</span>
                  </div>
                  <div className="h-3 w-full bg-bg rounded-full overflow-hidden flex">
                    <div className="h-full bg-brand rounded-full" style={{ width: `${widthPct}%` }}></div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

export function ActivityAnalysisTab({
  salesQuality,
  crmReport,
  loading,
}: {
  salesQuality: SalesQualityPayload | null;
  crmReport: CrmReport | null;
  loading: boolean;
}) {
  const calls = salesQuality?.calls ?? [];
  const daily = groupCallsByDate(calls);
  const maxDayCalls = Math.max(1, ...daily.map((d) => d.total));
  const m = crmReport?.available ? crmReport.metrics : undefined;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {[
          { label: "Tahlil qilingan suhbat", value: loading ? "..." : `${salesQuality?.overview?.total_calls ?? 0}` },
          { label: "Oʻrtacha sifat balli", value: salesQuality?.overview?.total_calls ? `${salesQuality.overview.average_score}%` : "—" },
          { label: "Oʻrtacha davomiylik", value: fmtAvgDuration(calls) },
          { label: "Faol menejerlar", value: loading ? "..." : `${salesQuality?.managers?.length ?? 0}` },
          { label: "CRM kiruvchi qoʻngʻiroq", value: m ? `${m.incoming_calls}` : "—" },
        ].map((item, i) => (
          <div key={i} className="rounded-3xl border border-border bg-bg-card p-3 text-center">
            <div className="text-[9px] font-bold text-text-muted uppercase tracking-wider">{item.label}</div>
            <div className="text-sm font-bold text-text mt-1">{item.value}</div>
          </div>
        ))}
      </div>

      <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm">
        <h3 className="text-sm font-bold text-text">Kunlik tahlil qilingan qo&apos;ng&apos;iroqlar faolligi</h3>
        {daily.length === 0 ? (
          <div className="mt-4 rounded-2xl border border-dashed border-border p-8 text-center text-xs text-text-muted">
            Kunlik qo&apos;ng&apos;iroqlar faolligi bo&apos;yicha real yozuvlar topilmadi.
          </div>
        ) : (
          <div className="mt-4 flex items-end gap-3 h-40 rounded-2xl border border-border bg-bg p-4">
            {daily.map((d) => (
              <div key={d.date} className="flex-1 flex flex-col items-center gap-1 h-full justify-end">
                <span className="text-[10px] font-bold text-text">{d.total}</span>
                <div
                  className="w-full max-w-10 rounded-t-lg bg-brand transition-all"
                  style={{ height: `${Math.max(12, Math.round((d.total / maxDayCalls) * 100))}%` }}
                />
                <span className="text-[9px] text-text-muted">{d.date.slice(5)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export function LeadsAnalysisTab({
  crmReport,
  crmReportError,
  salesQuality,
}: {
  crmReport: CrmReport | null;
  crmReportError: boolean;
  salesQuality: SalesQualityPayload | null;
}) {
  const m = crmReport?.available ? crmReport.metrics : undefined;
  const d = crmReport?.deltas;
  const calls = salesQuality?.calls ?? [];
  let poor = 0;
  let avg = 0;
  let good = 0;
  for (const c of calls) {
    const cat = (c.category ?? "").toLowerCase();
    if (cat === "excellent" || cat === "good" || (typeof c.score === "number" && c.score >= 80)) good += 1;
    else if (cat === "average" || (typeof c.score === "number" && c.score >= 60)) avg += 1;
    else poor += 1;
  }
  const totalCalls = calls.length;
  const pct = (n: number) => (totalCalls > 0 ? Math.round((n / totalCalls) * 100) : 0);

  return (
    <div className="space-y-6">
      {!m && (
        <div className="rounded-3xl border border-dashed border-border p-6 text-center text-xs text-text-muted">
          {crmReportError ? "AmoCRM hisobotiga ulanib boʻlmadi." : "AmoCRM jonli lidlar statistikasi mavjud emas."}
        </div>
      )}
      {m && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <Stat label="Yangi bitimlar" value={`${m.new_leads} ta`} deltas={d} deltaKey="new_leads" />
          <Stat label="Yutilgan (Won)" value={`${m.won_count} ta`} deltas={d} deltaKey="won_count" />
          <Stat label="Yoʻqotilgan (Lost)" value={`${m.lost_count} ta`} deltas={d} deltaKey="lost_count" />
          <Stat label="Faol bitimlar" value={`${m.active_count} ta`} />
        </div>
      )}

      <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm space-y-4">
        <h3 className="text-sm font-bold text-text">Real suhbatlar sifati taqsimoti</h3>
        {totalCalls === 0 ? (
          <div className="rounded-2xl border border-dashed border-border p-6 text-center text-xs text-text-muted">
            Baholangan qo&apos;ng&apos;iroqlar hali mavjud emas.
          </div>
        ) : (
          <>
            <div className="flex h-5 w-full rounded-full overflow-hidden bg-bg border border-border">
              {poor > 0 && (
                <div className="bg-rose-500 h-full flex items-center justify-center text-[9px] font-bold text-white" style={{ width: `${pct(poor)}%` }}>
                  Past ({pct(poor)}%)
                </div>
              )}
              {avg > 0 && (
                <div className="bg-amber-500 h-full flex items-center justify-center text-[9px] font-bold text-white" style={{ width: `${pct(avg)}%` }}>
                  O&apos;rtacha ({pct(avg)}%)
                </div>
              )}
              {good > 0 && (
                <div className="bg-emerald-500 h-full flex items-center justify-center text-[9px] font-bold text-white" style={{ width: `${pct(good)}%` }}>
                  Yaxshi ({pct(good)}%)
                </div>
              )}
            </div>
            <div className="grid grid-cols-3 text-center text-[10px] text-text-muted mt-2">
              <div>Past: {poor} ta</div>
              <div>O&apos;rtacha: {avg} ta</div>
              <div>Yaxshi: {good} ta</div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
