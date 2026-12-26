"use client";

import React, { useEffect, useState } from "react";
import {
  CrmReport,
  CrmReportView,
  DashboardOverview,
  SalesQualityPayload,
  WeakStage,
} from "@/components/AnalyticsCrmReport";
import {
  OverviewTab,
  QualityControlTab,
  TrainingAdvice,
  TrainingTab,
} from "@/components/AnalyticsCoreTabs";
import {
  ActivityAnalysisTab,
  CustomerAnalysisTab,
  LeadsAnalysisTab,
} from "@/components/AnalyticsTabs";

interface WeakStagesResponse {
  available: boolean;
  stages: WeakStage[];
}

interface TrainingAdviceResponse {
  available: boolean;
  advice: TrainingAdvice[];
}

export default function AnalyticsPage() {
  const [activeTab, setActiveTab] = useState<"overview" | "quality" | "training" | "customer" | "activity" | "leads" | "crm-report">("overview");
  const [timeFilter, setTimeFilter] = useState<"today" | "3days" | "week" | "month" | "custom">("month");

  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);

  const [reportPeriod, setReportPeriod] = useState<"daily" | "weekly" | "monthly">("daily");
  const [crmReport, setCrmReport] = useState<CrmReport | null>(null);
  const [crmReportError, setCrmReportError] = useState(false);

  const [weakStages, setWeakStages] = useState<WeakStage[] | null>(null);
  const [weakStagesLoading, setWeakStagesLoading] = useState(true);
  const [weakStagesError, setWeakStagesError] = useState(false);
  const [salesQuality, setSalesQuality] = useState<SalesQualityPayload | null>(null);
  const [salesQualityLoading, setSalesQualityLoading] = useState(true);

  const [trainingAdvice, setTrainingAdvice] = useState<TrainingAdvice[] | null>(null);
  const [aiRefreshing, setAiRefreshing] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/oisha/weak-stages")
      .then((res) => {
        if (!res.ok) throw new Error(`weak-stages request failed: ${res.status}`);
        return res.json();
      })
      .then((data: WeakStagesResponse) => {
        if (!cancelled) {
          setWeakStages(data.available ? data.stages : []);
          setWeakStagesError(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setWeakStages([]);
          setWeakStagesError(true);
        }
      })
      .finally(() => {
        if (!cancelled) setWeakStagesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!["crm-report", "customer", "activity", "leads"].includes(activeTab)) return;
    let cancelled = false;
    fetch(`/api/oisha/crm-reports?period=${reportPeriod}`)
      .then((r) => {
        if (!r.ok) throw new Error(`crm-reports request failed: ${r.status}`);
        return r.json();
      })
      .then((d) => {
        if (!cancelled) {
          setCrmReport(d);
          setCrmReportError(false);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setCrmReport(null);
          setCrmReportError(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [activeTab, reportPeriod]);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/oisha/sales-quality")
      .then((res) => (res.ok ? res.json() : null))
      .then((data: SalesQualityPayload | null) => {
        if (!cancelled) setSalesQuality(data);
      })
      .catch(() => {
        if (!cancelled) setSalesQuality(null);
      })
      .finally(() => {
        if (!cancelled) setSalesQualityLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/oisha/dashboard-overview")
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!cancelled) setOverview(data);
      })
      .catch(() => {
        if (!cancelled) setOverview(null);
      })
      .finally(() => {
        if (!cancelled) setOverviewLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    fetch("/api/oisha/training-advice")
      .then((res) => res.json())
      .then((data: TrainingAdviceResponse) => {
        if (!cancelled) setTrainingAdvice(data.available ? data.advice : []);
      })
      .catch(() => {
        if (!cancelled) setTrainingAdvice([]);
      })
      .finally(() => {
        if (!cancelled) setAiRefreshing(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleRefreshAi = () => {
    setAiRefreshing(true);
    fetch("/api/oisha/training-advice")
      .then((res) => res.json())
      .then((data: TrainingAdviceResponse) => {
        setTrainingAdvice(data.available ? data.advice : []);
      })
      .catch(() => {
        setTrainingAdvice([]);
      })
      .finally(() => {
        setAiRefreshing(false);
      });
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-text">Analitika</h1>
          <p className="text-xs text-text-muted mt-1">
            Sotuv va qo&apos;ng&apos;iroqlar tahlili bo&apos;yicha chuqur sun&apos;iy intellekt hisobotlari.
          </p>
        </div>

        <div className="flex flex-wrap gap-2 rounded-2xl bg-bg-card p-1 border border-border">
          {(["today", "3days", "week", "month"] as const).map((filter) => (
            <button
              key={filter}
              onClick={() => setTimeFilter(filter)}
              className={`rounded-xl px-3 py-1.5 text-xs font-semibold uppercase tracking-wider transition-all ${
                timeFilter === filter ? "bg-brand text-white" : "text-text-muted hover:text-brand"
              }`}
            >
              {filter === "today" ? "Bugun" : filter === "3days" ? "Oxirgi 3 kun" : filter === "week" ? "Hafta" : "Oy"}
            </button>
          ))}
        </div>
      </div>

      <div className="flex overflow-x-auto border-b border-border gap-1 pb-px">
        {([
          { id: "overview", label: "Umumiy ko'rinish" },
          { id: "quality", label: "Sifat nazorati" },
          { id: "training", label: "Malaka oshirish" },
          { id: "customer", label: "Mijoz tahlili" },
          { id: "activity", label: "Faoliyat tahlili" },
          { id: "leads", label: "Lid analitikasi" },
          { id: "crm-report", label: "CRM Hisobot" },
        ] as const).map((tab) => (
          <button
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            className={`border-b-2 px-4 py-3 text-xs font-bold uppercase tracking-wider whitespace-nowrap transition-colors ${
              activeTab === tab.id
                ? "border-brand text-brand"
                : "border-transparent text-text-muted hover:text-brand hover:border-brand/40"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      <div className="mt-4">
        {activeTab === "overview" && (
          <OverviewTab
            overview={overview}
            overviewLoading={overviewLoading}
            salesQuality={salesQuality}
            salesQualityLoading={salesQualityLoading}
          />
        )}

        {activeTab === "quality" && (
          <QualityControlTab weakStages={weakStages} loading={weakStagesLoading} error={weakStagesError} />
        )}

        {activeTab === "training" && (
          <TrainingTab
            trainingAdvice={trainingAdvice}
            aiRefreshing={aiRefreshing}
            onRefreshAi={handleRefreshAi}
            salesQuality={salesQuality}
          />
        )}

        {activeTab === "customer" && (
          <CustomerAnalysisTab
            crmReport={crmReport}
            overview={overview}
            weakStages={weakStages ?? []}
            weakStagesLoading={weakStagesLoading}
          />
        )}

        {activeTab === "activity" && (
          <ActivityAnalysisTab salesQuality={salesQuality} crmReport={crmReport} loading={salesQualityLoading} />
        )}

        {activeTab === "leads" && (
          <LeadsAnalysisTab crmReport={crmReport} crmReportError={crmReportError} salesQuality={salesQuality} />
        )}

        {activeTab === "crm-report" && (
          <div className="space-y-6">
            <div className="flex gap-2">
              {(["daily", "weekly", "monthly"] as const).map((p) => (
                <button
                  key={p}
                  onClick={() => {
                    setReportPeriod(p);
                    setCrmReport(null);
                    setCrmReportError(false);
                  }}
                  className={`rounded-xl px-4 py-2 text-xs font-semibold uppercase tracking-wider transition-all ${
                    reportPeriod === p ? "bg-brand text-white" : "bg-bg-card text-text-muted hover:text-brand border border-border"
                  }`}
                >
                  {p === "daily" ? "Kunlik" : p === "weekly" ? "Haftalik" : "Oylik"}
                </button>
              ))}
            </div>

            {!crmReport && !crmReportError && <p className="text-text-muted text-xs">Yuklanmoqda...</p>}

            {(crmReportError || (crmReport && !crmReport.available)) && (
              <div className="rounded-3xl border border-dashed border-border p-8 text-center text-xs text-text-muted">
                AmoCRM ulanmagan — hisobot mavjud emas.
              </div>
            )}

            {crmReport?.available && crmReport.metrics && <CrmReportView report={crmReport} />}
          </div>
        )}
      </div>
    </div>
  );
}
