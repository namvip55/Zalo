import fs from "node:fs";
import path from "node:path";
import { config } from "../config.js";
import { runtimeConfig } from "../runtime-config.js";
import {
  acquireLock,
  countActiveMembers,
  createScanRun,
  finishScanRun,
  getBotState,
  getDb,
  getMember,
  getLatestScanRunByStatus,
  getMemberStats,
  getScanRun,
  hasCleanupWarning,
  listCleanupPlanItems,
  markCleanupPlanItem,
  markCleanupPlanItemsForRun,
  markMemberLeft,
  recordRemoval,
  releaseLock,
  saveCleanupPlanItems,
  setBotState,
  upsertCleanupWarning,
  upsertMember,
  type MemberStats,
  type ScanRunRow,
} from "../db/index.js";
import { login, getGroupRoster, getGroupSnapshot, removeGroupMember, sendGroupText, sleep } from "../zalo/client.js";
import {
  answerCallbackQuery,
  editTelegramMessage,
  pollTelegramUpdates,
  sendApprovalMessage,
  sendTelegramText,
  type TelegramUpdate,
} from "../telegram.js";
import {
  ensureWarmupStarted,
  isFirstCycleSkipped,
  isWarmupComplete,
  markFirstCycleSkipped,
  warmupDaysRemaining,
} from "../warmup.js";

/**
 * Chỉ lập kế hoạch. telegram-poll thực thi sau khi nhận đúng nút Duyệt.
 * DRY_RUN không tiêu hao kỳ đầu hoặc lượt ân hạn.
 *
 * Rule ranking: interaction_count ASC, last_interaction ASC (NULL = chưa từng tương tác,
 * đứng trước). 0 tương tác lần đầu lọt top-kick được ghi ân hạn, chưa xoá kỳ đó.
 */

interface CleanupCandidate extends MemberStats {
  reason: string;
}

function fmtTs(ts: number | null): string {
  return ts ? new Date(ts).toISOString() : "chưa có";
}

function isTelegramEnabled(): boolean {
  return config.telegramBotToken !== "" && config.telegramChatId !== "";
}

function cycleStartMs(now: number): number {
  const d = new Date(now);
  return new Date(d.getFullYear(), d.getMonth(), 1, 0, 0, 0, 0).getTime();
}

function loadVipIds(allowCreate = false): Set<string> {
  const p = config.vipListPath;
  if (allowCreate && !getBotState("vip_initialized") && !fs.existsSync(p)) {
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, "[]\n", { flag: "wx" });
  }
  // Không coi danh sách lỗi hoặc bị mất trong lúc chờ duyệt là danh sách rỗng.
  const raw: unknown = JSON.parse(fs.readFileSync(p, "utf8"));
  if (!Array.isArray(raw) || raw.length > 100) throw new Error("Danh sách VIP không hợp lệ.");
  const ids = new Set<string>();
  for (const entry of raw) {
    const id = typeof entry === "string" ? entry : entry?.id;
    if (typeof id !== "string" || !id.trim()) throw new Error("ID VIP không hợp lệ.");
    ids.add(id.trim());
  }
  if (allowCreate) setBotState("vip_initialized", "1", Date.now());
  return ids;
}

function buildCandidates(stats: MemberStats[], vipIds: Set<string>, now: number): CleanupCandidate[] {
  const startOfCycle = cycleStartMs(now);
  const out: CleanupCandidate[] = [];

  for (const s of stats) {
    if (s.role !== "member") continue;
    if (vipIds.has(s.zalo_user_id)) continue;
    if (s.first_seen_at >= startOfCycle || (s.joined_at !== null && s.joined_at >= startOfCycle)) {
      continue;
    }
    out.push({
      ...s,
      reason:
        s.interaction_count === 0
          ? "0 tương tác"
          : `${s.interaction_count} tương tác, lần cuối ${fmtTs(s.last_interaction)}`,
    });
  }

  return out;
}

