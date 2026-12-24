import { NextRequest, NextResponse } from "next/server";
import { proxyOishaBackend } from "@/lib/oishaProxy";

export const dynamic = "force-dynamic";

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ callId: string }> },
): Promise<NextResponse> {
  const { callId } = await context.params;
  return proxyOishaBackend(
    request,
    `/api/v1/dashboard/call/${encodeURIComponent(callId)}`,
    {},
    { errorField: "detail" },
  );
}
