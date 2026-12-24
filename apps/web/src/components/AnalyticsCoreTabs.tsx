"use client";

import React from "react";
import Link from "next/link";
import {
  DashboardOverview,
  fmtUzs,
  SalesQualityPayload,
  WeakStage,
} from "@/components/AnalyticsCrmReport";
import { RealQualityTrendCard } from "@/components/AnalyticsTabs";

export interface TrainingAdvice {
  manager_id: number;
  manager_name: string;
  advice_text: string;
  generated_at: string;
}

export function OverviewTab({
  overview,
  overviewLoading,
  salesQuality,
  salesQualityLoading,
}: {
  overview: DashboardOverview | null;
  overviewLoading: boolean;
  salesQuality: SalesQualityPayload | null;
  salesQualityLoading: boolean;
}) {
  return (
    <div className="space-y-6">
      <div className="rounded-3xl border border-border bg-bg-card p-5 shadow-sm">
        <div className="flex items-center gap-2">
          <span className="text-xs font-bold uppercase tracking-wider text-brand bg-brand-light px-2.5 py-0.5 rounded-full">
            AI INSIGHTS
          </span>
          <span className="text-xs text-text-muted">• Oisha OS Tahlili</span>
        </div>
        <h3 className="text-sm font-bold text-text mt-2">Agentlik Sotuv va Moliya Pulsi</h3>
        <p className="text-xs text-text-muted mt-1.5 leading-relaxed">
          {overviewLoading
            ? "Yuklanmoqda..."
            : overview?.finance.available || overview?.pipeline.available
              ? `Joriy oylik ${overview.finance.available ? `daromad ${fmtUzs(overview.finance.revenue ?? 0)} (sof foyda: ${fmtUzs(overview.finance.net_profit ?? 0)})` : "moliya maʼlumoti mavjud emas"}. ${
                  overview.pipeline.available
                    ? `AmoCRM da ${overview.pipeline.leads_total} ta bitim nazorat ostida, umumiy voronka qiymati ${fmtUzs(overview.pipeline.pipeline_value ?? 0)}.`
                    : "AmoCRM ulanmagan."
                } ${overview.quality.available ? `Suhbat sifati: ${overview.quality.quality_score}%.` : ""}`
              : "Maʼlumot manbalari (Hisobchi/AmoCRM) hozircha ulanmagan."}
        </p>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        {[
          {
            title: "Oylik Tushum (Kirim)",
            value: overview?.finance.available ? fmtUzs(overview.finance.revenue ?? 0) : "—",
            available: overview?.finance.available ?? false,
          },
          {
            title: "Voronka Qiymati",
            value: overview?.pipeline.available ? fmtUzs(overview.pipeline.pipeline_value ?? 0) : "—",
            available: overview?.pipeline.available ?? false,
          },
          {
            title: "Faol Bitimlar",
            value: overview?.pipeline.available ? `${overview.pipeline.leads_total} ta` : "—",
            available: overview?.pipeline.available ?? false,
          },
          {
            title: "Oʻrtacha Bitim",
            value: overview?.pipeline.available ? fmtUzs(overview.pipeline.avg_deal_value ?? 0) : "—",
            available: overview?.pipeline.available ?? false,
          },
          {
            title: "Suhbat Sifati",
            value: overview?.quality.available ? `${overview.quality.quality_score}%` : "—",
            available: overview?.quality.available ?? false,
          },
          {
            title: "Baholangan Qoʻngʻiroqlar",
            value: overview?.quality.available ? `${overview.quality.calls_total} ta` : "—",
            available: overview?.quality.available ?? false,
          },
          {
            title: "Kutilayotgan Toʻlovlar",
            value: overview?.finance.available ? `${overview.finance.outstanding_invoices} ta` : "—",
            available: overview?.finance.available ?? false,
          },
          {
            title: "Naqd Pul Holati",
            value: overview?.finance.available ? (overview.finance.cash_flow_status ?? "—") : "—",
            available: overview?.finance.available ?? false,
          },
        ].map((kpi, i) => (
          <div key={i} className="rounded-3xl border border-border bg-bg-card p-4 shadow-sm hover:border-brand/40 transition-all">
            <div className="text-[10px] font-bold text-text-muted uppercase">{kpi.title}</div>
            <div className="text-base font-extrabold text-text mt-1.5">{overviewLoading ? "..." : kpi.value}</div>
            {!kpi.available && !overviewLoading && (
              <div className="mt-1 text-[10px] font-semibold text-text-muted">manba ulanmagan</div>
            )}
          </div>
        ))}
      </div>

      <RealQualityTrendCard calls={salesQuality?.calls ?? []} loading={salesQualityLoading} />
    </div>
  );
}

