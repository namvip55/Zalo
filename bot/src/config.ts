import fs from "node:fs";
import dotenv from "dotenv";
import path from "node:path";

const envPath = process.env.DOTENV_CONFIG_PATH || ".env";
const dryRunFromFile = process.env.DRY_RUN === undefined && fs.existsSync(envPath);
dotenv.config({ path: envPath });

/**
 * Đọc + validate cấu hình từ env (.env). Mọi số liệu nghiệp vụ (965, warmup 30 ngày,
 * throttle) đến từ đây — KHÔNG hardcode rải rác trong code.
 */

function readInt(name: string, fallback: number, min = 0, max = Number.MAX_SAFE_INTEGER): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  const n = Number(raw);
  if (!Number.isSafeInteger(n) || n < min || n > max) {
    throw new Error(`Env ${name} phải là số nguyên trong khoảng ${min}–${max}, nhận được: "${raw}"`);
  }
  return n;
}

function readBool(name: string, fallback: boolean): boolean {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  if (/^(1|true)$/i.test(raw.trim())) return true;
  if (/^(0|false)$/i.test(raw.trim())) return false;
  throw new Error("Env " + name + " phải là 0, 1, true hoặc false.");
}

const sessionDir = process.env.SESSION_DIR?.trim() || "./data";

export const config = {
  /** ID group Zalo cần quản lý. Lấy bằng lệnh `list-groups`. */
  groupId: process.env.GROUP_ID?.trim() || "",

  /** Số thành viên muốn giữ lại sau mỗi kỳ (brainstorm: 965). */
  targetMemberCount: readInt("TARGET_MEMBER_COUNT", 965, 1, 100000),

  /** Đường dẫn file SQLite. */
  dbPath: process.env.SQLITE_DB_PATH?.trim() || "./data/bot.db",

  /** Thư mục lưu session đăng nhập Zalo. */
  sessionDir,
  /** Session tài khoản co-admin (dùng cho mọi lệnh). */
  sessionPath: path.join(sessionDir, "session.json"),

  /** Số ngày làm nóng trước khi được phép kick (brainstorm: 30). */
  warmupDays: readInt("WARMUP_DAYS", 30),

  /** Một lượt xoá có thể kéo dài nhiều phút. Đọc lại công tắc dừng trước từng lần xoá. */
  get dryRun(): boolean {
    if (readBool("DRY_RUN", true)) return true;
    if (!dryRunFromFile) return false;
    const current = dotenv.parse(fs.readFileSync(envPath)).DRY_RUN;
    return !/^(0|false)$/i.test(current?.trim() ?? "");
  },

  /** Nghỉ giữa mỗi lần gọi Zalo nặng (ms) — chống flag. */
  zaloThrottleMs: readInt("ZALO_THROTTLE_MS", 1500),

  /** In heartbeat listener mỗi N ms. 0 = tắt. */
  listenerHeartbeatMs: readInt("LISTENER_HEARTBEAT_MS", 60_000),

  /** Log mỗi N event message/reaction nhận được. 1 = log từng event, 0 = tắt. */
  listenerEventLogEvery: readInt("LISTENER_EVENT_LOG_EVERY", 1),

  /** Cho phép zca-js emit event do chính tài khoản bot gửi để lưu và tính interaction. */
  zaloSelfListen: readBool("ZALO_SELF_LISTEN", true),

  /** Trần số member xoá trong một kỳ cleanup (brainstorm: 50). */
  maxKicksPerRun: readInt("MAX_KICKS_PER_RUN", 50, 1, 1000),

  /** Nghỉ giữa mỗi lần kick thật (brainstorm: 2 phút). */
  kickThrottleMs: readInt("KICK_THROTTLE_MS", 120_000),

  /** File JSON danh sách trắng: [{"id":"...", "note":"..."}] hoặc ["id"]. */
  vipListPath: process.env.VIP_LIST_PATH?.trim() || "./data/vip-list.json",

  /** Cho phép command cleanup-warn gửi cảnh báo vào group. DRY_RUN=1 vẫn chặn gửi. */
  sendGroupWarnings: readBool("SEND_GROUP_WARNINGS", false),

  /** Telegram bot token để duyệt cleanup. Rỗng = fallback CLI/dry-run. */
  telegramBotToken: process.env.TELEGRAM_BOT_TOKEN?.trim() || "",

  /** Telegram chat id admin nhận approval/report. */
  telegramChatId: process.env.TELEGRAM_CHAT_ID?.trim() || "",

  /** Timeout chờ duyệt cleanup qua Telegram (brainstorm: 48h). */
  approvalTimeoutHours: readInt("APPROVAL_TIMEOUT_HOURS", 48, 1, 240),
} as const;

export type AppConfig = typeof config;
