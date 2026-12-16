# Finance Book Git Cleanup Audit — v5.8.21

**Audit mode:** READ ONLY (no delete / move / modify / stage / commit / push)
**HEAD:** `0e22636` — `feat(iran-accounting): finalize finance book reference cleanup (v5.8.21)`
**Working tree:** clean of tracked modifications; **17 untracked files** (9 top-level status lines; desk_timeline expands to 8 paths)
**Date:** 2026-12-16

**Final verdict: PARTIALLY SAFE**

Safe to clean **only** a narrow set of Finance Book temporary/ops artifacts after archival.
Do **not** touch unrelated `desk_timeline_lazy` work, Local/Prod backup directories, or any tracked v5.8.21 runtime/test/release files.

---

## 1. Inventory summary

| Source | Result |
|--------|--------|
| `git status --short` | 9 `??` entries (no `M` / no staged) |
| `git status --short --untracked-files=all` | **17** untracked file paths |
| `git diff --stat` / `--cached --stat` | Empty |
| Tracked Finance Book runtime (v5.8.20–5.8.21) | Present under `iran_accounting/{finance_book_migration,asset_usage_period_finance_book_cleanup,final_finance_book_reference_cleanup}` + DocTypes |
| Suspected “~9 FB files” | Confirmed as **9 Finance Book-related untracked items** (8 markdown + 1 Python helper); remaining 8 untracked paths are **unrelated** desk_timeline |

### 1.1 Untracked files (complete)

| # | Path | FB-related? |
|---|------|-------------|
| 1 | `FINANCE_BOOK_CANCELLED_CLEANUP_PRODUCTION_REPORT.md` | Yes |
| 2 | `FINANCE_BOOK_FINAL_CLEANUP_AND_DELETION_PRODUCTION_REPORT.md` | Yes |
| 3 | `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_FINAL_REPORT.md` | Yes |
| 4 | `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_REPORT.md` | Yes |
| 5 | `FINANCE_BOOK_MIGRATION_PRODUCTION_FINAL_REPORT.md` | Yes |
| 6 | `FINANCE_BOOK_PRODUCTION_CLEANUP_REPORT.md` | Yes |
| 7 | `LOCAL_RAL_HISTORY_CLEANUP_REPORT.md` | Yes |
| 8 | `RELEASE_5_8_21_UNCOMMITTED_FILES_AUDIT.md` | Yes (process audit) |
| 9 | `erpnext_extensions/iran_accounting/finance_book_migration/_local_ral_cleanup_test.py` | Yes |
| 10–17 | `erpnext_extensions/desk_timeline_lazy/**` + `public/js/desk_timeline_lazy.js` | **No — unrelated** |

### 1.2 Tracked Finance Book artifacts already in v5.8.21 (retain)

Runtime modules, audit DocTypes, tests, and release/local validation docs committed in `0e22636` / prior FBM commit — **required or intentionally retained**. Not candidates for deletion.

Backups (outside git app tree; **never delete** in this cleanup):

- `sites/preserved_dev_backups/local_ral_cleanup_20261215_160059/`
- `sites/preserved_dev_backups/aup_fb_cleanup_20261215_180838/`
- `sites/preserved_dev_backups/final_fb_cleanup_20261215_181845/`

---

## 2. Classification table (Finance Book–related)

