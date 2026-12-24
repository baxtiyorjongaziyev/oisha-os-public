import React from 'react';
import { getCrmDashboardStats, getFrogTasks, FrogTask } from '@/lib/apiClient';

export const dynamic = 'force-dynamic';

export default async function TasksDashboard() {
  const [stats, tasksData] = await Promise.all([
    getCrmDashboardStats(),
    getFrogTasks(),
  ]);

  const tasks = tasksData?.tasks ?? [];
  const pendingCount = stats?.tasks?.pending ?? tasks.filter(t => t.status !== 'Done' && t.status !== 'Completed').length;
  const doneCount = stats?.tasks?.completed_today ?? tasks.filter(t => t.status === 'Done' || t.status === 'Completed').length;
  const overdueCount = stats?.tasks?.overdue ?? 0;
  const frogTask = tasks.find(t => t.is_frog) || tasks[0];

  return (
    <div className="space-y-6 pb-12">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-bold uppercase tracking-wider text-[#7c3aed] dark:text-[#c084fc] bg-[#ede9fe] dark:bg-[#4c1d95] px-2.5 py-0.5 rounded-full">
              FROGAGENT INTELLIGENCE
            </span>
            <span className="text-xs text-[var(--text-secondary)]">• 100% Real Turso DB Vazifalari</span>
          </div>
          <h1 className="mt-1 text-2xl md:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            Vazifalar & Jamoa Yuklamasi
          </h1>
          <p className="mt-0.5 text-xs text-[var(--text-secondary)]">
            Har kuni 09:00 da Telegram orqali eng yuqori daromad keltiruvchi vazifalar (Eat The Frog) saralanadi.
          </p>
        </div>

        <div className="flex items-center gap-2.5">
          <button className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface-subtle)] px-4 py-2 text-xs font-bold text-[var(--text-primary)] hover:bg-[var(--bg-surface-active)] transition-all active:scale-[0.98]">
            🐸 Frog saralash
          </button>
          <button className="rounded-xl bg-[#7c3aed] text-white px-5 py-2 text-xs font-bold shadow-xs hover:opacity-90 transition-all active:scale-[0.98]">
            + Yangi Vazifa
          </button>
        </div>
      </div>

      {/* Google Keep / Linear Frog Hero Banner (if frogTask exists) */}
      {frogTask ? (
        <div className="rounded-2xl border border-[#ede9fe] dark:border-[#4c1d95] bg-[var(--bg-surface)] p-5 md:p-6 shadow-xs">
          <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
            <div className="flex items-start gap-4">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-[#ede9fe] dark:bg-[#4c1d95] text-2xl text-[#7c3aed] dark:text-[#c084fc] shadow-xs">
                🐸
              </div>
              <div>
                <span className="text-[9px] font-extrabold uppercase tracking-wider text-[#7c3aed] dark:text-[#c084fc]">
                  Kunning 1-raqamli Vazifasi (Eat The Frog)
                </span>
                <h3 className="text-sm md:text-base font-bold text-[var(--text-primary)] mt-0.5">
                  {frogTask.title}
                </h3>
                <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                  {frogTask.profit_estimate ? (
                    <>
                      Kutilgan daromad:{' '}
                      <strong className="text-[#059669] dark:text-[#34d399]">
                        {frogTask.currency === 'UZS'
                          ? `${frogTask.profit_estimate.toLocaleString()} soʻm`
                          : `+$${frogTask.profit_estimate.toLocaleString()}`}
                      </strong>{' '}
                      •{' '}
                    </>
                  ) : null}
                  Mas&apos;ul: <strong>{frogTask.assigned_to || 'Jamoa'}</strong> • Muddat: <strong>{frogTask.deadline || 'Bugun'}</strong>
                </p>
              </div>
            </div>

            <button className="rounded-xl bg-[#7c3aed] text-white px-4 py-2 text-xs font-bold hover:opacity-90 shadow-xs shrink-0 transition-all active:scale-[0.98]">
              ✓ Bajarildi
            </button>
          </div>
        </div>
      ) : null}

      {/* 4 Task Tonal Metric Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-5 shadow-xs">
          <span className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-secondary)]">
            Kutilayotgan (Pending)
          </span>
          <div className="mt-2 text-3xl font-black tracking-tight text-[var(--accent-primary)]">
            {pendingCount}
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)] border-t border-[var(--border-subtle)] pt-2.5">
            <span>Holat:</span>
            <strong className="text-[var(--text-primary)]">Faol jarayonda</strong>
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-5 shadow-xs">
          <span className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-secondary)]">
            Kechikkan (Overdue)
          </span>
          <div className="mt-2 text-3xl font-black tracking-tight text-[#059669] dark:text-[#34d399]">
            {overdueCount}
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)] border-t border-[var(--border-subtle)] pt-2.5">
            <span>Holat:</span>
            <strong className={overdueCount > 0 ? "text-[#dc2626] dark:text-[#f87171]" : "text-[#059669] dark:text-[#34d399]"}>
              {overdueCount > 0 ? `${overdueCount} ta kechikkan` : "Kechikish yoʻq"}
            </strong>
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-5 shadow-xs">
          <span className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-secondary)]">
            Bugun Bajarildi
          </span>
          <div className="mt-2 text-3xl font-black tracking-tight text-[#7c3aed] dark:text-[#c084fc]">
            {doneCount}
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)] border-t border-[var(--border-subtle)] pt-2.5">
            <span>Bajarilgan topshiriqlar:</span>
            <strong className="text-[#7c3aed] dark:text-[#c084fc]">{doneCount} ta</strong>
          </div>
        </div>

        <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-5 shadow-xs">
          <span className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-secondary)]">
            Jami Topshiriqlar
          </span>
          <div className="mt-2 text-3xl font-black tracking-tight text-[#d97706] dark:text-[#fbbf24]">
            {tasks.length}
          </div>
          <div className="mt-3 flex items-center justify-between text-xs text-[var(--text-secondary)] border-t border-[var(--border-subtle)] pt-2.5">
            <span>Frog vazifalar:</span>
            <strong className="text-[#d97706] dark:text-[#fbbf24]">
              {frogTask ? "1 ta faol" : "Aniqlanmagan"}
            </strong>
          </div>
        </div>
      </div>

      {/* Task List Table */}
      <div className="rounded-2xl border border-[var(--border-default)] bg-[var(--bg-surface)] shadow-xs overflow-hidden">
        <div className="border-b border-[var(--border-default)] px-5 py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h2 className="font-bold text-sm text-[var(--text-primary)]">Barcha Operatsion Vazifalar</h2>
            <p className="text-xs text-[var(--text-secondary)]">Turso libSQL bazasidagi real topshiriqlar ({tasks.length} ta)</p>
          </div>
        </div>

        {tasks.length === 0 ? (
          <div className="py-14 text-center">
            <div className="text-3xl mb-2">🐸</div>
            <h3 className="font-bold text-sm text-[var(--text-primary)]">Hozircha vazifalar mavjud emas</h3>
            <p className="text-xs text-[var(--text-secondary)] mt-1 max-w-sm mx-auto">
              Telegram orqali yoki FrogAgent yangi topshiriq yaratganda bu yerda real vaqtda ko&apos;rinadi.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--bg-surface-subtle)] text-[10px] uppercase text-[var(--text-secondary)] font-bold tracking-wider border-b border-[var(--border-default)]">
                <tr>
                  <th className="px-5 py-3">Vazifa Nomi</th>
                  <th className="px-5 py-3">Mas&apos;ul</th>
                  <th className="px-5 py-3">Muhimlik / ROI</th>
                  <th className="px-5 py-3">Muddat</th>
                  <th className="px-5 py-3 text-right">Holat</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {tasks.map((task: FrogTask) => (
                  <tr key={task.id} className="hover:bg-[var(--bg-surface-subtle)] transition-colors">
                    <td className="px-5 py-3.5">
                      <div className="flex items-center gap-2 font-bold text-[var(--text-primary)]">
                        {task.is_frog && <span className="text-sm">🐸</span>}
                        <span>{task.title}</span>
                      </div>
                      {task.description && (
                        <div className="text-[11px] text-[var(--text-secondary)] mt-0.5 line-clamp-1">{task.description}</div>
                      )}
                    </td>
                    <td className="px-5 py-3.5">
                      <div className="flex items-center gap-2">
                        <div className="h-6 w-6 rounded-full bg-[#ede9fe] text-[#5b21b6] dark:bg-[#4c1d95] dark:text-[#c084fc] flex items-center justify-center text-[10px] font-bold">
                          {String(task.assigned_to || 'J').charAt(0)}
                        </div>
                        <span className="font-semibold text-[var(--text-primary)]">{String(task.assigned_to || 'Jamoa')}</span>
                      </div>
                    </td>
                    <td className="px-5 py-3.5">
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded-md px-2 py-0.5 text-[10px] font-bold ${
                            task.is_frog
                              ? 'bg-[#ede9fe] text-[#5b21b6] dark:bg-[#4c1d95] dark:text-[#c084fc]'
                              : 'bg-[var(--accent-primary-light)] text-[var(--accent-primary-on-light)]'
                          }`}
                        >
                          {task.priority || "Oʻrta"}
                        </span>
                        {task.profit_estimate ? (
                          <span className="font-bold text-[#059669] dark:text-[#34d399]">
                            {task.currency === 'UZS'
                              ? `${task.profit_estimate.toLocaleString()} soʻm`
                              : `+$${task.profit_estimate.toLocaleString()}`}
                          </span>
                        ) : null}
                      </div>
                    </td>
                    <td className="px-5 py-3.5 text-[var(--text-secondary)] font-mono">
                      {task.deadline || 'Belgilanmagan'}
                    </td>
                    <td className="px-5 py-3.5 text-right">
                      <span className="rounded-xl bg-[var(--bg-surface-subtle)] border border-[var(--border-default)] px-2.5 py-1 text-xs font-semibold text-[var(--text-primary)]">
                        {task.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