async function syncGroupMembers(now: number): Promise<number> {
  if (!config.groupId) {
    throw new Error("Chưa có GROUP_ID trong .env");
  }

  const api = await login();
  const snap = await getGroupSnapshot(api, config.groupId);
  const activeIds = new Set(snap.members.map((m) => m.id));

  for (const m of snap.members) {
    if (!m.id) continue;
    upsertMember({ zaloUserId: m.id, displayName: m.displayName, role: m.role, now });
  }

  for (const s of getMemberStats()) {
    if (!activeIds.has(s.zalo_user_id)) markMemberLeft(s.zalo_user_id, now);
  }

  return snap.totalMember || activeIds.size;
}

export async function runCleanupWarn(): Promise<void> {
  const now = Date.now();
  const memberCount = await syncGroupMembers(now);
  const runId = createScanRun({
    startedAt: now,
    status: "warned",
    targetCount: runtimeConfig.targetMemberCount,
    memberCount,
    plannedKicks: 0,
    actualKicks: 0,
    note: "monthly warning",
  });

  if (memberCount <= runtimeConfig.targetMemberCount) {
    finishScanRun({
      id: runId,
      finishedAt: Date.now(),
      status: "skipped",
      memberCount,
      plannedKicks: 0,
      actualKicks: 0,
      note: `Nhóm đang có ${memberCount} thành viên (<= ${runtimeConfig.targetMemberCount}), bỏ cảnh báo.`,
    });
    console.log(`[cleanup-warn] Nhóm có ${memberCount} thành viên, không gửi cảnh báo.`);
    return;
  }

  const text =
    "📢 Còn khoảng 9 ngày nữa nhóm sẽ dọn bớt thành viên ít hoạt động. " +
    "Hãy nhắn tin hoặc thả reaction để được ghi nhận là đang hoạt động nhé!";

  if (config.dryRun || !config.sendGroupWarnings) {
    finishScanRun({
      id: runId,
      finishedAt: Date.now(),
      status: "done",
      memberCount,
      plannedKicks: 0,
      actualKicks: 0,
      note: "Dry-run hoặc SEND_GROUP_WARNINGS=0, chưa gửi group warning.",
    });
    console.log(`[cleanup-warn] DRY-RUN: sẽ gửi cảnh báo group:\n${text}`);
    return;
  }

  const api = await login();
  await sendGroupText(api, config.groupId, text);
  finishScanRun({
    id: runId,
    finishedAt: Date.now(),
    status: "done",
    memberCount,
    plannedKicks: 0,
    actualKicks: 0,
    note: "Đã gửi group warning.",
  });
  console.log("[cleanup-warn] Đã gửi cảnh báo vào group.");
}