| Path | Git status | Type | References | Required? | Recommendation | Reason |
|------|------------|------|------------|-----------|----------------|--------|
| `erpnext_extensions/iran_accounting/finance_book_migration/**` (api/service/auth/…) | Tracked | Runtime | Whitelisted APIs; DocTypes | **Yes** | **Keep** | Installed Production API (5.8.20+) |
| `…/doctype/finance_book_migration_{run,log}/**` | Tracked | Runtime | FBM audit | **Yes** | **Keep** | Schema for FBM-00003 etc. |
| `…/asset_usage_period_finance_book_cleanup/**` | Tracked | Runtime + test | AUPFB APIs | **Yes** | **Keep** | v5.8.21 runtime |
| `…/doctype/aup_finance_book_cleanup_{run,log}/**` | Tracked | Runtime | AUPFB-00002 | **Yes** | **Keep** | Audit DocTypes |
| `…/final_finance_book_reference_cleanup/**` | Tracked | Runtime + test | FFBC APIs | **Yes** | **Keep** | v5.8.21 runtime |
| `…/doctype/final_fb_cleanup_{run,log}/**` | Tracked | Runtime | FFBC-00002 | **Yes** | **Keep** | Audit DocTypes |
| `RELEASE_5_8_20.md` / `RELEASE_5_8_21.md` | Tracked | Report (release) | Package version narrative | **Yes** | **Keep** | Release documentation |
| `LOCAL_ASSET_USAGE_PERIOD_FINANCE_BOOK_CLEANUP_REPORT.md` | Tracked | Report | Cited by `RELEASE_5_8_21.md` | **Conditional** | **Keep** | Local validation evidence shipped with 5.8.21 |
| `LOCAL_FINAL_FINANCE_BOOK_REFERENCE_CLEANUP_REPORT.md` | Tracked | Report | Cited by `RELEASE_5_8_21.md` | **Conditional** | **Keep** | Same |
| `FINANCE_BOOK_MIGRATION_V5820_REPORT.md` | Tracked | Report | Cited by `RELEASE_5_8_20.md` | **Conditional** | **Keep** | Design/validation for FBM |
| `ACCOUNT_EXPLORER_V5820_ROOT_CAUSE_REPORT.md` | Tracked | Report | Cited by RELEASE_5_8_20 | **Conditional** | **Keep** | Root-cause evidence |
| `…/finance_book_migration/_dev_validate.py` | Tracked | Temporary / dev helper | Mentioned in FBM report; not imported by api/service; not in hooks | **No** (runtime) | **Keep** (for now) | Already committed; optional later prune in separate PR — **out of scope for untracked cleanup** |
| `…/finance_book_migration/tests/**` | Tracked | Test | Test discovery | **Yes** | **Keep** | Regression |
| `…/asset_usage_period_finance_book_cleanup/tests/**` | Tracked | Test | Test discovery | **Yes** | **Keep** | Regression |
| `…/final_finance_book_reference_cleanup/tests/**` | Tracked | Test | Test discovery | **Yes** | **Keep** | Regression |
| `FINANCE_BOOK_PRODUCTION_CLEANUP_REPORT.md` | Untracked | Report (ops) | None in runtime | **No** | **Archive** then optional Delete from WT | Prod dry-run/inspection evidence; not needed to run app |
| `FINANCE_BOOK_MIGRATION_PRODUCTION_FINAL_REPORT.md` | Untracked | Report (ops) | None | **No** | **Archive** then optional Delete | FBM-00003 Production final report |
| `FINANCE_BOOK_CANCELLED_CLEANUP_PRODUCTION_REPORT.md` | Untracked | Report (ops) | None | **No** | **Archive** then optional Delete | Cancelled ADS cleanup evidence |
| `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_REPORT.md` | Untracked | Report (ops) | None | **No** | **Archive** then optional Delete | Intermediate PARTIAL GL report |
| `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_FINAL_REPORT.md` | Untracked | Report (ops) | None | **No** | **Archive** then optional Delete | Final GL cleanup evidence |
| `FINANCE_BOOK_FINAL_CLEANUP_AND_DELETION_PRODUCTION_REPORT.md` | Untracked | Report (ops) | None | **No** | **Archive** (prefer retain in ops archive); optional later commit as docs-only | Canonical Production PASS report for master deletion |
| `LOCAL_RAL_HISTORY_CLEANUP_REPORT.md` | Untracked | Report (ops/local) | Mentions `_local_ral_cleanup_test.py` | **No** | **Archive** then optional Delete | Local destructive RAL test evidence |
| `RELEASE_5_8_21_UNCOMMITTED_FILES_AUDIT.md` | Untracked | Report (process) | None | **No** | **Archive** or **Keep** as optional meta-doc | Pre-push untracked-files audit |
| `…/finance_book_migration/_local_ral_cleanup_test.py` | Untracked | Temporary | Not imported by api/service/tests; not hooks/patches; LOCAL abort guards | **No** | **Delete** (after `LOCAL_RAL_…` archived) | One-off Local destructive helper; must not ship |
| `desk_timeline_lazy/**` + `public/js/desk_timeline_lazy.js` | Untracked | Unrelated | Self-contained; not FB | N/A | **Do not touch** | Explicit exclusion |

---

## 3. Dependency findings

| Check | Result |
|-------|--------|
| Python imports from FBM/AUP/FFBC runtime → `_local_ral_cleanup_test` | **None** |
| `hooks.py` / `patches.txt` → local RAL helper or Production markdown | **None** |
| DocType JSON for FBM/AUPFB/FFBC | **Tracked** in `0e22636` |
| Whitelisted APIs | Resolve from tracked modules only |
| Test discovery | Tracked `tests/` packages; does **not** require untracked helper |
| `RELEASE_5_8_21.md` citations | Local AUP/FFBC reports (**tracked**); does **not** cite Production ops markdown or `_local_ral_cleanup_test.py` |
| Clean install of 5.8.21 without the 9 FB untracked files | **Succeeds** (already validated in prior uncommitted-files audit) |

---

## 4. Exact lists

### 4.1 Recommended for retention (do not delete)

**Tracked runtime / tests / release (mandatory):**

- All of `finance_book_migration/` except future optional prune of `_dev_validate.py` (not in this cleanup)
- All of `asset_usage_period_finance_book_cleanup/`
- All of `final_finance_book_reference_cleanup/`
- All FBM / AUPFB / FFBC DocType directories
- `RELEASE_5_8_20.md`, `RELEASE_5_8_21.md`
- `LOCAL_ASSET_USAGE_PERIOD_FINANCE_BOOK_CLEANUP_REPORT.md`
- `LOCAL_FINAL_FINANCE_BOOK_REFERENCE_CLEANUP_REPORT.md`
- `FINANCE_BOOK_MIGRATION_V5820_REPORT.md`
- `ACCOUNT_EXPLORER_V5820_ROOT_CAUSE_REPORT.md`

