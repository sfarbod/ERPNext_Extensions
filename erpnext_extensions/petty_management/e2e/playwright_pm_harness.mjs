/**
 * QA harness — always close Playwright browser/context/page (descriptor leak prevention).
 */
import { chromium } from "/tmp/e2e-npm/node_modules/playwright/index.mjs";

export async function runWithPlaywrightBrowser(run, options = {}) {
  /** @type {import('playwright').Browser | null} */
  let browser = null;
  /** @type {import('playwright').BrowserContext | null} */
  let context = null;
  /** @type {import('playwright').Page | null} */
  let page = null;
  try {
    browser = await chromium.launch({ headless: true, ...(options.launch || {}) });
    context = await browser.newContext(options.context || {});
    if (options.trace) {
      await context.tracing.start({ screenshots: true, snapshots: true });
    }
    page = await context.newPage();
    if (typeof options.onPage === "function") {
      await options.onPage(page);
    }
    return await run({ browser, context, page });
  } finally {
    try {
      if (context && options.trace && options.tracePath) {
        await context.tracing.stop({ path: options.tracePath });
      }
    } catch {
      /* ignore */
    }
    try {
      if (page) await page.close();
    } catch {
      /* ignore */
    }
    try {
      if (context) await context.close();
    } catch {
      /* ignore */
    }
    try {
      if (browser) await browser.close();
    } catch {
      /* ignore */
    }
  }
}

export const MODAL_PRIMARY_SELECTOR =
  ".modal.show button.btn-modal-primary, .modal-dialog:visible button.btn-modal-primary, .modal.show button.btn-primary, .modal-dialog:visible button.btn-primary";

export async function clickModalPrimary(page, timeout = 60000) {
  const modal = page.locator(".modal.show, .modal-dialog:visible").first();
  await modal.waitFor({ timeout });
  await page.locator(MODAL_PRIMARY_SELECTOR).first().click({ timeout });
}

function normalizeMenuLabel(el) {
  return (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
}

export async function visibleActionsButtonPresent(page) {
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

export async function openActionsMenu(page) {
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

export async function clickFrappeStoreMenuItem(page, storeSelector, label) {
  return page.evaluate(
    ({ storeSelector, label }) => {
      const re = new RegExp(`^${label}$`, "i");
      const contains = new RegExp(label, "i");
      const stores = Array.from(document.querySelectorAll(storeSelector));
      for (const el of stores) {
        const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        if (re.test(t) || contains.test(t)) {
          el.click();
          return true;
        }
      }
      const rows = Array.from(document.querySelectorAll(".es-menu .es-menu__item"));
      for (const el of rows) {
        const t = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
        if (re.test(t) || contains.test(t)) {
          el.click();
          return true;
        }
      }
      return false;
    },
    { storeSelector, label }
  );
}

export async function clickActionsMenuItem(page, label) {
  await openActionsMenu(page);
  const clicked = await clickFrappeStoreMenuItem(
    page,
    ".actions-btn-group .dropdown-menu a, .actions-btn-group .dropdown-menu .dropdown-item, .actions-btn-group .dropdown-menu button",
    label
  );
  if (!clicked) {
    throw new Error(`Actions item not found: ${label}`);
  }
}

export async function clickMenuStoreItem(page, label) {
  const opened = await page.evaluate(() => {
    const btns = Array.from(
      document.querySelectorAll(".menu-btn-group button, .page-actions .menu-btn-group button")
    );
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
    throw new Error("Visible Menu button not found");
  }
  await page.waitForTimeout(250);
  const clicked = await clickFrappeStoreMenuItem(
    page,
    ".menu-btn-group .dropdown-menu a, .menu-btn-group .dropdown-menu .dropdown-item, .menu-btn-group .dropdown-menu button",
    label
  );
  if (!clicked) {
    throw new Error(`Menu item not found: ${label}`);
  }
}

export function e2ePassword(fallback = "") {
  return process.env.FRAPPE_E2E_PASSWORD || fallback;
}
