import type { NextRequest } from "next/server";

import { handleLivezRequest } from "@/lib/proxy";

export const dynamic = "force-dynamic";

export async function GET(request: NextRequest) {
  return handleLivezRequest(request);
}

export async function HEAD(request: NextRequest) {
  return handleLivezRequest(request);
}
