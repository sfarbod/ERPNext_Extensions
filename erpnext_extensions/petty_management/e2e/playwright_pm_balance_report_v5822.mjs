/**
 * v5.8.22 — Desk: PM Balance Report shared GL semantics + Holder Refresh balances.
 */
import { chromium } from "/tmp/e2e-npm/node_modules/playwright/index.mjs";
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { benchExecutePrep } from "../../e2e/e2e_playwright_db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREEN = path.join(__dirname, "screenshots", "pm_balance_report_v5822");
const BASE = process.env.FRAPPE_E2E_BASE_URL || "http://development.localhost:8000";
const PREP = "erpnext_extensions.petty_management.e2e.pm_balance_report_v5822_prep";

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

function prep(method, kwargs = null) {
  return benchExecutePrep(`${PREP}.${method}`, kwargs);
}

async function login(page, email, password) {
  await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded", timeout: 180000 });
  await page.waitForSelector("#login_email", { state: "visible", timeout: 180000 });
  await page.locator("#login_email").first().fill(email, { timeout: 60000 });
  await page.locator("#login_password, input[type='password']").first().fill(password, {
    timeout: 60000,
  });
  await page.locator('button[type="submit"]').first().click();
  await page.waitForFunction(
    () => {
      const u = window.frappe?.session?.user || window.frappe?.boot?.user?.name;
      return !!(u && u !== "Guest");
    },
    { timeout: 180000 }
  );
}

async function shot(page, name) {
  fs.mkdirSync(SCREEN, { recursive: true });
  const p = path.join(SCREEN, `${name}.png`);
  await page.screenshot({ path: p, fullPage: true });
  return p;
}

async function main() {
  const evidence = { scenarios: {}, screenshots: {} };
  const fx = prep("prepare_balance_audit_fixtures");
  evidence.fixtures = fx;
  assert(fx.report.party_gl_column, "report must show Employee Party GL Outstanding");
  assert(fx.refreshed.current_balance !== 1, "refresh must overwrite stale Total Available");

  const browser = await chromium.launch({
    headless: true,
    args: ["--disable-dev-shm-usage", "--no-sandbox"],
  });
  const context = await browser.newContext({
    locale: "en-US",
    viewport: { width: 1400, height: 900 },
  });
  const page = await context.newPage();
  try {
    await login(page, fx.user.email, fx.password || process.env.FRAPPE_E2E_PASSWORD || "admin");

    const reportUrl =
      `${BASE}/app/query-report/PM%20Balance%20Report` +
      `?company=${encodeURIComponent(fx.company)}`;
    await page.goto(reportUrl, { waitUntil: "domcontentloaded", timeout: 180000 });
    await page.waitForTimeout(4000);
    evidence.screenshots.report = await shot(page, "01_balance_report");
    const bodyText = await page.locator("body").innerText();
    evidence.scenarios.report_has_account_level = /Closing Employee Party GL Outstanding|Reconciliation Difference|Available for Settlement|Total Settled/i.test(
      bodyText
    );
    assert(
      evidence.scenarios.report_has_account_level,
      "Desk report should show redesigned GL / funding columns"
    );

    const holderUrl = `${BASE}/app/pm-holder/${encodeURIComponent(fx.holder)}`;
    await page.goto(holderUrl, { waitUntil: "domcontentloaded", timeout: 180000 });
    await page.waitForFunction(
      () => window.cur_frm?.doc?.doctype === "PM Holder" && !window.cur_frm.is_loading,
      { timeout: 180000 }
    );
    evidence.screenshots.holder = await shot(page, "02_holder_form");
    const btn = page.getByRole("button", { name: /Refresh balances/i }).first();
    await btn.click({ timeout: 60000 });
    await page.waitForTimeout(2500);
    evidence.screenshots.holder_refreshed = await shot(page, "03_holder_refreshed");
    const gl = await page.evaluate(() => Number(window.cur_frm?.doc?.account_gl_balance || 0));
    const avail = await page.evaluate(() => Number(window.cur_frm?.doc?.current_balance || 0));
    evidence.scenarios.holder_after_refresh = { gl, avail };
    assert(Math.abs(gl - Number(fx.live.account_gl_balance)) < 1.0, `GL mismatch ${gl}`);
    assert(
      Math.abs(avail - Number(fx.live.available_amount)) < 1.0,
      `Available mismatch ${avail}`
    );

    console.log(JSON.stringify({ ok: true, evidence }, null, 2));
    await browser.close();
    process.exit(0);
  } catch (err) {
    evidence.error = String(err);
    try {
      evidence.screenshots.failure = await shot(page, "99_failure");
    } catch (_e) {}
    console.log(JSON.stringify({ ok: false, evidence }, null, 2));
    await browser.close().catch(() => null);
    process.exit(1);
  }
}

main();
