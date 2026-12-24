"use client";

import React, { useState, useRef, useEffect } from "react";
import Link from "next/link";

interface ChatMessage {
  id: string;
  sender: "user" | "ai";
  text: string;
  focusManager?: string | null;
  meta?: string;
}

function formatErrorDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const msgs = detail
      .map((item) =>
        item && typeof item === "object" && "msg" in item
          ? String((item as { msg: unknown }).msg)
          : String(item),
      )
      .filter(Boolean);
    if (msgs.length > 0) return msgs.join("; ");
  }
  return detail ? JSON.stringify(detail) : "";
}

export default function ChatPage() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [inputVal, setInputVal] = useState("");
  const [isTyping, setIsTyping] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  // Xabar id'lari uchun monotonik hisoblagich. Date.now() render doirasida
  // impure hisoblanadi (react-hooks/purity) va bir millisekundda yuborilgan
  // ikki xabarga bir xil id berishi mumkin.
  const nextMessageId = useRef(0);
  const makeMessageId = (prefix: string) => `${prefix}-${nextMessageId.current++}`;

  // Scroll to bottom on updates
  useEffect(() => {
    scrollRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isTyping]);

  const quickQuestions = [
    {
      id: "q1",
      label: "Sotuv ko'rsatkichlari",
      text: "Bugungi sotuv ko'rsatkichlarini ko'rsating. Qancha qo'ng'iroq tahlil qilindi?"
    },
    {
      id: "q2",
      label: "Eng yaxshi menejer",
      text: "Shu hafta eng yaxshi natija ko'rsatgan menejer kim? Uning ko'rsatkichlari qanday?"
    },
    {
      id: "q3",
      label: "Qo'ng'iroq tahlili",
      text: "Oxirgi qo'ng'iroqlarni tahlil qiling. Qaysi qo'ng'iroqlarda zaiflik aniqlandi?"
    },
    {
      id: "q4",
      label: "Pipeline holati",
      text: "Hozirgi pipeline holati qanday? Qaysi bosqichda qancha bitim bor?"
    }
  ];

  const handleSend = async (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || isTyping) return;

    const historyPayload = messages.slice(-8).map((m) => ({
      role: m.sender === "user" ? "user" : "assistant",
      content: m.text,
      ...(m.focusManager ? { focus_manager: m.focusManager } : {}),
    }));

    const userMsg: ChatMessage = {
      id: makeMessageId("u"),
      sender: "user",
      text: trimmed
    };

    setMessages((prev) => [...prev, userMsg]);
    setInputVal("");
    setIsTyping(true);

    try {
      const requestInit: RequestInit = {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: trimmed, history: historyPayload }),
      };
      let response = await fetch("/api/oisha/sales-chat", requestInit);
      if (response.status === 404) {
        response = await fetch("/api/dashboard/sales-chat/ask", {
          ...requestInit,
          credentials: "include",
        });
      }
      const payload = (await response.json().catch(() => null)) as {
        answer?: string;
        detail?: unknown;
        focus_manager?: string | null;
        window_label?: string;
        real_data?: boolean;
      } | null;

      if (!response.ok) {
        const errText =
          (typeof payload?.answer === "string" && payload.answer) ||
          formatErrorDetail(payload?.detail) ||
          `Server xatosi (${response.status}). Real maʼlumotlarga ulanib boʻlmadi.`;
        setMessages((prev) => [
          ...prev,
          { id: makeMessageId("ai"), sender: "ai", text: errText },
        ]);
        return;
      }

      setMessages((prev) => [
        ...prev,
        {
          id: makeMessageId("ai"),
          sender: "ai",
          text: payload?.answer || "Soʻrov boʻyicha real maʼlumot topilmadi.",
          focusManager: payload?.focus_manager ?? null,
          meta: payload?.window_label ? `Manba: real call_analyses (${payload.window_label})` : undefined,
        },
      ]);
    } catch (error) {
      setMessages((prev) => [
        ...prev,
        {
          id: makeMessageId("ai"),
          sender: "ai",
          text: `Backend API bilan aloqa uzildi: ${
            error instanceof Error ? error.message : "nomaʻlum xato"
          }`,
        },
      ]);
    } finally {
      setIsTyping(false);
    }
  };

  return (
    <div className="flex flex-col h-screen w-screen bg-bg">
      {/* Standalone Chat Header */}
      <header className="flex h-16 w-full shrink-0 items-center justify-between border-b border-border bg-bg-card px-6">
        <Link href="/dashboards/home" className="flex items-center gap-2">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-brand font-display text-lg font-bold text-white shadow-lg">
            M
          </div>
          <span className="font-display text-lg font-bold text-text tracking-wide">Metasell Chat</span>
        </Link>

        <Link
          href="/dashboards/home"
          className="rounded-xl border border-border bg-bg px-4 py-2 text-xs font-semibold text-text-muted hover:text-brand hover:border-brand transition-colors"
        >
          Dashboards &rarr;
        </Link>
      </header>

      {/* Main Panel layout */}
      <div className="flex-1 overflow-y-auto p-6 flex flex-col items-center">
        <div className="w-full max-w-2xl flex-1 flex flex-col justify-between">
          
          {/* Welcome Screen or Message list */}
          {messages.length === 0 ? (
            <div className="space-y-8 my-auto text-center py-8">
              <div className="space-y-3">
                <h1 className="text-3xl font-bold tracking-tight">
                  <span className="text-brand">Salom, Baxtiyorjon.</span>
                  <br />
                  <span className="text-text-muted text-2xl font-semibold">Bugun sizga qanday yordam bera olaman?</span>
                </h1>
                <p className="text-xs text-text-muted max-w-md mx-auto">
                  AI-Yordamchi orqali qo&apos;ng&apos;iroqlar tahlili, sotuv menejerlari ko&apos;rsatkichlari yoki pipeline holatini tezda bilib oling.
                </p>
              </div>

              {/* Quick questions grid */}
              <div className="grid sm:grid-cols-2 gap-3 max-w-xl mx-auto">
                {quickQuestions.map((q) => (
                  <button
                    key={q.id}
                    onClick={() => void handleSend(q.text)}
                    className="rounded-2xl border border-border bg-bg-card p-4 text-left transition-all hover:border-brand hover:shadow-lg hover:shadow-brand/5 hover:translate-y-[-2px] group cursor-pointer focus:outline-none"
                  >
                    <div className="text-xs font-bold text-brand">{q.label}</div>
                    <div className="text-[10px] text-text-muted mt-1 leading-relaxed line-clamp-2">
                      {q.text}
                    </div>
                    <span className="text-brand text-xs font-bold mt-2 inline-block opacity-0 group-hover:opacity-100 transition-opacity">
                      So&apos;rash &rarr;
                    </span>
                  </button>
                ))}
              </div>
            </div>
          ) : (
            /* Chat feed log */
            <div className="space-y-4 py-4 flex-1">
              {messages.map((m) => (
                <div
                  key={m.id}
                  className={`flex gap-3 max-w-[80%] ${
                    m.sender === "user" ? "ml-auto flex-row-reverse" : "mr-auto"
                  }`}
                >
                  <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-xl bg-brand text-[10px] font-bold text-white uppercase shadow-md shadow-brand/10">
                    {m.sender === "user" ? "U" : "AI"}
                  </div>

                  <div
                    className={`rounded-2xl p-3.5 text-xs leading-relaxed ${
                      m.sender === "user"
                        ? "bg-brand text-white shadow-md shadow-brand/10"
                        : "bg-bg-card text-text border border-border shadow-sm"
                    }`}
                  >
                    {m.text}
                    {m.meta ? (
                      <div className="mt-2 border-t border-border/60 pt-1.5 text-[10px] text-text-muted">
                        {m.meta}
                      </div>
                    ) : null}
                  </div>
                </div>
              ))}

              {/* Typing indicator */}
              {isTyping && (
                <div className="flex gap-3 max-w-[80%] mr-auto items-center">
                  <div className="flex h-7 w-7 items-center justify-center rounded-xl bg-brand text-[10px] font-bold text-white shadow-md">
                    AI
                  </div>
                  <div className="rounded-2xl p-3 bg-bg-card text-text border border-border shadow-sm text-xs font-semibold animate-pulse">
                    Javob yozilmoqda...
                  </div>
                </div>
              )}
              <div ref={scrollRef}></div>
            </div>
          )}

          {/* Bottom input form */}
          <div className="mt-4 border-t border-border pt-4 bg-bg sticky bottom-0 z-10 pb-4">
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void handleSend(inputVal);
              }}
              className="flex gap-2 bg-bg-card rounded-2xl border border-border p-2 focus-within:border-brand-hover focus-within:ring-2 focus-within:ring-brand/10 transition-all shadow-sm"
            >
              <input
                type="text"
                maxLength={1000}
                placeholder="Xabar yozing..."
                value={inputVal}
                onChange={(e) => setInputVal(e.target.value)}
                className="flex-1 bg-transparent px-3 py-2 text-xs text-text focus:outline-none"
              />
              <button
                type="submit"
                disabled={!inputVal.trim() || isTyping}
                className="rounded-xl bg-brand px-4 py-2 text-xs font-semibold text-white hover:bg-brand-hover disabled:opacity-50 transition-colors shadow-md shadow-brand/10 cursor-pointer"
              >
                Yuborish
              </button>
            </form>
          </div>

        </div>
      </div>
    </div>
  );
}