export function QualityControlTab({
  weakStages,
  loading,
  error,
}: {
  weakStages: WeakStage[] | null;
  loading: boolean;
  error: boolean;
}) {
  return (
    <div className="space-y-6">
      <div className="border-b border-border pb-2">
        <h3 className="text-base font-bold text-text">Avval eng zaif mezonlardan boshlang</h3>
        <p className="text-xs text-text-muted mt-1">Playbook bo&apos;yicha aniqlangan muammolar va zaif o&apos;rinlar.</p>
      </div>

      {loading ? (
        <p className="text-text-muted text-xs">Yuklanmoqda...</p>
      ) : error ? (
        <div className="rounded-3xl border border-dashed border-border p-8 text-center text-xs text-text-muted">
          Backend ulanmagan — qayta urinib ko&apos;ring
        </div>
      ) : weakStages && weakStages.length === 0 ? (
        <div className="rounded-3xl border border-dashed border-border p-8 text-center text-xs text-text-muted">
          Ma&apos;lumot yetarli emas
        </div>
      ) : (
        <div className="grid md:grid-cols-2 gap-4">
          {(weakStages ?? []).map((item) => (
            <div key={item.stage_key} className="rounded-3xl border border-border bg-bg-card p-5 shadow-sm flex flex-col justify-between space-y-3">
              <div className="flex items-start justify-between">
                <h4 className="text-xs font-bold text-text mt-1.5">{item.label}</h4>
                <div className="text-right">
                  <div className="text-sm font-bold text-rose-500">{item.rate}%</div>
                  <div className="text-[9px] font-bold text-text-muted uppercase">Bajarilishi</div>
                </div>
              </div>
              <div className="space-y-1">
                <div className="h-1.5 w-full bg-bg rounded-full overflow-hidden">
                  <div className="h-full bg-rose-500" style={{ width: `${item.rate}%` }}></div>
                </div>
                <div className="text-[9px] text-text-muted font-semibold">
                  Jami scored qo&apos;ng&apos;iroqlardan {item.count} ta zaif holat aniqlandi.
                </div>
              </div>
              <div className="text-[10px] space-y-1 pt-2 border-t border-border/40">
                <div className="text-rose-600 dark:text-rose-400">
                  <strong>Xato:</strong> {item.weak_example}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function TrainingTab({
  trainingAdvice,
  aiRefreshing,
  onRefreshAi,
  salesQuality,
}: {
  trainingAdvice: TrainingAdvice[] | null;
  aiRefreshing: boolean;
  onRefreshAi: () => void;
  salesQuality: SalesQualityPayload | null;
}) {
  const firstAdvice = trainingAdvice && trainingAdvice.length > 0 ? trainingAdvice[0] : null;
  const initials = firstAdvice
    ? firstAdvice.manager_name.trim().split(" ").filter(Boolean).map((part) => part[0]).slice(0, 2).join("").toUpperCase()
    : "--";

  return (
    <div className="space-y-6">
      <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-bold text-text">AI Malaka oshirish tavsiyalari</h3>
          <button
            disabled={aiRefreshing}
            onClick={onRefreshAi}
            className="rounded-xl border border-border bg-bg px-3 py-1.5 text-[10px] font-bold text-brand hover:bg-brand-light transition-colors disabled:opacity-50"
          >
            {aiRefreshing ? "Yangilanmoqda..." : "AI tavsiyasini yangilash"}
          </button>
        </div>
        <div className="rounded-2xl bg-brand-light/50 border border-brand/5 p-4 flex gap-3">
          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-brand text-white font-bold text-sm">💡</span>
          <div className="space-y-1">
            <p className="text-xs text-text leading-relaxed">
              {aiRefreshing
                ? "Yuklanmoqda..."
                : firstAdvice
                  ? firstAdvice.advice_text
                  : "Hozircha tavsiya mavjud emas — kunlik tahlil hali ishlamagan."}
            </p>
            {!aiRefreshing && firstAdvice && (
              <p className="text-[10px] text-text-muted">
                {new Date(firstAdvice.generated_at).toLocaleDateString("en-US")}
              </p>
            )}
          </div>
        </div>
      </div>

      <div className="rounded-3xl border border-border bg-bg-card p-6 shadow-sm space-y-4">
        <h3 className="text-sm font-bold text-text">Hozir kimning malakasini oshirish kerak?</h3>
        <div className="rounded-2xl border border-border bg-bg p-4 flex flex-col md:flex-row items-start md:items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-2xl bg-brand text-white font-bold text-sm">
              {initials}
            </div>
            <div className="text-xs font-bold text-text">{firstAdvice ? firstAdvice.manager_name : "Maʼlumot yoʻq"}</div>
          </div>
          <div className="flex gap-2">
            <span className="rounded bg-rose-100 dark:bg-rose-950/40 text-rose-800 dark:text-rose-400 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider">
              1-Prioritet
            </span>
            <Link
              href={salesQuality?.calls?.[0]?.id ? `/calls/${encodeURIComponent(salesQuality.calls[0].id)}` : "/calls"}
              className="rounded-xl bg-brand text-white text-xs font-semibold px-4 py-2 hover:bg-brand-hover shadow-md transition-colors"
            >
              Qo&apos;ng&apos;iroqlarni ko&apos;rib chiqish
            </Link>
          </div>
        </div>
      </div>
    </div>
  );
}
