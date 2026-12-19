/**
 * v4.6.8 — PM Request cancel / delete Desk eligibility E2E.
 */
import { chromium } from "/tmp/e2e-npm/node_modules/playwright/index.mjs";
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import {
  benchExecute,
  getDocumentState,
  waitDocstatus,
  SITE,
} from "../../e2e/e2e_playwright_db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREEN = path.join(__dirname, "screenshots", "pm_request_cancel_delete");
const TRACE = path.join(__dirname, "traces", "pm_request_cancel_delete.zip");
const BASE =
  process.env.FRAPPE_E2E_BASE_URL || "http://127.0.0.1:8001";

async function login(page, email, password) {
  await page.goto(`${BASE}/login`, {
    waitUntil: "domcontentloaded",
    timeout: 120000,
  });
  await page.fill("#login_email", email);
  await page.fill("#login_password", password);
  await page.click('button[type="submit"]');
  await page.waitForURL(/\/(app|desk)/, { timeout: 120000 });
  await page.waitForFunction(
    (expected) => window.frappe?.boot?.sitename === expected,
    SITE,
    { timeout: 60000 }
  ).catch(() => {});
}

async function shot(page, name) {
  fs.mkdirSync(SCREEN, { recursive: true });
  const p = path.join(SCREEN, `${name}.png`);
  await page.screenshot({ path: p, fullPage: true });
  return p;
}