export async function runMonthlyCleanup(): Promise<void> {
  const now = Date.now();
  ensureWarmupStarted(now);

  const memberCount = await syncGroupMembers(now);
  const runId = createScanRun({
    startedAt: now,
    status: "collecting",
    targetCount: runtimeConfig.targetMemberCount,
    memberCount,
    plannedKicks: 0,
    actualKicks: 0,
  });

  if (!isWarmupComplete(now)) {
    const note = `Bot đang thu thập dữ liệu, còn ${warmupDaysRemaining(now)} ngày.`;
    finishScanRun({ id: runId, finishedAt: Date.now(), status: "skipped", memberCount, note });
    console.log(`[monthly-cleanup] ${note}`);
    await maybeSendTelegram(`⏳ ${note}`);
    return;
  }

  const live = !config.dryRun && isTelegramEnabled();
  const cycle = cycleStartMs(now);
  if (!isFirstCycleSkipped() || getBotState("first_cycle_month") === String(cycle)) {
    if (live) {
      getDb().transaction(() => {
        markFirstCycleSkipped(now);
        setBotState("first_cycle_month", String(cycle), now);
      })();
    }
    const note = "Kỳ đầu tiên sau warmup: bỏ qua kick, chỉ ghi nhận dữ liệu.";
    finishScanRun({ id: runId, finishedAt: Date.now(), status: "skipped", memberCount, note });
    console.log(`[monthly-cleanup] ${note}`);
    await maybeSendTelegram(`ℹ️ ${note}`);
    return;
  }

  if (memberCount <= runtimeConfig.targetMemberCount) {
    const note = `Nhóm đang có ${memberCount} thành viên (<= ${runtimeConfig.targetMemberCount}), không cần dọn.`;
    finishScanRun({ id: runId, finishedAt: Date.now(), status: "skipped", memberCount, note });
    console.log(`[monthly-cleanup] ${note}`);
    await maybeSendTelegram(`ℹ️ ${note}`);
    return;
  }

  let vipIds: Set<string>;
  try {
    vipIds = loadVipIds(true);
  } catch (e) {
    const note = "Không đọc được danh sách VIP. Dừng lập kế hoạch.";
    finishScanRun({ id: runId, finishedAt: Date.now(), status: "skipped", note });
    await maybeSendTelegram("⚠️ " + note).catch(console.warn);
    throw e;
  }
  const candidates = buildCandidates(getMemberStats(), vipIds, now);
  const needToRemove = Math.min(memberCount - runtimeConfig.targetMemberCount, runtimeConfig.maxKicksPerRun);
  const top = candidates.slice(0, needToRemove);
  const grace: CleanupCandidate[] = [];
  const plan: CleanupCandidate[] = [];

  for (const c of top) {
    if (c.interaction_count === 0 && !hasCleanupWarning(c.zalo_user_id, cycle)) {
      grace.push(c);
      continue;
    }
    plan.push(c);
  }

  finishScanRun({
    id: runId,
    finishedAt: Date.now(),
    status: "planned",
    memberCount,
    plannedKicks: plan.length,
    actualKicks: 0,
    note: `${grace.length} member được ân hạn; ${plan.length} member trong kế hoạch xoá.`,
  });
  saveCleanupPlanItems({
    scanRunId: runId,
    now,
    items: plan.map((c, idx) => ({
      zaloUserId: c.zalo_user_id,
      displayName: c.display_name,
      interactionCount: c.interaction_count,
      lastInteraction: c.last_interaction,
      rank: idx + 1,
    })),
  });

  console.log(
    `[monthly-cleanup] Group=${memberCount}, target=${runtimeConfig.targetMemberCount}, ` +
      `cần=${needToRemove}, ân hạn=${grace.length}, sẽ xoá=${plan.length}, VIP=${vipIds.size}.`,
  );
  printList("Ân hạn kỳ này", grace);
  printList(config.dryRun ? "DRY-RUN danh sách sẽ xoá" : "Danh sách xoá", plan);

  function commitGrace() {
    for (const c of grace) {
      if (!hasCleanupWarning(c.zalo_user_id)) {
        upsertCleanupWarning({ zaloUserId: c.zalo_user_id, scanRunId: runId, now });
      }
    }
  }

  if (config.dryRun || plan.length === 0) {
    if (live) getDb().transaction(commitGrace)();
    console.log("[monthly-cleanup] DRY_RUN=1 hoặc không có ai để xoá, dừng trước khi gọi Zalo remove.");
    return;
  }

  if (!isTelegramEnabled()) {
    // BẮT BUỘC có Telegram mới kick: không có duyệt thì KHÔNG kick (an toàn, khớp brainstorm).
    // Giữ status 'planned' để sau khi cấu hình Telegram + chạy lại sẽ gửi duyệt.
    console.warn(
      "[monthly-cleanup] ⚠️ Chưa cấu hình Telegram (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID). " +
        "KHÔNG kick khi chưa có bước duyệt. Đã lập danh sách (status=planned); cấu hình Telegram rồi chạy lại.",
    );
    return;
  }

  let messageId: number;
  try {
    messageId = await sendApprovalMessage({
      scanRunId: runId,
      text: buildApprovalText(runId, memberCount, plan, grace.length),
    });
  } catch (e) {
    finishScanRun({
      id: runId, finishedAt: Date.now(), status: "planned",
      note: "Telegram chưa xác nhận gửi yêu cầu duyệt. Cần lập lại kế hoạch.",
    });
    throw e;
  }
  const sentAt = Date.now();
  getDb().transaction(() => {
    commitGrace();
    setBotState(approvalSentKey(runId), String(sentAt), sentAt);
    setBotState("approval_message:" + runId, String(messageId), sentAt);
    setBotState("approval_group:" + runId, config.groupId, sentAt);
    finishScanRun({ id: runId, finishedAt: sentAt, status: "pending_approval" });
  })();
  console.log("[monthly-cleanup] Đã gửi danh sách duyệt qua Telegram, chờ approve/cancel/timeout.");
}

