/**
 * PM Request multi-PE + Close E2E (architecture v2.1).
 * DB-first: submitted Payment Entry docstatus verified from DB.
 */
import { chromium } from "/tmp/e2e-npm/node_modules/playwright/index.mjs";
import fs from "fs";
import path from "path";
import { fileURLToPath } from "url";
import {
  benchExecute,
  getDocumentState,
} from "../../e2e/e2e_playwright_db.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCREEN = path.join(__dirname, "screenshots", "pm_multi_pe");
const TRACE_DIR = path.join(__dirname, "trace", "pm_multi_pe");
const BASE =
  process.env.FRAPPE_E2E_BASE_URL || "http://development.localhost:8000";

function bench(method) {
  return benchExecute(method);
}

async function login(page) {
  await page.goto(`${BASE}/login`, {
    waitUntil: "domcontentloaded",
    timeout: 120000,
  });
  await page.fill(
    "#login_email",
    process.env.FRAPPE_E2E_USER || "Administrator"
  );
  await page.fill(
    "#login_password",
    process.env.FRAPPE_E2E_PASSWORD
  );
  await page.click('button[type="submit"]');
  await page.waitForURL(/\/(app|desk)/, { timeout: 120000 });
}

async function shot(page, name) {
  fs.mkdirSync(SCREEN, { recursive: true });
  const p = path.join(SCREEN, `${name}.png`);
  await page.screenshot({ path: p, fullPage: true });
  return p;
}

async function waitPmRequestForm(page, name) {
  await page.waitForFunction(
    (expected) =>
      window.cur_frm?.doc?.doctype === "PM Request" &&
      window.cur_frm.doc.name === expected &&
      window.cur_frm.cscript?.is_onload === false,
    name,
    { timeout: 180000 }
  );
}

async function waitPmToolbarSettled(page, name) {
  await waitPmRequestForm(page, name);
  await page.waitForFunction(
    (expected) => {
      const frm = window.cur_frm;
      const flags = frm?._pm_action_flags;
      if (
        frm?.doc?.doctype !== "PM Request" ||
        frm.doc.name !== expected ||
        !flags ||
        typeof flags.can_reject !== "boolean"
      ) {
        return false;
      }
      const visibleLabel = (label) =>
        Array.from(
          document.querySelectorAll(".page-head button, .page-actions button")
        ).some((el) => {
          const text = (el.innerText || el.textContent || "")
            .replace(/\s+/g, " ")
            .trim();
          if (text !== label) {
            return false;
          }
          const rect = el.getBoundingClientRect();
          return (
            rect.width > 0 &&
            rect.height > 0 &&
            !el.closest(".hide")
          );
        });
      const expectActions = Boolean(
        flags.can_reject ||
          flags.can_cancel_pm_request ||
          flags.can_delete_pm_request
      );
      return (
        Boolean(flags.can_create_payment_entry) ===
          visibleLabel("Create Payment Entry") &&
        Boolean(flags.can_close_pm_request) ===
          visibleLabel("Close PM Request") &&
        expectActions === visibleLabel("Actions")
      );
    },
    name,
    { timeout: 90000 }
  );
}

async function inspectActionsUi(page) {
  const buttons = page.getByRole("button", { name: /^Actions$/i });
  const total = await buttons.count();
  const visible = [];
  for (let i = 0; i < total; i += 1) {
    const btn = buttons.nth(i);
    if (await btn.isVisible()) {
      visible.push({
        index: i,
        text: ((await btn.innerText()) || "").replace(/\s+/g, " ").trim(),
      });
    }
  }
  const groups = await page.evaluate(() => {
    const pageHead =
      document.querySelector(".page-container:not(.hide) .page-head") ||
      document.querySelector(".page-head") ||
      document;
    const actionGroups = Array.from(
      pageHead.querySelectorAll(".actions-btn-group")
    ).map((el) => {
      const rect = el.getBoundingClientRect();
      return {
        className: el.className,
        hidden: el.classList.contains("hide") || rect.width === 0 || rect.height === 0,
      };
    });
    const innerActions = Array.from(
      pageHead.querySelectorAll(".inner-group-button")
    ).filter((el) => /^Actions$/i.test((el.textContent || "").trim())).length;
    return {
      groupCount: actionGroups.length,
      visibleGroupCount: actionGroups.filter((g) => !g.hidden).length,
      innerActions,
      groups: actionGroups,
    };
  });
  return {
    total,
    visibleCount: visible.length,
    visible,
    ...groups,
  };
}

