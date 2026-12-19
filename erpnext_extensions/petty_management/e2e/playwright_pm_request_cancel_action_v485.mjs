/**
 * v4.8.5 — Cancel PM Request business action E2E.
 */
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import {
  benchExecute,
  getDocumentState,
  waitDocstatus,
  SITE,
} from "../../e2e/e2e_playwright_db.mjs";
import { runWithPlaywrightBrowser } from "./playwright_pm_harness.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREEN = path.join(__dirname, "screenshots", "pm_request_cancel_action_v485");
const TRACE = path.join(__dirname, "traces", "pm_request_cancel_action_v485.zip");
const BASE = process.env.FRAPPE_E2E_BASE_URL || "http://127.0.0.1:8001";

async function login(page, email, password) {
  await page.goto(`${BASE}/login`, {
    waitUntil: "domcontentloaded",
    timeout: 120000,
  });
  await page.fill("#login_email", email);
  await page.fill("#login_password", password);
  await page.click('button[type="submit"]');
  await page.waitForURL(/\/(app|desk)/, { timeout: 120000 });
}

async function shot(page, name) {
  fs.mkdirSync(SCREEN, { recursive: true });
  const p = path.join(SCREEN, `${name}.png`);
  await page.screenshot({ path: p, fullPage: true });
  return p;
}

async function openPmRequest(page, name) {
  await page.goto(`${BASE}/app/pm-request/${encodeURIComponent(name)}`, {
    waitUntil: "domcontentloaded",
    timeout: 120000,
  });
  await page.waitForFunction(
    (n) =>
      window.cur_frm?.doc?.doctype === "PM Request" &&
      window.cur_frm.doc.name === n &&
      !window.cur_frm.is_loading,
    name,
    { timeout: 180000 }
  );
  await page.evaluate(async () => {
    if (window.cur_frm?.trigger) {
      await window.cur_frm.trigger("setup_pm_request_toolbar");
    }
  });
  await page.waitForTimeout(1500);
}

