import { parseEnv } from "node:util";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { getDb, getState, setState } from "./db";
import { CONFIG_DEFAULTS, CONFIG_KEYS, validateConfig, type ConfigField, type ConfigValues } from "./config-meta";

/**
 * Server-only: đọc/ghi config trong bot_state (DB). Metadata client-safe ở config-meta.ts.
 * Bot đọc các key 'cfg:*' này TRƯỚC khi fallback .env (xem bot/src/runtime-config.ts).
 */

/** Chỉ chuyển các tham số số học được hỗ trợ tới giao diện. */
export function readDefaults(): Record<ConfigField, number> {
  const file = path.resolve(process.cwd(), "../bot/.env");
  const env = existsSync(file) && typeof parseEnv === "function" ? parseEnv(readFileSync(file, "utf8")) : {};
  const defaults = { ...CONFIG_DEFAULTS };
  for (const field of Object.keys(CONFIG_KEYS) as ConfigField[]) {
    const key = CONFIG_KEYS[field].slice(4).toUpperCase();
    const v = process.env[key] ?? env[key];
    if (v?.trim() && !validateConfig(field, Number(v))) defaults[field] = Number(v);
  }
  return defaults;
}

function readNum(key: string): number | null {
  const v = getState(key);
  if (v === undefined || v.trim() === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

export function readConfig(): ConfigValues {
  return {
    targetMemberCount: readNum(CONFIG_KEYS.targetMemberCount),
    warmupDays: readNum(CONFIG_KEYS.warmupDays),
    maxKicksPerRun: readNum(CONFIG_KEYS.maxKicksPerRun),
    kickThrottleMs: readNum(CONFIG_KEYS.kickThrottleMs),
    zaloThrottleMs: readNum(CONFIG_KEYS.zaloThrottleMs),
    approvalTimeoutHours: readNum(CONFIG_KEYS.approvalTimeoutHours),
  };
}

/** Ghi 1 config sau khi validate. Trả lỗi (string) nếu không hợp lệ, null nếu OK. */
export function writeConfig(field: ConfigField, value: number | null): string | null {
  if (value === null) {
    getDb().prepare("DELETE FROM bot_state WHERE key = ?").run(CONFIG_KEYS[field]);
    return null;
  }
  const err = validateConfig(field, value);
  if (err) return err;
  setState(CONFIG_KEYS[field], String(value));
  return null;
}
