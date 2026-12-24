import { NextRequest, NextResponse } from "next/server";
import { proxyOishaBackend } from "@/lib/oishaProxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest): Promise<NextResponse> {
  return proxyOishaBackend(request, "/api/sales-quality/overview", {
    real_data: false,
    calls: [],
  });
}
