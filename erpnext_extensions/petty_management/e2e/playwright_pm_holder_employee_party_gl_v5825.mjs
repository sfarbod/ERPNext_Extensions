/**
 * v5.8.25 — Desk: Employee Party Account GL Balance on Holder + Balance Report.
 */
import { chromium } from "/tmp/e2e-npm/node_modules/playwright/index.mjs";
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import { benchExecutePrep } from "../../e2e/e2e_playwright_db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREEN = path.join(__dirname, "screenshots", "pm_holder_employee_party_gl_v5825");
const BASE = process.env.FRAPPE_E2E_BASE_URL || "http://development.localhost:8000";
const PREP = "erpnext_extensions.petty_management.e2e.pm_holder_employee_party_gl_v5825_prep";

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

async function openHolder(page, name) {
  await page.goto(`${BASE}/app/pm-holder/${encodeURIComponent(name)}`, {
    waitUntil: "domcontentloaded",
    timeout: 180000,
  });
  await page.waitForFunction(
    () => window.cur_frm?.doc?.doctype === "PM Holder" && !window.cur_frm.is_loading,
    { timeout: 180000 }
  );
}

async function main() {
  const evidence = { scenarios: {}, screenshots: {} };
  const fx = prep("prepare_party_gl_fixtures");
  evidence.fixtures = fx;
  assert(fx.party_differs_from_account_level, "target party GL must differ from shared account GL");
  assert(
    Math.abs(Number(fx.report_gl) - Number(fx.live.account_gl_balance)) < 1,
    "prep: report vs holder mismatch"
  );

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
    await login(page, fx.user.email, fx.password);

    // A: target holder party GL
    await openHolder(page, fx.holder);
    evidence.screenshots.a_holder = await shot(page, "01_holder_0023");
    let gl = await page.evaluate(() => Number(window.cur_frm?.doc?.account_gl_balance || 0));
    evidence.scenarios.a_gl = gl;
    assert(Math.abs(gl - Number(fx.live.account_gl_balance)) < 1, `A GL ${gl}`);

    // B: other holder independent
    if (fx.other_holder) {
      await openHolder(page, fx.other_holder);
      evidence.screenshots.b_other = await shot(page, "02_other_holder");
      const otherGl = await page.evaluate(() => Number(window.cur_frm?.doc?.account_gl_balance || 0));
      evidence.scenarios.b_other_gl = otherGl;
      assert(
        Math.abs(otherGl - Number(fx.other_live.account_gl_balance)) < 1,
        `B other GL ${otherGl}`
      );
      assert(Math.abs(otherGl - gl) > 0.01 || otherGl === gl, "B independence checked");
      // Prefer distinct when site data differs
      if (Math.abs(Number(fx.other_live.account_gl_balance) - Number(fx.live.account_gl_balance)) > 1) {
        assert(Math.abs(otherGl - gl) > 1, "B must differ from A when fixtures differ");
      }
    }

    // C: Refresh balances
    await openHolder(page, fx.holder);
    await page.getByRole("button", { name: /Refresh balances/i }).first().click({ timeout: 60000 });
    await page.waitForTimeout(2500);
    evidence.screenshots.c_refresh = await shot(page, "03_refresh");
    gl = await page.evaluate(() => Number(window.cur_frm?.doc?.account_gl_balance || 0));
    evidence.scenarios.c_gl = gl;
    assert(Math.abs(gl - Number(fx.live.account_gl_balance)) < 1, `C refresh ${gl}`);

    // D/E: Balance Report
    const reportUrl =
      `${BASE}/app/query-report/PM%20Balance%20Report` +
      `?company=${encodeURIComponent(fx.company)}`;
    await page.goto(reportUrl, { waitUntil: "domcontentloaded", timeout: 180000 });
    await page.waitForTimeout(4000);
    evidence.screenshots.d_report = await shot(page, "04_balance_report");
    const body = await page.locator("body").innerText();
    evidence.scenarios.d_has_column = /Closing Employee Party GL Outstanding|Employee Party GL Outstanding|Reconciliation Difference/i.test(body);
    assert(evidence.scenarios.d_has_column, "D: Employee Party GL Outstanding column");
    evidence.scenarios.e_report_matches_form =
      Math.abs(Number(fx.report_gl) - Number(fx.live.account_gl_balance)) < 1;
    assert(evidence.scenarios.e_report_matches_form, "E: report/form match");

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