async function visibleToolbarButtons(page) {
  const labels = ["Create Payment Entry", "Close PM Request", "Actions"];
  const visible = {};
  for (const label of labels) {
    const btn = page.getByRole("button", { name: new RegExp(`^${label}$`, "i") });
    const count = await btn.count();
    let shown = 0;
    for (let i = 0; i < count; i += 1) {
      if (await btn.nth(i).isVisible()) {
        shown += 1;
      }
    }
    visible[label] = shown;
  }
  return visible;
}

async function openVisibleActionsMenu(page) {
  const actions = page
    .getByRole("button", { name: /^Actions$/i })
    .filter({ visible: true });
  if ((await actions.count()) !== 1) {
    return { opened: false, items: [] };
  }
  await actions.first().click();
  const menu = page.locator(".es-menu[role='menu']");
  await menu.waitFor({ state: "visible", timeout: 15000 });
  const items = (await menu.getByRole("menuitem").allInnerTexts()).map((t) =>
    t.replace(/\s+/g, " ").trim()
  );
  return { opened: true, items };
}

async function actionFlags(page) {
  return page.evaluate(async () => {
    const r = await frappe.call({
      method:
        "erpnext_extensions.petty_management.doctype.pm_request.pm_request.get_pm_request_action_flags",
      args: { pm_request: window.cur_frm.doc.name },
    });
    return r.message || {};
  });
}