export async function runTelegramPoll(): Promise<void> {
  if (!isTelegramEnabled()) {
    console.error(
      "[telegram-poll] Chưa cấu hình Telegram. Điền TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID vào .env.",
    );
    process.exitCode = 1;
    return;
  }

  const now = Date.now();
  const pending = getDb().prepare("SELECT * FROM scan_runs WHERE status = 'pending_approval'").all() as ScanRunRow[];
  for (const run of pending) {
    if (isApprovalTimedOut(run, now)) {
      const note = "Hết hạn hoặc thiếu xác nhận gửi duyệt. Không xoá thành viên.";
      if (cancelPending(run.id, note)) {
        await maybeSendTelegram("Đã huỷ kỳ #" + run.id + ". " + note).catch(console.warn);
      }
    }
  }

  const updates = await pollTelegramUpdates(now);
  for (const u of updates) {
    const match = /^cleanup:(approve|cancel):(\d+)$/.exec(u.callbackData ?? "");
    if (match && u.callbackQueryId && u.chatId && u.messageId) {
      const id = Number(match[2]);
      const run = getScanRun(id);
      if (run?.status !== "pending_approval" || isApprovalTimedOut(run, Date.now())
          || getBotState("approval_message:" + id) !== String(u.messageId)) {
        await answerCallbackQuery(u.callbackQueryId, "Yêu cầu không hợp lệ hoặc đã hết hạn.").catch(console.warn);
        continue;
      }
      if (match[1] === "cancel") {
        if (cancelPending(id, "Admin huỷ qua Telegram.")) {
          await acknowledge(u, "Đã huỷ kỳ dọn dẹp #" + id);
        }
      } else if (config.dryRun) {
        await answerCallbackQuery(u.callbackQueryId, "DRY_RUN=1. Không xoá thành viên.").catch(console.warn);
      } else {
        await executeScanRun(id, false, () => acknowledge(u, "Đã duyệt kỳ dọn dẹp #" + id));
      }
    } else if (u.messageText?.trim() === "/retry") {
      const failed = getLatestScanRunByStatus(["failed"]);
      if (!failed || getBotState("approved:" + failed.id) !== config.groupId || config.dryRun) {
        await sendTelegramText("Không có kỳ đã duyệt được phép chạy lại hoặc DRY_RUN đang bật.");
        continue;
      }
      await executeScanRun(failed.id, true);
    }
  }
}

function cancelPending(id: number, note: string): boolean {
  return getDb().transaction(() => {
    if (getScanRun(id)?.status !== "pending_approval") return false;
    const now = Date.now();
    markCleanupPlanItemsForRun({ scanRunId: id, fromStatus: "planned", toStatus: "skipped", error: note, now });
    finishScanRun({ id, finishedAt: now, status: "cancelled", actualKicks: 0, note });
    return true;
  }).immediate();
}

async function acknowledge(u: TelegramUpdate, text: string) {
  // Callback có thể đã quá hạn do cron chạy mỗi phút. Trạng thái DB là quyết định cuối.
  if (u.callbackQueryId) await answerCallbackQuery(u.callbackQueryId, text).catch(console.warn);
  if (u.chatId && u.messageId) {
    await editTelegramMessage({ chatId: u.chatId, messageId: u.messageId, text }).catch(console.warn);
  }
}

