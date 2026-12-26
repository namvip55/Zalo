import { NextResponse } from "next/server";
import { readVip, writeVip } from "@/lib/vip";

export const dynamic = "force-dynamic";

export async function GET() {
  const entries = readVip();
  if (entries === null) return NextResponse.json({ error: "Không đọc được danh sách VIP." }, { status: 503 });
  return NextResponse.json({ entries });
}

/** POST { entries: [{id, note?}] } → ghi lại toàn bộ VIP list. */
export async function POST(request: Request) {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ error: "Dữ liệu không hợp lệ" }, { status: 400 });
  }
  const entries = (body as { entries?: unknown })?.entries;
  // writeVip tự validate từng entry (chịu được input bậy như [null]).
  if (readVip() === null) return NextResponse.json({ error: "File VIP lỗi. Đã chặn ghi đè." }, { status: 503 });
  const err = writeVip(entries);
  if (err) {
    return NextResponse.json({ error: err }, { status: 400 });
  }
  return NextResponse.json({ ok: true, entries: readVip() });
}
