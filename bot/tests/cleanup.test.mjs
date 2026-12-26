import assert from "node:assert/strict";
import { after, beforeEach, test } from "node:test";
import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { Zalo } from "zca-js";

const dir = fs.mkdtempSync(path.join(os.tmpdir(), "zalo-test-"));
const vip = path.join(dir, "vip.json");
const env = path.join(dir, ".env");
const dryRun = (on) => fs.writeFileSync(env, on ? "DRY_RUN=1" : "DRY_RUN=0");
dryRun(false);
delete process.env.DRY_RUN;
Object.assign(process.env, {
  DOTENV_CONFIG_PATH: env, SQLITE_DB_PATH: ":memory:", GROUP_ID: "A", SESSION_DIR: dir,
  VIP_LIST_PATH: vip, TARGET_MEMBER_COUNT: "1", WARMUP_DAYS: "0", APPROVAL_TIMEOUT_HOURS: "48",
  TELEGRAM_BOT_TOKEN: "fake", TELEGRAM_CHAT_ID: "123", KICK_THROTTLE_MS: "1",
  MAX_KICKS_PER_RUN: "50", ZALO_THROTTLE_MS: "0", LISTENER_HEARTBEAT_MS: "0",
});

const db = await import("../src/db/index.ts");
const { runMonthlyCleanup, runTelegramPoll } = await import("../src/commands/monthly-cleanup.ts");
const { getGroupSnapshot } = await import("../src/zalo/client.ts");
const { runListener } = await import("../src/listener.ts");
const { sendApprovalMessage } = await import("../src/telegram.ts");
const { runtimeConfig } = await import("../src/runtime-config.ts");
const sql = db.getDb();
let group, removed, updates, sent, failLogin, failApproval, now;
const api = {
  listener: Object.assign(new EventEmitter(), { start() {} }),
  getListBoard: async () => ({ items: [] }),
  getGroupInfo: async () => group,
  removeUserFromGroup: async (id, groupId) => {
    removed.push([id, groupId]);
    return { errorMembers: [] };
  },
};
const login = async () => {
  if (failLogin) throw Error("simulated login error");
  return api;
};
Zalo.prototype.login = Zalo.prototype.loginQR = login;
globalThis.fetch = async (url, request) => {
  const body = JSON.parse(request.body);
  if (url.endsWith("/sendMessage")) {
    sent.push(body);
    if (body.reply_markup && failApproval) throw Error("simulated delivery error");
  }
  const result = url.endsWith("/getUpdates") ? updates.splice(0) : { message_id: 55 };
  return { ok: true, json: async () => ({ ok: true, result }) };
};
const realNow = Date.now;
Date.now = () => now;
after(() => {
  Date.now = realNow;
  sql.close();
  for (const name of [".env", "session.json", "login-status.json", "vip.json"]) {
    fs.rmSync(path.join(dir, name), { force: true });
  }
  fs.rmdirSync(dir);
});

beforeEach(() => {
  sql.exec("DELETE FROM cleanup_warnings; DELETE FROM removals; DELETE FROM cleanup_plan_items; DELETE FROM scan_runs; DELETE FROM interactions; DELETE FROM members; DELETE FROM bot_state;");
  now = new Date(2026, 5, 3, 9).getTime();
  failLogin = failApproval = false;
  removed = [];
  updates = [];
  sent = [];
  dryRun(false);
  fs.writeFileSync(vip, "[]");
  fs.writeFileSync(path.join(dir, "session.json"), "{}");
  group = {
    groupId: "A", totalMember: 2, creatorId: "owner", adminIds: [],
    currentMems: [{ id: "owner", dName: "Owner" }, { id: "user", dName: "User" }],
  };
  db.upsertMember({ zaloUserId: "user", now: now - 90 * 86400000 });
  db.logInteraction({ zaloUserId: "user", type: "message", ts: now - 86400000 });
  db.setBotState("first_cycle_skipped", "1", now);
});

async function plan() {
  await runMonthlyCleanup();
  return db.getLatestScanRunByStatus(["pending_approval"]).id;
}
function click(id, action = "approve", message_id = 55) {
  updates.push({ update_id: 1, callback_query: {
    id: "callback", data: "cleanup:" + action + ":" + id, message: { chat: { id: 123 }, message_id },
  } });
  return runTelegramPoll();
}
function retry() {
  updates.push({ update_id: 2, message: { chat: { id: 123 }, text: "/retry" } });
  return runTelegramPoll();
}