/** Khóa chống 2 tiến trình kick chạy chồng (telegram-poll cron mỗi phút). */
const KICK_LOCK_KEY = "cleanup_kick_lock";
/** Lock cũ hơn mức này (ms) coi như process trước đã chết → cho phép chiếm lại.
 *  Phải > thời gian 1 batch kick: 50 người × 2 phút = 100 phút → đặt 3 giờ cho an toàn. */
const KICK_LOCK_STALE_MS = 3 * 60 * 60 * 1000;

async function executeScanRun(scanRunId: number, retry: boolean, onApproved?: () => Promise<void>): Promise<void> {
  if (config.dryRun || !config.groupId || !isTelegramEnabled()) return;
  if (!acquireLock(KICK_LOCK_KEY, Date.now(), KICK_LOCK_STALE_MS)) {
    await sendTelegramText("Một kỳ khác đang chạy. Vui lòng duyệt lại sau.");
    return;
  }

  try {
    const run = getDb().transaction(() => {
      const current = getScanRun(scanRunId);
      const now = Date.now();
      if (!current || getBotState("approval_group:" + scanRunId) !== config.groupId) return;
      if (retry) {
        if (current.status !== "failed" || getBotState("approved:" + scanRunId) !== config.groupId) return;
      } else {
        if (current.status !== "pending_approval" || isApprovalTimedOut(current, now)) return;
        setBotState("approved:" + scanRunId, config.groupId, now);
      }
      finishScanRun({ id: scanRunId, finishedAt: now, status: "kicking", note: retry ? "Đang thử lại" : "Đã duyệt" });
      return current;
    }).immediate();
    if (!run) return;

    let actual = run.actual_kicks ?? 0;
    let currentItemId: number | undefined;
    try {
      await onApproved?.();
      const items = listCleanupPlanItems(scanRunId);
      const rows = items.filter((x) => x.status === "planned" || x.status === "failed");
      actual = items.filter((x) => x.status === "removed").length;
      const api = await login({ allowQr: false });
      let throttle = false;
      for (const c of rows) {
        if (throttle) await sleep(runtimeConfig.kickThrottleMs);
        throttle = false;
        currentItemId = c.id;
        const roster = await getGroupRoster(api, config.groupId);
        const member = roster.members.find((m) => m.id === c.zalo_user_id);
        const local = getMember(c.zalo_user_id);
        const vip = loadVipIds();
        const target = Math.max(run.target_count, runtimeConfig.targetMemberCount);
        const now = Date.now();
        if (config.dryRun) throw new Error("DRY_RUN đang bật.");
        if (roster.totalMember <= target || actual >= runtimeConfig.maxKicksPerRun) {
          for (const fromStatus of ["planned", "failed"] as const) {
            markCleanupPlanItemsForRun({
              scanRunId, fromStatus, toStatus: "skipped", error: "Đã đạt mục tiêu hoặc trần xoá.", now,
            });
          }
          break;
        }
        let reason = "";
        if (!member || member.role !== "member" || vip.has(c.zalo_user_id)) {
          reason = "Đã rời nhóm, là quản trị viên hoặc VIP.";
        } else if (!local?.is_active || local.role !== "member" ||
            (local.joined_at ?? 0) >= cycleStartMs(run.started_at)) {
          reason = "Thành viên đã thay đổi trạng thái hoặc mới tham gia lại.";
        }
        if (reason) {
          markCleanupPlanItem({ id: c.id, status: "skipped", error: reason, now });
          currentItemId = undefined;
          continue;
        }

        await removeGroupMember(api, config.groupId, c.zalo_user_id);
        const removedAt = Date.now();
        getDb().transaction(() => {
          recordRemoval({
            scanRunId, zaloUserId: c.zalo_user_id, displayName: c.display_name,
            interactionCount: c.interaction_count, lastInteraction: c.last_interaction, removedAt,
          });
          markMemberLeft(c.zalo_user_id, removedAt);
          markCleanupPlanItem({ id: c.id, status: "removed", now: removedAt });
          setBotState(KICK_LOCK_KEY, String(removedAt), removedAt);
        })();
        currentItemId = undefined;
        actual++;
        throttle = true;
      }
    } catch (e) {
      const now = Date.now();
      const note = "Đã xoá " + actual + " thành viên. Lỗi: " + String(e);
      finishScanRun({ id: scanRunId, finishedAt: now, status: "failed", actualKicks: actual, note });
      if (currentItemId !== undefined) {
        markCleanupPlanItem({ id: currentItemId, status: "failed", error: String(e), now });
      }
      await maybeSendTelegram("❌ " + note + "\nGửi /retry để tiếp tục.");
      throw e;
    }
    const note = "Đã xoá " + actual + "/" + run.planned_kicks + " thành viên trong kế hoạch #" + scanRunId + ".";
    finishScanRun({
      id: scanRunId, finishedAt: Date.now(), status: "done",
      memberCount: countActiveMembers(), actualKicks: actual, note,
    });
    const names = listCleanupPlanItems(scanRunId)
      .filter((item) => item.status === "removed")
      .slice(0, 30)
      .map((item, i) => (i + 1) + ". " + (item.display_name || item.zalo_user_id) + " (" + item.interaction_count + ")");
    await maybeSendTelegram(["✅ " + note, ...names].join("\n"));
  } finally {
    releaseLock(KICK_LOCK_KEY);
  }
}