async function run() {
  const partial = bench(
    "erpnext_extensions.petty_management.e2e.pm_multi_pe_prep.prepare_partial_funded_for_close_ui"
  );
  const full = bench(
    "erpnext_extensions.petty_management.e2e.pm_multi_pe_prep.prepare_fully_paid_for_close_ui"
  );
  const draftCase = bench(
    "erpnext_extensions.petty_management.e2e.pm_multi_pe_prep.prepare_draft_pe_blocks_close"
  );

  const multi = bench(
    "erpnext_extensions.petty_management.e2e.pm_multi_pe_prep.prepare_two_submitted_partial"
  );

  const results = [];
  const evidence = {
    screenshots: {},
    partial,
    full,
    draftCase,
    multi,
    trace: null,
  };

  fs.mkdirSync(TRACE_DIR, { recursive: true });
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    locale: "en-US",
    viewport: { width: 1600, height: 950 },
  });
  await context.tracing.start({
    screenshots: true,
    snapshots: true,
    sources: true,
  });
  const page = await context.newPage();
  page.setDefaultTimeout(180000);

  try {
    await login(page);

    // Partial funded: Close visible, Create PE visible, reason required path
    await page.goto(
      `${BASE}/app/pm-request/${encodeURIComponent(partial.pm_request)}`,
      {
        waitUntil: "domcontentloaded",
      }
    );
    await waitPmToolbarSettled(page, partial.pm_request);
    evidence.screenshots.before_close_partial = await shot(
      page,
      "01_partial_before_close"
    );
    const flagsPartial = await actionFlags(page);
    results.push({
      test: "partial_close_visible",
      pass: Boolean(flagsPartial.can_close_pm_request),
      flags: flagsPartial,
    });
    results.push({
      test: "partial_create_pe_visible",
      pass: Boolean(flagsPartial.can_create_payment_entry),
    });
    const partialToolbar = await visibleToolbarButtons(page);
    const partialActions = await inspectActionsUi(page);
    const partialExpectActions = Boolean(
      flagsPartial.can_reject ||
        flagsPartial.can_cancel_pm_request ||
        flagsPartial.can_delete_pm_request
    );
    results.push({
      test: "partial_settled_toolbar_matches_permissions",
      pass:
        flagsPartial.can_create_payment_entry === true &&
        flagsPartial.can_close_pm_request === true &&
        partialExpectActions === false &&
        partialToolbar["Create Payment Entry"] === 1 &&
        partialToolbar["Close PM Request"] === 1 &&
        partialToolbar.Actions === 0 &&
        partialActions.visibleCount === 0 &&
        partialActions.visibleGroupCount === 0 &&
        partialActions.innerActions === 0,
      evidence: {
        flags: {
          can_reject: flagsPartial.can_reject,
          can_cancel_pm_request: flagsPartial.can_cancel_pm_request,
          can_delete_pm_request: flagsPartial.can_delete_pm_request,
        },
        toolbar: partialToolbar,
        actions: partialActions,
      },
    });

    // Fully paid: Close still visible
    await page.goto(
      `${BASE}/app/pm-request/${encodeURIComponent(full.pm_request)}`,
      {
        waitUntil: "domcontentloaded",
      }
    );
    await waitPmToolbarSettled(page, full.pm_request);
    evidence.screenshots.fully_paid = await shot(page, "02_fully_paid_form");
    const flagsFull = await actionFlags(page);
    results.push({
      test: "fully_paid_close_visible",
      pass: Boolean(flagsFull.can_close_pm_request),
      flags: flagsFull,
    });

    // Draft PE blocks close
    await page.goto(
      `${BASE}/app/pm-request/${encodeURIComponent(draftCase.pm_request)}`,
      {
        waitUntil: "domcontentloaded",
      }
    );
    await waitPmToolbarSettled(page, draftCase.pm_request);
    evidence.screenshots.draft_pe = await shot(page, "03_draft_pe_form");
    const flagsDraft = await actionFlags(page);
    results.push({
      test: "draft_pe_blocks_close",
      pass:
        flagsDraft.can_close_pm_request === false &&
        /draft payment entries exist/i.test(
          flagsDraft.close_block_reason || ""
        ),
      flags: flagsDraft,
    });
    results.push({
      test: "draft_pe_hides_create_pe",
      pass: flagsDraft.can_create_payment_entry === false,
      flags: flagsDraft,
    });
    const draftActions = await inspectActionsUi(page);
    const draftMenu = await openVisibleActionsMenu(page);
    await page.keyboard.press("Escape").catch(() => null);
    results.push({
      test: "single_actions_menu_no_duplicate_toolbar_group",
      pass:
        flagsDraft.can_reject === true &&
        draftActions.visibleCount === 1 &&
        draftActions.visibleGroupCount === 1 &&
        draftActions.innerActions === 0 &&
        draftMenu.opened &&
        draftMenu.items.some((item) => /^PM Reject$/i.test(item)),
      evidence: { actions: draftActions, menu: draftMenu, flags: flagsDraft },
    });

    await page.goto(
      `${BASE}/app/pm-request/${encodeURIComponent(partial.pm_request)}`,
      {
        waitUntil: "domcontentloaded",
      }
    );
    await waitPmToolbarSettled(page, partial.pm_request);
    const peListVisible = await page
      .locator("#pm-request-pe-list table")
      .count();
    results.push({
      test: "payment_entry_list_visible",
      pass: peListVisible > 0,
    });
    evidence.screenshots.pe_list = await shot(page, "04_pe_list");

    await page.goto(
      `${BASE}/app/pm-request/${encodeURIComponent(multi.pm_request)}`,
      {
        waitUntil: "domcontentloaded",
      }
    );
    await waitPmToolbarSettled(page, multi.pm_request);
    evidence.screenshots.multi_pe_form = await shot(page, "05_multi_pe_form");
    const flagsMulti = await actionFlags(page);
    results.push({
      test: "multi_pe_reject_hidden_in_flags",
      pass:
        flagsMulti.can_reject === false &&
        flagsMulti.submitted_payment_entry_count >= 2,
      flags: flagsMulti,
    });
    results.push({
      test: "multi_pe_view_payment_entries_flag",
      pass: Boolean(flagsMulti.can_view_payment_entries),
    });
    for (const pe of multi.payment_entries || []) {
      const peDb = getDocumentState("Payment Entry", pe, ["name", "docstatus"]);
      results.push({
        test: `db_pe_submitted_${pe}`,
        pass: peDb.exists && peDb.docstatus === 1,
        db: peDb,
      });
    }

    const multiActions = await inspectActionsUi(page);
    const multiExpectActions = Boolean(
      flagsMulti.can_reject ||
        flagsMulti.can_cancel_pm_request ||
        flagsMulti.can_delete_pm_request
    );
    let menuInfo = {
      opened: false,
      items: [],
      actions: multiActions,
      expectActions: multiExpectActions,
    };
    if (multiExpectActions) {
      menuInfo = {
        ...(await openVisibleActionsMenu(page)),
        actions: multiActions,
        expectActions: multiExpectActions,
      };
      await page.keyboard.press("Escape").catch(() => null);
    }
    const menuText = (menuInfo.items || []).join("\n");
    const rejectVisible = await page
      .getByRole("menuitem", { name: /^PM Reject$/i })
      .count();
    results.push({
      test: "actions_menu_no_pm_reject",
      pass:
        flagsMulti.can_reject === false &&
        multiExpectActions === false &&
        multiActions.visibleCount === 0 &&
        multiActions.visibleGroupCount === 0 &&
        !/PM Reject/i.test(menuText) &&
        rejectVisible === 0,
      evidence: { ...menuInfo, rejectVisible },
    });
    const peTableVisible = await page.evaluate(() => {
      const table = document.querySelector("#pm-request-pe-list table");
      return Boolean(table && table.offsetParent !== null);
    });
    results.push({
      test: "payment_entry_table_visible",
      pass: peTableVisible,
      evidence: { peTableVisible },
    });
    if (peTableVisible || flagsMulti.can_view_payment_entries) {
      await page.evaluate(
        (args) => {
          frappe.route_options = args.filters || {
            reference_no: args.pm_request,
          };
          frappe.set_route("List", "Payment Entry");
        },
        {
          filters: flagsMulti.payment_entry_list_filters,
          pm_request: multi.pm_request,
        }
      );
      await page.waitForFunction(
        () => {
          const r = frappe.get_route();
          return (
            r &&
            r[0] === "List" &&
            String(r[1] || "")
              .toLowerCase()
              .includes("payment")
          );
        },
        { timeout: 60000 }
      );
      const routed = await page.evaluate(() => frappe.get_route());
      evidence.screenshots.pe_list_view = await shot(
        page,
        "06_payment_entry_list"
      );
      const listBody = await page.locator("body").innerText();
      results.push({
        test: "view_payment_entries_route",
        pass: Array.isArray(routed) && routed[0] === "List",
        evidence: { routed },
      });
      for (const pe of multi.payment_entries || []) {
        results.push({
          test: `pe_list_shows_${pe}`,
          pass: listBody.includes(pe),
        });
      }
    } else {
      results.push({
        test: "desk_actions_menu_skipped",
        pass: true,
        evidence: menuInfo,
      });
    }

    const tracePath = path.join(TRACE_DIR, "pm_multi_pe_trace.zip");
    await context.tracing.stop({ path: tracePath });
    evidence.trace = tracePath;

    const allPass = results.every((r) => r.pass);
    console.log(JSON.stringify({ pass: allPass, results, evidence }, null, 2));
    process.exit(allPass ? 0 : 1);
  } catch (err) {
    try {
      const tracePath = path.join(TRACE_DIR, "pm_multi_pe_trace_failure.zip");
      await context.tracing.stop({ path: tracePath });
      evidence.trace = tracePath;
    } catch (_) {
      /* ignore */
    }
    console.error(err);
    console.log(
      JSON.stringify({ pass: false, error: String(err), evidence }, null, 2)
    );
    process.exit(1);
  } finally {
    await browser.close();
  }
}

run();
