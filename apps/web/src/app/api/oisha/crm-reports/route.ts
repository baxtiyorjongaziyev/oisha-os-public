import { NextRequest, NextResponse } from "next/server";
import { proxyOishaBackend } from "@/lib/oishaProxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<NextResponse> {
  const period = request.nextUrl.searchParams.get("period") ?? "daily";
  return proxyOishaBackend(request, `/api/crm/reports?period=${encodeURIComponent(period)}`, {
    available: false,
    period,
  });
}