async function openPmRequest(page, name) {
  await page.goto(`${BASE}/desk/pm-request/${encodeURIComponent(name)}`, {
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
  await page.waitForFunction(
    () => !!window.cur_frm?._pm_action_flags,
    null,
    { timeout: 60000 }
  );
  await page.waitForTimeout(500);
}

function actionLabel(el) {
  const named =
    el.querySelector?.(".menu-item-label, .es-menu__label") ||
    null;
  return ((named ? named.textContent : el.innerText || el.textContent) || "")
    .replace(/\s+/g, " ")
    .trim();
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

async function isActionsItemAvailable(page, label) {
  if (!(await visibleActionsButtonPresent(page))) {
    return false;
  }
  await openActionsMenu(page);
  const found = await page.evaluate((wanted) => {
    const re = new RegExp(`^${wanted}$`, "i");
    const labelOf = (el) => {
      const named = el.querySelector(".menu-item-label, .es-menu__label");
      return ((named ? named.textContent : el.innerText || el.textContent) || "")
        .replace(/\s+/g, " ")
        .trim();
    };
    const items = document.querySelectorAll(
      ".actions-btn-group .dropdown-menu a, .actions-btn-group .dropdown-menu .dropdown-item, .actions-btn-group .dropdown-menu button, .es-menu .es-menu__item"
    );
    for (const el of items) {
      if (re.test(labelOf(el))) return true;
    }
    return false;
  }, label);
  await page.keyboard.press("Escape").catch(() => null);
  return found;
}

async function isToolbarButtonAvailable(page, label) {
  return page.evaluate((wanted) => {
    const re = new RegExp(`^${wanted}$`, "i");
    const buttons = Array.from(
      document.querySelectorAll(".page-head button, .page-actions button, .custom-actions button")
    );
    return buttons.some((el) => {
      const style = window.getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden") return false;
      const rect = el.getBoundingClientRect();
      if (!(rect.width > 0 && rect.height > 0)) return false;
      const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      return re.test(text);
    });
  }, label);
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

async function clickActionsItem(page, label) {
  await openActionsMenu(page);
  const clicked = await page.evaluate((text) => {
    const re = new RegExp(`^${text}$`, "i");
    const labelOf = (el) => {
      const named = el.querySelector(".menu-item-label, .es-menu__label");
      return ((named ? named.textContent : el.innerText || el.textContent) || "")
        .replace(/\s+/g, " ")
        .trim();
    };
    const items = document.querySelectorAll(
      ".actions-btn-group .dropdown-menu a, .actions-btn-group .dropdown-menu .dropdown-item, .actions-btn-group .dropdown-menu button"
    );
    for (const el of items) {
      if (re.test(labelOf(el))) {
        el.click();
        return true;
      }
    }
    for (const el of document.querySelectorAll(".es-menu .es-menu__item")) {
      if (re.test(labelOf(el))) {
        el.click();
        return true;
      }
    }
    return false;
  }, label);
  if (!clicked) {
    throw new Error(`Actions item not found: ${label}`);
  }
}

async function clickCancel(page) {
  await clickActionsItem(page, "Cancel PM Request");
}

async function clickDelete(page) {
  await clickActionsItem(page, "Delete PM Request");
}

async function confirmPrimary(page) {
  const modal = page.locator(".modal-dialog:visible").first();
  await modal.waitFor({ timeout: 60000 });
  await modal.locator("button.btn-modal-primary, button.btn-primary").first().click();
}

async function main() {
  fs.mkdirSync(SCREEN, { recursive: true });
  fs.mkdirSync(path.dirname(TRACE), { recursive: true });

  const results = [];
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    locale: "en-US",
    viewport: { width: 1600, height: 950 },
    extraHTTPHeaders: { "X-Frappe-Site-Name": SITE },
  });
  await context.tracing.start({ screenshots: true, snapshots: true });
  const page = await context.newPage();

  try {
    await login(
      page,
      process.env.FRAPPE_E2E_USER || "Administrator",
      process.env.FRAPPE_E2E_PASSWORD
    );

    // 1) Eligible cancel
    const unfunded = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_unfunded_for_cancel"
    );
    await openPmRequest(page, unfunded.pm_request);
    await shot(page, "01_unfunded_before_cancel");
    await clickCancel(page);
    await confirmPrimary(page);
    await waitDocstatus("PM Request", unfunded.pm_request, 2, { timeoutMs: 180000 });
    const afterCancel = getDocumentState("PM Request", unfunded.pm_request, [
      "docstatus",
      "status",
      "workflow_state",
    ]);
    results.push({
      test: "cancel_eligible_unfunded",
      pass:
        afterCancel.docstatus === 2 &&
        afterCancel.status === "Cancelled" &&
        afterCancel.workflow_state === unfunded.workflow_state,
      db: afterCancel,
    });

    // 2) Blocked cancel (funded): Cancel is unavailable; do not click it.
    const funded = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_funded_for_cancel_block"
    );
    await openPmRequest(page, funded.pm_request);
    const fundedCancelAvailable = await isActionsItemAvailable(page, "Cancel PM Request");
    const fundedCloseAvailable = await isToolbarButtonAvailable(page, "Close PM Request");
    const fundedFlags = await page.evaluate(() => window.cur_frm?._pm_action_flags || {});
    const stillSub = getDocumentState("PM Request", funded.pm_request, [
      "docstatus",
      "status",
      "payment_status",
    ]);
    const fundedPe = getDocumentState("Payment Entry", funded.payment_entry, ["docstatus"]);
    const closeExpected = fundedFlags.can_close_pm_request === true;
    results.push({
      test: "cancel_blocked_funded",
      pass:
        fundedCancelAvailable === false &&
        fundedFlags.can_cancel_pm_request === false &&
        (!closeExpected || fundedCloseAvailable === true) &&
        stillSub.docstatus === 1 &&
        fundedPe.docstatus === 1,
      cancelAvailable: fundedCancelAvailable,
      closeAvailable: fundedCloseAvailable,
      closeExpected,
      flags: {
        can_cancel_pm_request: fundedFlags.can_cancel_pm_request,
        can_close_pm_request: fundedFlags.can_close_pm_request,
      },
      db: stillSub,
      payment_entry: fundedPe,
    });
    await shot(page, "02_funded_cancel_blocked");

    // 3) After PE cancel → Request cancel OK
    const afterPe = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_after_pe_cancel_for_request_cancel"
    );
    await openPmRequest(page, afterPe.pm_request);
    await clickCancel(page);
    await confirmPrimary(page);
    await waitDocstatus("PM Request", afterPe.pm_request, 2, { timeoutMs: 180000 });
    results.push({
      test: "cancel_after_pe_cancel",
      pass: getDocumentState("PM Request", afterPe.pm_request, ["docstatus"]).docstatus === 2,
    });

    // 4) Delete clean cancelled
    const cleanDel = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_cancelled_clean_for_delete"
    );
    await openPmRequest(page, cleanDel.pm_request);
    await clickDelete(page);
    await confirmPrimary(page);
    await page.waitForTimeout(4000);
    const gone = getDocumentState("PM Request", cleanDel.pm_request, ["name"]);
    results.push({
      test: "delete_clean_cancelled",
      pass: !gone.exists,
      db: gone,
    });

    // 5) Delete blocked — PE history
    const peHist = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_cancelled_with_pe_history_for_delete_block"
    );
    await openPmRequest(page, peHist.pm_request);
    const peHistDeleteAvailable = await isActionsItemAvailable(page, "Delete PM Request");
    const stillThere = getDocumentState("PM Request", peHist.pm_request, ["docstatus"]);
    results.push({
      test: "delete_blocked_pe_history",
      pass: peHistDeleteAvailable === false && stillThere.exists && stillThere.docstatus === 2,
      deleteAvailable: peHistDeleteAvailable,
      db: stillThere,
    });

    // 6) Draft delete clean
    const draft = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_clean_draft_for_delete"
    );
    await openPmRequest(page, draft.pm_request);
    const draftDeleteAction = await isActionsItemAvailable(page, "Delete PM Request");
    if (draftDeleteAction) {
      await clickDelete(page);
      await confirmPrimary(page);
    } else {
      const menuOpened = await page.evaluate(() => {
        const btns = Array.from(document.querySelectorAll(".menu-btn-group button"));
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
      if (!menuOpened) {
        throw new Error("Draft PM Request Menu button not found");
      }
      await page.waitForTimeout(300);
      const deleted = await page.evaluate(() => {
        const exactDelete = (value) => /^Delete$/i.test((value || "").replace(/\s+/g, " ").trim());
        for (const el of document.querySelectorAll(".es-menu .es-menu__item")) {
          const label = el.querySelector(".es-menu__label");
          if (exactDelete(label ? label.textContent : "")) {
            el.click();
            return true;
          }
        }
        for (const el of document.querySelectorAll(
          ".menu-btn-group .dropdown-menu a, .menu-btn-group .dropdown-menu .dropdown-item"
        )) {
          const li = el.closest("li");
          if (li && (li.style.display === "none" || getComputedStyle(li).display === "none")) {
            continue;
          }
          const label = el.querySelector(".menu-item-label");
          if (exactDelete(label ? label.textContent : "")) {
            el.click();
            return true;
          }
        }
        return false;
      });
      if (!deleted) {
        throw new Error("Draft PM Request Delete action not found");
      }
      await confirmPrimary(page);
    }
    await page.waitForTimeout(4000);
    const draftGone = getDocumentState("PM Request", draft.pm_request, ["name"]);
    results.push({
      test: "delete_clean_draft",
      pass: !draftGone.exists,
      db: draftGone,
    });

    // 7) Multi-payment partial funding — cancel blocked
    const multi = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_multi_pe_partial_for_cancel_block"
    );
    await openPmRequest(page, multi.pm_request);
    const multiCancelAvailable = await isActionsItemAvailable(page, "Cancel PM Request");
    const multiStill = getDocumentState("PM Request", multi.pm_request, ["docstatus"]);
    const multiPe = getDocumentState("Payment Entry", multi.payment_entry_submitted, ["docstatus"]);
    results.push({
      test: "cancel_blocked_multi_pe_partial",
      pass:
        multiCancelAvailable === false &&
        multiStill.docstatus === 1 &&
        Number(multi.total_paid_amount) > 0 &&
        multiPe.docstatus === 1,
      cancelAvailable: multiCancelAvailable,
      db: multiStill,
      payment_entry: multiPe,
    });

    // 8) Delete blocked — Clearance history
    const clrHist = benchExecute(
      "erpnext_extensions.petty_management.e2e.pm_request_cancel_delete_prep.prepare_cancelled_with_clearance_history_for_delete_block"
    );
    await openPmRequest(page, clrHist.pm_request);
    const clrDeleteAvailable = await isActionsItemAvailable(page, "Delete PM Request");
    const clrStill = getDocumentState("PM Request", clrHist.pm_request, ["docstatus"]);
    results.push({
      test: "delete_blocked_clearance_history",
      pass: clrDeleteAvailable === false && clrStill.exists && clrStill.docstatus === 2,
      deleteAvailable: clrDeleteAvailable,
      db: clrStill,
    });

    await shot(page, "99_final");
    const failed = results.filter((r) => !r.pass);
    console.log(JSON.stringify({ ok: failed.length === 0, results }, null, 2));
    if (failed.length) {
      process.exitCode = 1;
    }
  } catch (err) {
    try {
      await shot(page, "99_failure");
    } catch {
      /* ignore */
    }
    console.error(JSON.stringify({ ok: false, error: String(err && err.message ? err.message : err), results }, null, 2));
    process.exitCode = 1;
  } finally {
    try {
      await context.tracing.stop({ path: TRACE });
    } catch {
      /* ignore */
    }
    await browser.close();
  }
}

main();