async function visibleActionsButtonPresent(page) {
  return page.evaluate(() => {
    const btns = Array.from(document.querySelectorAll(".actions-btn-group button"));
    return btns.some((el) => {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
  });
}

async function openActionsMenu(page) {
  const opened = await page.evaluate(() => {
    const btns = Array.from(document.querySelectorAll(".actions-btn-group button"));
    const visible = btns.find((el) => {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0;
    });
    if (!visible) return false;
    visible.click();
    return true;
  });
  if (!opened) {
    throw new Error("Visible Actions button not found");
  }
  await page.waitForTimeout(250);
}

async function isCancelPmRequestVisible(page) {
  if (!(await visibleActionsButtonPresent(page))) {
    return false;
  }
  await openActionsMenu(page);
  const visible = await page.evaluate(() => {
    const items = document.querySelectorAll(
      ".actions-btn-group .dropdown-menu a, .actions-btn-group .dropdown-menu .dropdown-item, .actions-btn-group .dropdown-menu button, .es-menu .es-menu__item"
    );
    for (const el of items) {
      const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      if (/^Cancel PM Request$/i.test(t)) {
        return true;
      }
    }
    return false;
  });
  await page.keyboard.press("Escape").catch(() => null);
  return visible;
}

async function genericCancelVisible(page) {
  return page.evaluate(() => {
    const sec = document.querySelector(".page-actions .btn-secondary, .page-head .btn-secondary");
    if (!sec) return false;
    return /^Cancel$/i.test((sec.innerText || sec.textContent || "").trim());
  });
}

async function clickCancelPmRequest(page) {
  await openActionsMenu(page);
  const clicked = await page.evaluate(() => {
    const items = document.querySelectorAll(
      ".actions-btn-group .dropdown-menu.show .dropdown-item, .actions-btn-group .dropdown-menu .dropdown-item"
    );
    for (const el of items) {
      const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      if (/^Cancel PM Request$/i.test(t)) {
        el.click();
        return true;
      }
    }
    return false;
  });
  if (!clicked) {
    await page
      .locator(".actions-btn-group .dropdown-menu .dropdown-item")
      .filter({ hasText: /^Cancel PM Request$/i })
      .first()
      .click({ timeout: 30000 });
  }
  const modal = page.locator(".modal-dialog:visible").first();
  await modal.waitFor({ timeout: 60000 });
  await modal.locator("button.btn-modal-primary, button.btn-primary").first().click();
}

async function main() {
  fs.mkdirSync(SCREEN, { recursive: true });
  const results = [];

  try {
    await runWithPlaywrightBrowser(
      async ({ page }) => {
        const visible = benchExecute(
          "erpnext_extensions.petty_management.e2e.pm_request_cancel_action_v485_prep.prepare_cancel_action_visible"
        );
        await login(page, visible.user.email, visible.user.password);
        await openPmRequest(page, visible.pm_request);
        const beforeVisible = await isCancelPmRequestVisible(page);
        const genericBefore = await genericCancelVisible(page);
        await shot(page, "01_before_cancel_visible");
        results.push({
          test: "cancel_visible_unfunded",
          pass: beforeVisible === true && genericBefore === false,
          beforeVisible,
          genericBefore,
        });
        await clickCancelPmRequest(page);
        await waitDocstatus("PM Request", visible.pm_request, 2, { timeoutMs: 180000 });
        const after = getDocumentState("PM Request", visible.pm_request, [
          "docstatus",
          "status",
          "workflow_state",
        ]);
        await openPmRequest(page, visible.pm_request);
        const cancelledForm = await page.evaluate(() => ({
          name: window.cur_frm?.doc?.name || "",
          docstatus: window.cur_frm?.doc?.docstatus,
          status: window.cur_frm?.doc?.status || "",
        }));
        const cancelStillVisible = await isCancelPmRequestVisible(page);
        await shot(page, "02_after_cancel_success");
        results.push({
          test: "cancel_success",
          pass:
            after.docstatus === 2 &&
            after.status === "Cancelled" &&
            cancelledForm.docstatus === 2 &&
            cancelledForm.status === "Cancelled" &&
            cancelStillVisible === false,
          db: after,
          form: cancelledForm,
          cancelStillVisible,
        });

        const funded = benchExecute(
          "erpnext_extensions.petty_management.e2e.pm_request_cancel_action_v485_prep.prepare_cancel_action_hidden_funded"
        );
        const fundedDb = getDocumentState("PM Request", funded.pm_request, [
          "payment_status",
          "total_paid_amount",
          "remaining_to_pay",
        ]);
        await login(page, funded.user.email, funded.user.password);
        await openPmRequest(page, funded.pm_request);
        const fundedVisible = await isCancelPmRequestVisible(page);
        await shot(page, "03_partially_paid_cancel_hidden");
        results.push({
          test: "cancel_hidden_partially_paid",
          pass:
            fundedVisible === false && fundedDb.payment_status === "Partially Paid",
          fundedVisible,
          db: fundedDb,
        });

        const closed = benchExecute(
          "erpnext_extensions.petty_management.e2e.pm_request_cancel_action_v485_prep.prepare_cancel_action_hidden_closed"
        );
        await login(page, closed.user.email, closed.user.password);
        await openPmRequest(page, closed.pm_request);
        const closedVisible = await isCancelPmRequestVisible(page);
        await shot(page, "04_closed_cancel_hidden");
        results.push({
          test: "cancel_hidden_closed",
          pass: closedVisible === false,
          closedVisible,
        });

        const draftClr = benchExecute(
          "erpnext_extensions.petty_management.e2e.pm_request_cancel_action_v485_prep.prepare_cancel_action_hidden_draft_clearance"
        );
        const reservationBefore = draftClr.reservation || {};
        const peBefore = getDocumentState("Payment Entry", draftClr.payment_entry, ["docstatus"]);
        results.push({
          test: "reservation_blocks_pe_cancel",
          pass:
            draftClr.pe_cancel_blocked === true &&
            Number(draftClr.pe_docstatus) === 1 &&
            peBefore.docstatus === 1 &&
            Number(reservationBefore.reserved || 0) >= 4999.99 &&
            reservationBefore.clearance_exists === true,
          pe_cancel_blocked: draftClr.pe_cancel_blocked,
          pe_cancel_error: draftClr.pe_cancel_error,
          reservation: reservationBefore,
          payment_entry: peBefore,
          cancel_blockers: draftClr.cancel_blockers,
        });
        await login(page, draftClr.user.email, draftClr.user.password);
        await openPmRequest(page, draftClr.pm_request);
        const draftClrVisible = await isCancelPmRequestVisible(page);
        await shot(page, "05_draft_clearance_cancel_hidden");
        results.push({
          test: "cancel_hidden_draft_clearance",
          pass: draftClrVisible === false && Number(reservationBefore.reserved || 0) >= 4999.99,
          draftClrVisible,
          reservation: reservationBefore,
        });
        const cleanup = benchExecute(
          "erpnext_extensions.petty_management.e2e.pm_request_cancel_action_v485_prep.cleanup_cancel_action_draft_clearance",
          { pm_request: draftClr.pm_request, clearance: draftClr.clearance }
        );
        const peAfter = getDocumentState("Payment Entry", draftClr.payment_entry, ["docstatus"]);
        results.push({
          test: "draft_clearance_cleanup_releases_reservation",
          pass:
            cleanup.released === true &&
            Number(cleanup.after?.reserved || 0) <= 0.01 &&
            peAfter.docstatus === 1,
          cleanup,
          payment_entry: peAfter,
        });
      },
      {
        trace: true,
        tracePath: TRACE,
        context: {
          locale: "en-US",
          viewport: { width: 1600, height: 950 },
          extraHTTPHeaders: { "X-Frappe-Site-Name": SITE },
        },
      }
    );

    const failed = results.filter((r) => !r.pass);
    console.log(JSON.stringify({ ok: failed.length === 0, results }, null, 2));
    if (failed.length) {
      process.exitCode = 1;
    }
  } catch (err) {
    console.error(
      JSON.stringify(
        { ok: false, error: String(err && err.message ? err.message : err), results },
        null,
        2
      )
    );
    process.exitCode = 1;
  }
}

main();
