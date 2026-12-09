# FactoryMate — Development Roadmap & Hackathon Action Plan

**Date:** 2026-12-07
**Reference Audit:** `FACTORYMATE_PROJECT_AUDIT.md`

---

## Priority 1 — Owner-Side MVP (Hardened & Unit-Tested; Live Multi-Supplier Verification Remaining)

### Implemented & Verified by Automated Tests
- **Telegram & WhatsApp Intake:** Multi-turn quote parsing, incomplete quotation detection, automatic Telegram follow-up (`GST is extra`), `/completequote`, `/cancelquote`, and WhatsApp completion parity + idempotent retry ledger (`WA_SEND_MODE=mock`).
- **Auto-RFQ:** Draft creation, preview, explicit confirmation, atomic `DRAFT -> SENDING` concurrency lock, failed-only retry (`/retryrfq`), and unambiguous `rfq_id` linkage on incoming supplier quotations.
- **Supplier Separation & Privacy:** Owner Telegram ID blocked from new supplier registration/linking, duplicate Telegram link prevention, masked Telegram IDs (`****1234`), and owner-only `/registersupplier` & `/linksupplier` with preview confirmation.
- **Landed-Cost Comparison & Price Memory:** Compatibility checks (material, specifications/grades, `kg` unit), ranking by `effective_cost_per_kg` ascending (`estimated_total` tie-breaker), alias-normalized price memory, and private owner price alerts.
- **Owner Approval Gate:** `FACTORYMATE_OWNER_TELEGRAM_ID` enforcement, duplicate pending proposal prevention, real delivery/payment terms + reliability enrichment (without fabricating scores), and internal `APPROVED`/`REJECTED` recording.
- **Read-Only Procurement API:** `factorymate_api.py` with `X-API-Key` auth and specification-aware `/api/v1/cost-comparison`.

### Remaining Live Verification Before Hackathon Demo
1. Onboard a **second genuine supplier** via `/registersupplier` and `/linksupplier` (using a non-owner Telegram account's `/myid`).
2. Run live Telegram tests for:
   - Incomplete quotation auto follow-up (`"GST is extra"` updating an incomplete quote in place).
   - Live Gemini voice (`test_gemini_audio.py`) and photo (`test_gemini_photo.py`) extraction.
   - Multi-supplier Auto-RFQ (`/rfq` -> preview -> `/confirmrfq`) and supplier replies linking to `rfq_id`.
   - `/compare`, `/pricehistory`, `/propose`, `/pending`, `/approve`, and `/reject` in live Telegram.
3. Confirm costing policy on freight GST with domain stakeholders before altering `cost_service.py` (currently GST is applied to material cost only).

---

## Priority 2 — Supplier-Side Features (Next Implementation Phase)

Only begin after Priority 1 live Telegram verification passes cleanly:

1. **Structured RFQ Response & One-Tap Replies:** Telegram inline keyboard buttons (`Quote Same Rate`, `Reply with Quote`, `Decline RFQ`) tied to `rfq_id`.
2. **Supplier Self-Service & Confidentiality:** Supplier-only `/myquotes` showing only that supplier's own quotations (zero competitor visibility).
3. **Structured Commercial Terms Storage:** Persist delivery days, cash vs. credit pricing (`0` days / `30` days), MOQ, and bulk/tiered price breaks in `quotations` instead of regex-only extraction from `original_message`.
4. **Stock & Rate Updates:** Explicit supplier rate-card updates feeding Price Memory with owner alerts.
5. **Negotiation / Haggle Guardrails & Fast Confirmation:** Owner-approved counter-offer drafts (explicit owner send confirmation required; never auto-ordered).
6. **Supplier Performance Recording in Bot:** Owner-only `/recorddelivery <supplier_id>` command backed by `performance_service.py` (never fabricating scores when `0` records exist).

---

## Priority 3 — Buyer-Side Features (Post-MVP Expansion)

Strictly separated from factory-owner approval and supplier pricing tables:

1. **Buyer Enquiry Intake & Role Separation:** Dedicated buyer identity/role table separate from `FACTORYMATE_OWNER_TELEGRAM_ID` and `suppliers`.
2. **Clarifying Questions & Specification Capture:** Material, thickness/grade, tolerances, finish, quantity, and required-by date.
3. **Drawing & Photo Interpretation:** Gemini-assisted extraction with mandatory human confirmation of dimensions/uncertain fields.
4. **Fabricator Profiles & Manufacturing Quote Generation:** Separate buyer quote schema with validity date, revision history, and uncertainty-aware delivery estimation.
5. **Order Status & Repeat Orders:** Manual owner-confirmed milestone updates and repeat-order templates.

---

## Priority 4 — Phase 2 & Phase 3 (Long-Term Platform)

Do not start until Priorities 1–3 are stable in real pilot usage:

- **Costing & Margin Engine:** Persist `order_costing.py` (material, labour, electricity, wastage, overhead, margin) into `jobs` / `actual_costs` tables for quoted-vs-actual variance and owner commitment guardrails.
- **Ecosystem Scale:** Group buying across factories, buyer discovery, transporter matching, verified dispute tracking, and multi-channel WhatsApp deployment once Meta business verification (`131031`) is resolved.

---

## Prioritized Next-Step Plan for Hackathon Submission

1. **Run Live Telegram Verification Checklist** (2nd supplier `/registersupplier` + `/linksupplier`, incomplete quote follow-up, `/rfq` + `/confirmrfq`, `/compare`, `/propose` + `/approve`).
2. **Verify Gemini Voice & Photo Scripts** (`test_gemini_audio.py`, `test_gemini_photo.py`) against live `GEMINI_API_KEY` and verify Whisper fallback.
3. **Refresh `factorymate_lyzr_openapi.json`** server URL if demonstrating with Cloudflare Tunnel + Lyzr agent.
4. **Prepare Demo Script & Clean Database State:** Ensure `assistant.db` only contains verified demo records (no test clutter), keep `SAMPLE Supplier` explicitly labeled and excluded from rankings.
5. **Final Review & Git Commit (Only After User Approval):** Review `git status` / `git diff`, confirm `.env` and `*.db` remain gitignored, and push only when approved.
