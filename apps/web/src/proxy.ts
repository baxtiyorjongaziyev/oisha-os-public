import { NextRequest, NextResponse } from "next/server";
import { backendUrl } from "@/lib/backend";

// Cheap backend route that needs the same right as the pages: seeing all leads.
const SESSION_CHECK = "/api/dashboard/simulator/scenarios";

function refuse(request: NextRequest, status: 401 | 403 | 503): NextResponse {
  const path = request.nextUrl.pathname;
  if (path.startsWith("/api/")) {
    const detail = { 401: "Unauthorized", 403: "Forbidden", 503: "Service unavailable" }[status];
    return NextResponse.json({ detail }, { status, headers: { "Cache-Control": "no-store" } });
  }
  if (status === 401) {
    const section = path.startsWith("/dashboards") ? "/dashboards/home" : `/${path.split("/")[1]}`;
    const host = request.headers.get("host") ?? request.nextUrl.host;
    const scheme = request.headers.get("x-forwarded-proto") === "https" ? "https" : "http";
    const login = new URL("/api/auth/telegram/login", `${scheme}://${host}`);
    login.searchParams.set("next", section);
    return NextResponse.redirect(login, { status: 303, headers: { "Cache-Control": "no-store" } });
  }
  const text =
    status === 403
      ? "Bu sahifani koʻrishga ruxsatingiz yoʻq."
      : "Oisha serveri javob bermayapti. Birozdan keyin qayta urinib koʻring.";
  return new NextResponse(text, {
    status,
    headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
  });
}

/** Nothing is rendered or fetched until the backend has accepted the visitor's own session. */
export async function proxy(request: NextRequest): Promise<NextResponse> {
  const cookie = request.headers.get("cookie");
  if (!cookie) return refuse(request, 401);
  try {
    const check = await fetch(backendUrl(SESSION_CHECK), {
      headers: { cookie },
      cache: "no-store",
      signal: AbortSignal.timeout(6000),
    });
    if (check.ok) return NextResponse.next();
    if (check.status === 401) return refuse(request, 401);
    return refuse(request, check.status === 403 ? 403 : 503);
  } catch {
    return refuse(request, 503);
  }
}

// Everything except build assets and the health probe, so a new page is closed by default.
export const config = { matcher: ["/((?!_next/static/|_next/image|favicon.ico$|api/system/health$).*)"] };