**Unrelated (must not touch):**

- Entire `erpnext_extensions/desk_timeline_lazy/`
- `erpnext_extensions/public/js/desk_timeline_lazy.js`

**Backups (must never delete as part of this cleanup):**

- `sites/preserved_dev_backups/local_ral_cleanup_20261215_160059/`
- `sites/preserved_dev_backups/aup_fb_cleanup_20261215_180838/`
- `sites/preserved_dev_backups/final_fb_cleanup_20261215_181845/`
- Any Production off-box backup referenced by user confirmation

### 4.2 Recommended for deletion (working tree only — after archive)

Only after copying operational reports to an approved archive location outside the runtime package (or a docs/ops store):

1. `erpnext_extensions/iran_accounting/finance_book_migration/_local_ral_cleanup_test.py` — **primary safe delete**
2. `FINANCE_BOOK_PRODUCTION_CLEANUP_REPORT.md`
3. `FINANCE_BOOK_MIGRATION_PRODUCTION_FINAL_REPORT.md`
4. `FINANCE_BOOK_CANCELLED_CLEANUP_PRODUCTION_REPORT.md`
5. `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_REPORT.md`
6. `FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_FINAL_REPORT.md`
7. `LOCAL_RAL_HISTORY_CLEANUP_REPORT.md`
8. `RELEASE_5_8_21_UNCOMMITTED_FILES_AUDIT.md` — optional (or keep)

**Prefer archive-and-keep (not delete) unless ops archive is confirmed:**

- `FINANCE_BOOK_FINAL_CLEANUP_AND_DELETION_PRODUCTION_REPORT.md` — canonical Production PASS evidence for master deletion

---

## 5. Proposed cleanup commands (DO NOT EXECUTE)

```bash
# 0) Confirm archive destination exists and copy ops evidence FIRST
ARCHIVE_DIR="/path/to/ops-archive/finance-book-2026-12/"
mkdir -p "$ARCHIVE_DIR"
cp -a \
  FINANCE_BOOK_PRODUCTION_CLEANUP_REPORT.md \
  FINANCE_BOOK_MIGRATION_PRODUCTION_FINAL_REPORT.md \
  FINANCE_BOOK_CANCELLED_CLEANUP_PRODUCTION_REPORT.md \
  FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_REPORT.md \
  FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_FINAL_REPORT.md \
  FINANCE_BOOK_FINAL_CLEANUP_AND_DELETION_PRODUCTION_REPORT.md \
  LOCAL_RAL_HISTORY_CLEANUP_REPORT.md \
  RELEASE_5_8_21_UNCOMMITTED_FILES_AUDIT.md \
  "$ARCHIVE_DIR/"

# 1) Remove temporary Local helper (safe after LOCAL_RAL report archived)
rm -f erpnext_extensions/iran_accounting/finance_book_migration/_local_ral_cleanup_test.py

# 2) Remove archived Production/Local ops markdown from working tree (optional)
rm -f \
  FINANCE_BOOK_PRODUCTION_CLEANUP_REPORT.md \
  FINANCE_BOOK_MIGRATION_PRODUCTION_FINAL_REPORT.md \
  FINANCE_BOOK_CANCELLED_CLEANUP_PRODUCTION_REPORT.md \
  FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_REPORT.md \
  FINANCE_BOOK_HISTORICAL_GL_CLEANUP_PRODUCTION_FINAL_REPORT.md \
  LOCAL_RAL_HISTORY_CLEANUP_REPORT.md \
  RELEASE_5_8_21_UNCOMMITTED_FILES_AUDIT.md
  # Optionally also:
  # FINANCE_BOOK_FINAL_CLEANUP_AND_DELETION_PRODUCTION_REPORT.md

# 3) Verify untouched
git status --short --untracked-files=all
# Expect: desk_timeline_lazy* still present; no tracked FB runtime deleted
```

**Do not** run these until explicit approval.
**Do not** modify commit `0e22636`.
**Do not** `git clean -fdx` (would risk unrelated and backup-adjacent paths if mis-scoped).

---

## 6. Verdict

### PARTIALLY SAFE

| Scope | Safety |
|-------|--------|
| Delete `_local_ral_cleanup_test.py` after archive of Local RAL report | Safe |
| Remove untracked Production ops markdown after external archive | Safe |
| Delete/modify tracked v5.8.21 runtime, tests, DocTypes, release notes | **Unsafe — DO NOT** |
| Touch `desk_timeline_lazy` | **Unsafe — DO NOT** |
| Delete `sites/preserved_dev_backups/**` | **Unsafe — DO NOT** |

**STOP** — awaiting approval before any deletion or archival move.