function printList(title: string, rows: CleanupCandidate[]): void {
  console.log(`[monthly-cleanup] ${title}: ${rows.length}`);
  for (const [idx, r] of rows.slice(0, 50).entries()) {
    console.log(
      `  ${idx + 1}. ${r.zalo_user_id} "${r.display_name}" ` +
        `count=${r.interaction_count} last=${fmtTs(r.last_interaction)} (${r.reason})`,
    );
  }
  if (rows.length > 50) {
    console.log(`  ... còn ${rows.length - 50} dòng`);
  }
}

function buildApprovalText(
  scanRunId: number,
  memberCount: number,
  plan: CleanupCandidate[],
  graceCount: number,
): string {
  const rows = plan
    .map(
      (x, i) =>
        `${i + 1}. ${x.display_name || x.zalo_user_id} | tương tác=${x.interaction_count} | ` +
        `lần cuối=${fmtTs(x.last_interaction)}`,
    )
    .join("\n");
  return (
    `📋 Kỳ dọn dẹp #${scanRunId}: dự kiến xoá ${plan.length} thành viên ít hoạt động nhất ` +
    `để đưa nhóm về ${runtimeConfig.targetMemberCount}.\n` +
    `Hiện có: ${memberCount}. Ân hạn kỳ này: ${graceCount}.\n` +
    `Bấm Duyệt để tiến hành, Huỷ để bỏ qua. Không phản hồi trong ` +
    `${runtimeConfig.approvalTimeoutHours}h sẽ tự huỷ.\n\n${rows}`
  );
}

/** Key lưu mốc gửi duyệt Telegram theo run (để tính timeout từ lúc gửi, không phải lúc tạo run). */
function approvalSentKey(scanRunId: number): string {
  return `approval_sent_at:${scanRunId}`;
}

function isApprovalTimedOut(run: ScanRunRow, now: number): boolean {
  const timeoutMs = runtimeConfig.approvalTimeoutHours * 60 * 60 * 1000;
  const sentRaw = getBotState(approvalSentKey(run.id));
  const sent = Number(sentRaw);
  return !Number.isSafeInteger(sent) || sent < run.started_at || sent > now ||
    !getBotState("approval_message:" + run.id) ||
    getBotState("approval_group:" + run.id) !== config.groupId || now - sent >= timeoutMs;
}

async function maybeSendTelegram(text: string): Promise<void> {
  if (!isTelegramEnabled() || config.dryRun) return;
  await sendTelegramText(text);
}
