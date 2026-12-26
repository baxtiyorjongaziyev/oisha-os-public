import { NextRequest, NextResponse } from "next/server";
import { proxyOishaBackend } from "@/lib/oishaProxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<NextResponse> {
  return proxyOishaBackend(request, "/api/dashboard/overview", {
    finance: { available: false },
    pipeline: { available: false },
    quality: { available: false },
  });
}