test("delivery failure never enters pending and cannot be retried or timed out into removal", async () => {
  failApproval = true;
  await assert.rejects(runMonthlyCleanup(), /delivery error/);
  const run = db.getLatestScanRunByStatus(["planned"]);
  assert.equal(db.getBotState("approval_sent_at:" + run.id), undefined);
  now += 49 * 3600000;
  await click(run.id);
  await retry();
  assert.deepEqual(removed, []);
});
test("legacy plan without proof of delivery is cancelled", async () => {
  const id = await plan();
  db.deleteBotState("approval_message:" + id);
  await click(id);
  assert.equal(db.getScanRun(id).status, "cancelled");
  assert.deepEqual(removed, []);
});
test("timeout cancels before reading late approval", async () => {
  const id = await plan();
  now += 48 * 3600000;
  await click(id);
  assert.equal(db.getScanRun(id).status, "cancelled");
  assert.equal(db.listCleanupPlanItems(id)[0].status, "skipped");
  assert.deepEqual(removed, []);
});
test("only matching approval executes, once", async () => {
  const id = await plan();
  await click(id, "approve", 1234);
  assert.deepEqual(removed, []);
  await click(id);
  await click(id);
  assert.deepEqual(removed, [["user", "A"]]);
  assert.equal(db.getScanRun(id).actual_kicks, 1);
});
test("cancel is final", async () => {
  const id = await plan();
  await click(id, "cancel");
  await click(id);
  assert.equal(db.getScanRun(id).status, "cancelled");
  assert.deepEqual(removed, []);
});
test("DRY_RUN blocks approval of old plans", async () => {
  const id = await plan();
  dryRun(true);
  await click(id);
  assert.deepEqual(removed, []);
});
test("login error is retryable only after real approval and outside dry-run", async () => {
  const id = await plan();
  failLogin = true;
  await assert.rejects(click(id), /login error/);
  assert.equal(db.getScanRun(id).status, "failed");
  assert.equal(db.getBotState("cleanup_kick_lock"), undefined);
  failLogin = false;
  dryRun(true);
  await retry();
  assert.deepEqual(removed, []);
  dryRun(false);
  await retry();
  assert.equal(db.getScanRun(id).status, "done");
  assert.deepEqual(removed, [["user", "A"]]);
});
for (const [label, change] of Object.entries({
  vip: () => fs.writeFileSync(vip, '["user"]'),
  admin: () => group.adminIds.push("user"),
  rejoined: () => db.upsertMember({ zaloUserId: "user", now, joinedAt: now }),
  target: () => db.setBotState("cfg:target_member_count", "2", now),
  left: () => { group.currentMems.pop(); group.totalMember--; },
})) {
  test("recheck before removal: " + label, async () => {
    const id = await plan();
    change();
    await click(id);
    assert.deepEqual(removed, []);
    assert.equal(db.listCleanupPlanItems(id)[0].status, "skipped");
  });
}
test("bad VIP input aborts planning without sending approval", async () => {
  fs.writeFileSync(vip, JSON.stringify([null]));
  await assert.rejects(runMonthlyCleanup(), /VIP/);
  assert.ok(db.getLatestScanRunByStatus(["skipped"]));
  assert.equal(sent.some((message) => message.reply_markup), false);
  assert.deepEqual(removed, []);
});
test("malformed or missing VIP blocks approval and retry", async () => {
  const id = await plan();
  fs.writeFileSync(vip, "{");
  await assert.rejects(click(id));
  fs.unlinkSync(vip);
  await assert.rejects(retry());
  assert.deepEqual(removed, []);
});
test("DRY_RUN changed during a batch stops the next removal", async (t) => {
  group.totalMember++;
  group.currentMems.push({ id: "second", dName: "Two" });
  db.upsertMember({ zaloUserId: "second", now: now - 90 * 86400000 });
  db.logInteraction({ zaloUserId: "second", type: "message", ts: now });
  const id = await plan();
  t.mock.method(api, "removeUserFromGroup", async (user, groupId) => {
    removed.push([user, groupId]);
    dryRun(true);
    return { errorMembers: [] };
  });
  await assert.rejects(click(id), /DRY_RUN/);
  assert.equal(removed.length, 1);
  assert.equal(db.getScanRun(id).status, "failed");
  assert.equal(db.getScanRun(id).actual_kicks, 1);
});
test("no QR wait when session disappears after planning", async () => {
  const id = await plan();
  fs.unlinkSync(path.join(dir, "session.json"));
  await assert.rejects(click(id), /dashboard/);
  assert.equal(db.getScanRun(id).status, "failed");
  assert.deepEqual(removed, []);
});
test("dry runs do not spend first cycle or grace, repeating same month preserves grace", async () => {
  db.deleteBotState("first_cycle_skipped");
  dryRun(true);
  await runMonthlyCleanup();
  assert.equal(db.getBotState("first_cycle_skipped"), undefined);
  sql.exec("DELETE FROM interactions");
  db.setBotState("first_cycle_skipped", "1", now);
  await runMonthlyCleanup();
  assert.equal(db.hasCleanupWarning("user"), false);
  dryRun(false);
  await runMonthlyCleanup();
  await runMonthlyCleanup();
  assert.equal(db.hasCleanupWarning("user"), true);
  assert.equal(db.getLatestScanRunByStatus(["pending_approval"]), undefined);
  now += 32 * 86400000;
  assert.ok(await plan());
});
test("partial membership response aborts sync, failed profile lookup retains IDs", async () => {
  group.currentMems.pop();
  await assert.rejects(runMonthlyCleanup(), /không đầy đủ/);
  assert.equal(db.getMember("user").is_active, 1);
  group.memVerList = ["owner_0", "user_1"];
  const snap = await getGroupSnapshot({ ...api, getGroupMembersInfo: async () => { throw Error("offline"); } }, "A");
  assert.deepEqual(snap.members.map((m) => m.id), ["owner", "user"]);
});
test("foreign group events ignored, matching leave applied", async (t) => {
  t.mock.method(globalThis, "setInterval", () => 0);
  await runListener();
  const leave = (threadId) => api.listener.emit("group_event", {
    threadId, type: "leave", data: { updateMembers: [{ id: "user" }] },
  });
  leave("B");
  assert.equal(db.getMember("user").is_active, 1);
  leave("A");
  assert.equal(db.getMember("user").is_active, 0);
});
test("live throttle uses DB override", () => {
  db.setBotState("cfg:zalo_throttle_ms", "3500", now);
  assert.equal(runtimeConfig.zaloThrottleMs, 3500);
});
test("large plans split before presenting approval button", async () => {
  await sendApprovalMessage({ scanRunId: 8, text: "name".repeat(750) + "\n" + "more".repeat(750) });
  assert.equal(sent.length, 2);
  assert.ok(!sent[0].reply_markup && sent[1].reply_markup);
});
