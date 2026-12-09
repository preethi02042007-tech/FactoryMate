# FactoryMate — Complete Project Audit (Post-Stage 3 Baseline)

**Audit Date:** 2026-12-08 (Updated after Stage 3 Steps 1–5)
**Workspace:** `C:\Users\ABHISHEK NAIK\Desktop\My Files\Buying-Assistant`
**Audit Method:** Direct inspection of all non-backup `.py` modules, `database.py`, `requirements.txt`, `README.md`, `FACTORYMATE_ROADMAP.md`, `factorymate_lyzr_openapi.json`, automated test suites, and read-only inspection of `assistant.db` (no secrets exposed, no application code modified).

---

## 1. Current Database & Environment Snapshot (`assistant.db`)

Verified via read-only SQLite inspection:

| Table | Row Count | Notes |
| --- | ---: | --- |
| `suppliers` | 2 | `id=1` (`Ravi` / `ABC steesl`, legacy owner-colliding Telegram ID preserved), `id=2` (`SAMPLE Supplier` / `SAMPLE Metals Demo`, no Telegram ID) |
| `quotations` | 14 | 11 Telegram `COMPLETE` (`supplier_id=1`), 1 Telegram `INCOMPLETE` (`supplier_id=1`, Quote #14), 1 Telegram `COMPLETE` unregistered (`supplier_id=None`), 1 `SAMPLE Supplier` `COMPLETE` (`supplier_id=2`), 0 WhatsApp quotes; includes migrated `rfq_id` column |
| `messages` | 96 | Telegram/WhatsApp message logs |
| `rfqs` | 0 | Schema present; no live/demo RFQs recorded yet |
| `rfq_deliveries` | 0 | Schema present; no live/demo deliveries recorded yet |
| `purchase_decisions` | 0 | Schema present; no live/demo owner decisions recorded yet |
| `supplier_performance` | 0 | Schema present; no performance rows recorded yet |
| `whatsapp_conversations` | 2 | Persistent WhatsApp conversation state rows |
| `whatsapp_processed_events` | 4 | Idempotent WhatsApp event ledger rows |

**Key Operational & Live-Verification Limitations:**
1. Only 1 genuine registered supplier (`Ravi`) exists in `assistant.db`, and that legacy record's Telegram chat ID collides with `FACTORYMATE_OWNER_TELEGRAM_ID` (preserved untouched; new owner-ID linking is now blocked).
2. Real multi-supplier RFQ delivery and multi-supplier live comparison have not yet been demonstrated in Telegram with two independent genuine suppliers.
3. Live Telegram owner approval (`/propose`, `/pending`, `/approve`, `/reject`), live Telegram auto-follow-up (`"GST is extra"`), and live Gemini extraction (`test_gemini_audio.py`, `test_gemini_photo.py`) have not yet been executed against live external services in this audit cycle.
4. Live WhatsApp delivery remains blocked externally by Meta error `131031 – Business Account locked`.

---

## 2. Progress Summary Table

| Feature | Status | Evidence | Remaining Work |
| --- | --- | --- | --- |
| Telegram Text Quote Intake & Incomplete Follow-up | IMPLEMENTED AND TESTED (Unit/Mocked) / IMPLEMENTED BUT NOT LIVE-TESTED (Live Telegram) | `bot.py`, `quote_parser.py`, `quotation_service.py`; `test_mvp_features.py` (5 quote/follow-up tests passed), `test_incomplete_quotes.py` passed | Live Telegram verification of `"GST: 18% extra"` and auto follow-up (`"GST is extra"`); expand material/unit coverage beyond kg & 4 base materials |
| Telegram Voice & Photo Quote Reader (Gemini / Whisper) | PARTIALLY IMPLEMENTED (Mocked-Tested; Live Gemini Unverified) | `on_voice`, `on_photo`, `transcribe_voice_gemini`, `transcribe_voice`, `extract_photo_with_gemini` in `bot.py`; 3 mocked tests in `test_mvp_features.py` passed | Live Gemini API verification (`test_gemini_audio.py`, `test_gemini_photo.py`); multilingual text parser support (Kannada/Kanglish/Hindi) |
| WhatsApp Webhook, Parser Parity & Retry Engine | IMPLEMENTED AND TESTED (Mock/Simulated) / BLOCKED BY EXTERNAL PLATFORM (Live) | `whatsapp_app.py`, `quotation_service.py`, `message_service.py`, `database.py`; `test_whatsapp_retry.py` + 2 parity/retry tests in `test_mvp_features.py` passed | Live Meta delivery blocked externally (`131031`); non-text WhatsApp media still unsupported |
| Supplier Onboarding, Owner-ID Protection & Masking | IMPLEMENTED AND TESTED (Unit/Mocked) / IMPLEMENTED BUT NOT LIVE-TESTED (Live 2nd Supplier) | `supplier_service.py`, `supplier_directory.py`, `bot.py` (`/registersupplier`, `/linksupplier`, `/confirmsupplier`, `/cancelsupplier`); 4 tests in `test_mvp_features.py` passed | Onboard and link a 2nd genuine Telegram-linked supplier in live Telegram |
| Auto-RFQ Workflow (Concurrency, Retry & Linkage) | IMPLEMENTED AND TESTED (Unit/Mocked) / IMPLEMENTED BUT NOT LIVE-TESTED (Live 2-Supplier) | `rfq_service.py`, `quotation_service.py`, `database.py`, `bot.py` (`/rfq`, `/confirmrfq`, `/retryrfq`, `/cancelrfq`, `/rfqs`); 7 RFQ tests in `test_mvp_features.py` passed | Live multi-supplier Telegram RFQ send, failed retry, and reply linkage test |
| Landed-Cost Comparison & Compatibility | IMPLEMENTED AND TESTED (Unit; 1 genuine supplier in `assistant.db`) | `cost_service.py`, `quote_parser.py`, `supplier_comparison.py`, `bot.py` (`/compare`), `README.md` Section 10; 2 comparison tests + `test_incomplete_quotes.py` passed | Multi-genuine-supplier live comparison in `assistant.db`; confirm stakeholder freight-GST policy before altering formula |
| Price Memory & Private Owner Alerts | IMPLEMENTED AND TESTED (Unit/Mocked) / IMPLEMENTED BUT NOT LIVE-TESTED (Live Alert) | `price_history.py`, `quote_parser.py`, `bot.py` (`/pricehistory`); 2 tests in `test_mvp_features.py` + CLI run passed | Live Telegram verification of private owner price-change alerts |
| Enriched Owner Approval Gate | IMPLEMENTED AND TESTED (Unit/Mocked) / IMPLEMENTED BUT NOT LIVE-TESTED (Live Telegram) | `approval_service.py`, `supplier_terms.py`, `performance_service.py`, `bot.py` (`/propose`, `/pending`, `/approve`, `/reject`, `/decisions`); 3 tests in `test_mvp_features.py` passed | Live Telegram `/propose` -> `/pending` -> `/approve` / `/reject` test |
| Read-Only Procurement API & Lyzr OpenAPI | IMPLEMENTED AND TESTED (API) / IMPLEMENTED BUT NOT LIVE-TESTED (Lyzr) | `factorymate_api.py`, `factorymate_lyzr_openapi.json`; `TestClient` tests passed (`400` on conflicting specs, `401`/`503`/`200`/`405`) | Replace placeholder tunnel URL when deploying; optionally add read-only price-history/decisions endpoints |
| Priority 2: Supplier-Side Features | PARTIALLY IMPLEMENTED | `supplier_directory.py`, `supplier_terms.py`, `performance_service.py`, `supplier_reliability.py`, `followup.py`, onboarding commands | Telegram supplier self-service (`/myquotes`), structured/one-tap RFQ replies, persisted cash/credit & bulk pricing, stock updates, haggle limits, fast order confirmation |
| Priority 3: Buyer-Side Features | NOT IMPLEMENTED | None | Entire buyer/fabricator domain (enquiry intake, specs, drawing reading, quote generation, validity, order tracking) |
| Priority 4: Phase 2 & Phase 3 | PARTIALLY IMPLEMENTED (Standalone CLI only) / NOT IMPLEMENTED | `order_costing.py` (standalone CLI calculator only) | Job history, actual vs quoted tracking, guardrails, group buying, buyer discovery, transporter matching, dispute tracking |

**Realistic Overall Completion Estimate:**
- **Owner-Side MVP (Priority 1):** ~**85%** (all core backend services, concurrency/retry guards, `rfq_id` linkage, owner/supplier separation, privacy masking, WhatsApp completion parity, `effective_cost_per_kg` ranking with compatibility checks, enriched approval summaries, and **32 automated `pytest` tests** + regression scripts are implemented and passing; remaining ~15% is live multi-supplier Telegram verification, live Gemini audio/photo verification, and stakeholder freight-GST policy confirmation).
- **Full 3-Sided Platform Vision (Priorities 1–4):** ~**28%** (Priority 1 Owner-Side MVP is automated-tested; Priority 2 has supplier onboarding + CLI/extracted terms/reliability; Priority 3 Buyer-Side and Priority 4 Phase 2/3 remain largely unbuilt and are **not** claimed complete).

---

## 3. Detailed Feature-by-Feature Audit

### A. Telegram Text Quote Intake & Incomplete Follow-up
- **Status:** `IMPLEMENTED AND TESTED` (Automated Unit/Mocked) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Live Telegram)
- **1. Existing implementation:** Receives Telegram text messages, merges multi-turn partial quotes (`pending_quote` without overwriting `transport_status="EXTRA_AMOUNT_PENDING"`), parses `GST: 18% extra` cleanly, saves `COMPLETE` or `INCOMPLETE` quotations, automatically initializes pre-populated follow-up state (`completion_quote_id`, `completion_details`, `completion_auto`) on `INCOMPLETE` saves, incrementally updates the same quotation row (`update_incomplete_quotation_details`) on replies such as `"GST is extra"` or `"Transport 1200"`, and supports `/completequote <id>` and `/cancelquote` without disturbing active RFQ wizards.
- **2. Relevant files and functions:**
  - `bot.py`: `on_text`, `complete_quote_command`, `cancel_quote`, `parse_completion_message`, `_init_completion_state`, `_clear_completion_state`, `save_quotation`
  - `quote_parser.py`: `extract_quote`
  - `quotation_service.py`: `save_quotation`, `_update_incomplete_quotation_row`, `update_incomplete_quotation_details`, `complete_quotation`, `get_quotation_by_id`
- **3. Tests available:** `test_mvp_features.py` (5 quotation & follow-up tests), `test_incomplete_quotes.py`, `quote_parser.py` `__main__` self-tests.
- **4. Tests actually executed:** `pytest -v` (`32 passed`, including all 5 text/follow-up tests), `test_incomplete_quotes.py` (passed), `test_backend.py` (passed).
- **5. Missing functionality / limitations:**
  - Live Telegram verification of the `"GST: 18% extra"` fix and automatic `"GST is extra"` follow-up has not been executed yet against the live Telegram bot.
  - `quote_parser.py` `MATERIAL_ALIASES` supports 4 canonical materials (`Mild Steel Sheet`, `Stainless Steel`, `Aluminium`, `Copper`) and `kg`-based quantities.
- **6. Recommended next action:** Run live Telegram smoke tests with `.\venv\Scripts\python.exe bot.py` (including completing or testing alongside existing Quote #14).

---

### B. Voice & Photo Quote Reader (Gemini & Local Whisper)
- **Status:** `PARTIALLY IMPLEMENTED` (Mocked-Tested; Live Gemini Calls Unverified)
- **1. Existing implementation:** Downloads Telegram `.ogg` voice notes and `.jpg` photos to `media/` (creating `media/` safely), validates non-empty audio files, transcribes voice with Gemini (`transcribe_voice_gemini`) and falls back to local FFmpeg+Whisper (`transcribe_voice`) on Gemini error, extracts photo quotation JSON via Gemini Vision (`extract_photo_with_gemini`, stripping markdown fences and handling `null`/uncertain fields via `display_photo_value`), and requires sender text verification before saving.
- **2. Relevant files and functions:**
  - `bot.py`: `on_voice`, `on_photo`, `transcribe_voice_gemini`, `transcribe_voice`, `extract_photo_with_gemini`, `display_photo_value`, `get_gemini_client`
  - `test_gemini_audio.py`, `test_gemini_photo.py`
- **3. Tests available:** `test_photo_display_helper_never_invents_missing_values`, `test_voice_quote_reader_gemini_success_and_whisper_fallback`, `test_voice_quote_reader_invalid_audio_and_empty_transcription`, and `test_photo_quote_reader_mocked_success_missing_invalid_api_and_empty` in `test_mvp_features.py`; manual scripts `test_gemini_audio.py` and `test_gemini_photo.py`.
- **4. Tests actually executed:** All 4 automated mocked tests in `test_mvp_features.py` passed (`pytest -v`). Live `test_gemini_audio.py` and `test_gemini_photo.py` were **not** executed against the external Gemini API.
- **5. Missing functionality / limitations:**
  - Live Gemini extraction (`GEMINI_MODEL = "gemini-3.5-flash-lite"`) and live Whisper execution were not verified end-to-end in this cycle.
  - No multilingual text parser support (Kannada/Kanglish/Hindi) in `quote_parser.py`.
- **6. Recommended next action:** Run `test_gemini_audio.py` and `test_gemini_photo.py` (or send real voice/photo quotes in Telegram) to verify live `GEMINI_API_KEY` extraction.

---

### C. WhatsApp Adapter, Parser Parity & Retry Ledger
- **Status:** `IMPLEMENTED AND TESTED` (Mock/Simulated) / `BLOCKED BY EXTERNAL PLATFORM` (Live Meta Delivery)
- **1. Existing implementation:** FastAPI webhook server with Meta verification (`GET /webhook`), HMAC-SHA256 signature verification (`verify_signature`), `mock`/`live` send modes, persistent conversation state (`whatsapp_conversations`), atomic message claiming (`claim_message_for_processing`), idempotent event ledger (`whatsapp_processed_events`), and full parity with `bot.py` on `parse_completion_message()` (`"GST is extra"`, `"GST: Extra 18%"`, `"Transport: 1200"`), `transport_status` merge preservation, and incremental `update_incomplete_whatsapp_quotation_details()` preserving existing quotation fields across retries.
- **2. Relevant files and functions:**
  - `whatsapp_app.py`: `verify_webhook`, `verify_signature`, `receive_webhook`, `process_webhook_payload`, `process_incoming_text`, `process_new_quotation`, `process_completion`, `recover_quotation_from_message`, `handle_existing_event`, `parse_completion_message`, `send_whatsapp_text`, `reply_to_sender`
  - `quotation_service.py`: `update_incomplete_whatsapp_quotation_details`, `complete_whatsapp_quotation`, `get_quotation_by_source_message_id`
  - `message_service.py`: `save_message`, `claim_message_for_processing`, `mark_message_processed`, `mark_message_failed`, `get_message_by_provider_id`
- **3. Tests available:** `test_whatsapp_retry.py`; `test_whatsapp_completion_parser_parity_and_preserves_existing_fields` and `test_whatsapp_completion_webhook_retry_does_not_duplicate` in `test_mvp_features.py`.
- **4. Tests actually executed:** `test_whatsapp_retry.py` passed (`ALL WHATSAPP RETRY TESTS PASSED`); both WhatsApp parity & retry tests in `pytest -v` passed in `WA_SEND_MODE="mock"`. Live Meta delivery was **not** executed (blocked by Meta error `131031`).
- **5. Missing functionality / limitations:**
  - Live WhatsApp delivery is blocked externally by Meta business account restriction `131031`.
  - Non-text WhatsApp messages (`voice`, `image`) are still ignored (`message_type != "text"`).
- **6. Recommended next action:** Keep WhatsApp-first live intake postponed until Meta account eligibility is resolved.

---

### D. Supplier Onboarding, Owner-ID Protection & Privacy Masking
- **Status:** `IMPLEMENTED AND TESTED` (Unit/Mocked) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Live 2nd Supplier)
- **1. Existing implementation:** Rejects `FACTORYMATE_OWNER_TELEGRAM_ID` during new supplier registration and Telegram linking (`validate_supplier_registration`, `validate_telegram_link`, `register_supplier`, `link_telegram_account`), validates positive numeric Telegram IDs, prevents duplicate or silent-overwrite Telegram account linking, masks Telegram IDs (`mask_telegram_id` -> `****1234`) in `supplier_directory.py`, bot replies, and logs, and provides owner-only Telegram commands `/registersupplier`, `/linksupplier`, `/confirmsupplier`, `/cancelsupplier` requiring explicit preview + confirmation before DB writes. Legacy `Ravi / ABC steesl` in `assistant.db` is preserved untouched.
- **2. Relevant files and functions:**
  - `supplier_service.py`: `get_configured_owner_telegram_id`, `validate_telegram_chat_id`, `mask_telegram_id`, `validate_supplier_registration`, `validate_telegram_link`, `register_supplier`, `link_telegram_account`, `is_sample_supplier`
  - `supplier_directory.py`: `view_all_suppliers`, `search_supplier`, `link_telegram`
  - `bot.py`: `register_supplier_command`, `link_supplier_command`, `confirm_supplier_command`, `cancel_supplier_command`, `_prepare_supplier_registration_preview`, `_prepare_supplier_link_preview`, `_finalize_supplier_registration`, `_finalize_supplier_link`
- **3. Tests available:** 4 dedicated tests in `test_mvp_features.py` (owner-ID rejection, invalid/duplicate Telegram IDs, `supplier_directory` masking, `/registersupplier` & `/linksupplier` confirmation/auth).
- **4. Tests actually executed:** All 4 tests passed in `pytest -v` (isolated temp DBs).
- **5. Missing functionality / limitations:**
  - No 2nd genuine supplier is registered/linked in `assistant.db` yet.
  - Legacy `Ravi` record still shares `FACTORYMATE_OWNER_TELEGRAM_ID` in `assistant.db` (kept intentionally to preserve historical quotations).
- **6. Recommended next action:** Onboard a 2nd genuine supplier via `/registersupplier` and `/linksupplier` using a separate Telegram account's `/myid`.

---

### E. Auto-RFQ Workflow (Concurrency, Retry & Linkage)
- **Status:** `IMPLEMENTED AND TESTED` (Unit/Mocked) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Live 2-Supplier Delivery)
- **1. Existing implementation:** Owner-only `/rfq`, `/confirmrfq`, `/retryrfq`, `/cancelrfq`, `/rfqs`. Filters out sample suppliers, unlinked/invalid IDs, and the owner's Telegram ID; enforces preview + explicit confirmation; uses atomic `BEGIN IMMEDIATE` `DRAFT -> SENDING` locking (`_claim_rfq_for_sending`, `_release_unstarted_rfq_claim`, `cancel_rfq_draft`) to prevent concurrent duplicate sends; supports failed-only retry (`retry_failed_rfq_deliveries` via `_claim_rfq_for_retry`, never resending to `SENT` suppliers); migrates `quotations.rfq_id` non-destructively and validates/resolves linkage (`_validate_explicit_rfq_linkage`, `resolve_rfq_for_quotation`) while leaving ambiguous multi-RFQ matches as `NULL`.
- **2. Relevant files and functions:**
  - `rfq_service.py`: `create_rfq_draft`, `get_eligible_rfq_recipients`, `format_rfq_preview`, `_claim_rfq_for_sending`, `_release_unstarted_rfq_claim`, `send_rfq`, `_claim_rfq_for_retry`, `_restore_rfq_status`, `retry_failed_rfq_deliveries`, `cancel_rfq_draft`
  - `quotation_service.py`: `_validate_explicit_rfq_linkage`, `resolve_rfq_for_quotation`, `save_quotation`
  - `database.py`: `rfqs`, `rfq_deliveries`, `quotations.rfq_id` migration
  - `bot.py`: `rfq_command`, `confirm_rfq_command`, `retry_rfq_command`, `cancel_rfq_command`, `list_rfqs_command`, `save_quotation`
- **3. Tests available:** 7 RFQ tests in `test_mvp_features.py` (filtering, preview & partial failure, owner-only fallback, concurrent `send_rfq` race, failed-only retry & non-owner block, concurrent retry race, RFQ-to-quotation linkage & ambiguity/ownership safeguards).
- **4. Tests actually executed:** All 7 RFQ tests passed in `pytest -v` (isolated temp DBs, mocked async senders).
- **5. Missing functionality / limitations:**
  - `0` RFQs and `0` deliveries in `assistant.db`; live Telegram multi-supplier RFQ delivery has not been executed yet.
- **6. Recommended next action:** Run a live Telegram RFQ flow once a 2nd genuine supplier is linked.

---

### F. Landed-Cost Comparison & Compatibility
- **Status:** `IMPLEMENTED AND TESTED` (Unit; single genuine supplier in `assistant.db`)
- **1. Existing implementation:** `calculate_quotation_cost()` computes `material_cost`, `transport`, `gst_amount`, `gst_status`, `estimated_total`, and `effective_cost_per_kg`. `get_supplier_cost_comparison(material, specifications=None)` excludes incomplete, unregistered, sample, non-kg unit (`has_non_kg_unit_mismatch`), and incompatible material/grade/specification quotes (raising `ValueError` rather than mixing conflicting grades like `2mm` vs `3mm`), and ranks results by `effective_cost_per_kg` ascending with `estimated_total` as tie-breaker. Exposed via `cost_service.py`, `supplier_comparison.py`, `/compare [material | specs]`, and `/api/v1/cost-comparison`. `README.md` Section 10 now documents the backend GST-on-material formula (`₹8,216`) alongside the freight-GST policy note (`₹8,378` if composite supply applies).
- **2. Relevant files and functions:**
  - `cost_service.py`: `calculate_quotation_cost`, `get_supplier_cost_comparison`
  - `quote_parser.py`: `normalize_material_key`, `extract_material_spec_tokens`, `has_non_kg_unit_mismatch`
  - `supplier_comparison.py`: `compare_suppliers`
  - `bot.py`: `compare_command`
  - `factorymate_api.py`: `cost_comparison`
- **3. Tests available:** `test_landed_cost_comparison_ranking_and_effective_cost_per_kg` and `test_cost_comparison_ranks_by_effective_cost_per_kg_with_total_tiebreaker_and_compatibility` in `test_mvp_features.py`; `test_incomplete_quotes.py`; `test_backend.py`.
- **4. Tests actually executed:** All executed and passed.
- **5. Missing functionality / limitations:**
  - `assistant.db` currently has only 1 genuine registered supplier (`Ravi`), so multi-supplier comparison is verified in temp-DB tests rather than live `assistant.db` data.
  - Legacy `cost_comparison.py` remains untouched as a standalone historical prototype script.
- **6. Recommended next action:** Validate stakeholder freight-GST policy before considering any tax formula changes, and test `/compare` live after adding a 2nd genuine supplier's quote.

---

### G. Price Memory & Private Owner Alerts
- **Status:** `IMPLEMENTED AND TESTED` (Unit/Mocked) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Live Telegram Alert)
- **1. Existing implementation:** Tracks registered non-sample supplier prices chronologically, groups by `(supplier_id, normalize_material_key(material), extract_material_spec_tokens(material))` so aliases like `MS Sheet` and `Mild Steel Sheet` unify while distinct grades (`304` vs `316`) never combine, calculates previous vs. current price and `%` change without fabricating history (`has_sufficient_history` requires `>= 2` real records), and dispatches private price-change alerts (`>= 5.0%`) exclusively to `FACTORYMATE_OWNER_TELEGRAM_ID` without leaking rates to suppliers.
- **2. Relevant files and functions:**
  - `price_history.py`: `get_real_supplier_quotations`, `get_price_memory_summary`, `get_quotation_price_alert`, `show_price_history`
  - `quote_parser.py`: `normalize_material_key`, `extract_material_spec_tokens`
  - `bot.py`: `price_history_command`, private owner alert dispatch in `on_text`
- **3. Tests available:** `test_price_memory_no_fabricated_history_and_alert_threshold` and `test_price_memory_material_normalization_and_private_owner_alert` in `test_mvp_features.py`.
- **4. Tests actually executed:** Both passed in `pytest -v` (isolated temp DBs); `price_history.py` CLI verified against `assistant.db` (11 real Ravi quotes, sample excluded).
- **5. Missing functionality / limitations:**
  - Live Telegram private owner alert from a separate supplier chat has not been live-tested.
- **6. Recommended next action:** Trigger a live quote from a 2nd supplier account in Telegram to confirm live owner alert delivery.

---

### H. Enriched Owner Approval Gate
- **Status:** `IMPLEMENTED AND TESTED` (Unit/Mocked) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Live Telegram)
- **1. Existing implementation:** Reads `FACTORYMATE_OWNER_TELEGRAM_ID` via `load_dotenv()`, restricts `/propose`, `/pending`, `/approve`, `/reject`, `/decisions` to the configured owner, blocks incomplete/sample/unregistered quotes and duplicate pending proposals, enriches proposals/pending views with actual `delivery_terms`, `payment_terms` (`supplier_terms.py`), and `supplier_performance` metrics (`performance_service.py`) without fabricating missing data, and permanently records `APPROVED`/`REJECTED` decisions, owner ID, and timestamp without executing orders or payments.
- **2. Relevant files and functions:**
  - `approval_service.py`: `get_owner_telegram_id`, `is_owner_telegram_id`, `_enrich_decision`, `create_purchase_proposal`, `get_decision_by_id`, `get_pending_decisions`, `get_recent_decisions`, `record_owner_decision`
  - `bot.py`: `propose_command`, `pending_decisions_command`, `approve_command`, `reject_command`, `decisions_command`
  - `database.py`: `purchase_decisions`
- **3. Tests available:** 3 tests in `test_mvp_features.py` (authorization/recording/finalization block, duplicate pending proposal block, missing env guard, real terms & reliability enrichment without fabrication).
- **4. Tests actually executed:** All 3 passed in `pytest -v` (isolated temp DBs, mocked Telegram).
- **5. Missing functionality / limitations:**
  - `0` rows in `assistant.db`; live Telegram `/propose`, `/pending`, `/approve`, `/reject` interactions have not been executed yet.
- **6. Recommended next action:** Run a live Telegram `/propose` -> `/pending` -> `/approve` or `/reject` walkthrough.

---

### I. Read-Only Procurement API & Lyzr Integration
- **Status:** `IMPLEMENTED AND TESTED` (FastAPI Endpoints) / `IMPLEMENTED BUT NOT LIVE-TESTED` (Lyzr Tunnel)
- **1. Existing implementation:** FastAPI server (`factorymate_api.py`) enforcing `X-API-Key` header via `secrets.compare_digest`, exposing read-only GET endpoints for health, suppliers, quotations, quotation search, and cost comparison (`specifications` filter + `400` on conflicting specs, ranking by `effective_cost_per_kg`).
- **2. Relevant files and functions:**
  - `factorymate_api.py`: `verify_api_key`, `safe_supplier`, `safe_quotation`, `health_check`, `list_suppliers`, `supplier_details`, `search_quotations`, `list_quotations`, `quotation_details`, `cost_comparison`
  - `factorymate_lyzr_openapi.json`
- **3. Tests available:** `test_fastapi_auth_and_readonly_cost_comparison` in `test_mvp_features.py`.
- **4. Tests actually executed:** Passed in `pytest -v` via FastAPI `TestClient` (`503`, `401`, `200`, `405`).
- **5. Missing functionality / limitations:**
  - `factorymate_lyzr_openapi.json` uses placeholder server URL `https://YOUR-CLOUDFLARE-TUNNEL.trycloudflare.com`.
  - No read-only endpoints yet for `/api/v1/price-history`, `/api/v1/rfqs`, or `/api/v1/decisions`.
- **6. Recommended next action:** Update the server URL in `factorymate_lyzr_openapi.json` if running a live Cloudflare Tunnel + Lyzr agent demo.

---

### J. Priority 2 — Supplier-Side Features
- **Status:** `PARTIALLY IMPLEMENTED` / `NOT IMPLEMENTED`
- **Implemented / Partially Implemented:** Owner-assisted Telegram onboarding (`/registersupplier`, `/linksupplier`), masked CLI directory (`supplier_directory.py`), extracted delivery/payment terms (`supplier_terms.py`, surfaced in approval proposals), `supplier_performance` DB & CLI (`performance_service.py`, `supplier_reliability.py`, `0` rows in `assistant.db`), CLI follow-up drafter (`followup.py`).
- **Not Implemented:** Supplier self-service `/myquotes`, one-tap inline-button RFQ replies, voice-note structured RFQ responses, persisted cash vs. credit pricing terms, bulk/tiered pricing, stock/rate update commands, negotiation/haggle limits, fast order confirmation.

---

### K. Priority 3 — Buyer-Side Features
- **Status:** `NOT IMPLEMENTED`
- **Missing functionality:** Entire buyer/fabricator domain (buyer enquiry intake, clarifying questions, spec capture, drawing/photo interpretation, fabricator profiles, manufacturing quote generation, quote validity & change tracking, delivery-date estimation with uncertainty, order-status updates, repeat-order shortcuts) and role separation from factory owner permissions.

---

### L. Priority 4 — Phase 2 & Phase 3
- **Status:** `PARTIALLY IMPLEMENTED` (`order_costing.py` standalone CLI only) / `NOT IMPLEMENTED` (all other features)
- **Existing implementation:** `order_costing.py` computes interactive CLI material/labour/transport/other-expense totals and profit/loss margins with no database persistence or automated tests.
- **Not Implemented:** Job history, actual vs. quoted cost tracking, owner margin/commitment guardrails, group buying, buyer discovery, transporter matching, reputation/dispute tracking.

---

## 4. Automated Test Evidence Summary

Verified against the post-Stage-3 codebase without modifying `assistant.db` or `.env`:

- `.\venv\Scripts\python.exe -m py_compile ...`: Exit code `0` across all 14 core & test modules.
- `.\venv\Scripts\python.exe -m pytest -v` (`test_mvp_features.py`): **32 passed** (isolated temp SQLite DBs & `tmp_path`; Telegram, Gemini, Whisper, and WhatsApp calls mocked).
- `.\venv\Scripts\python.exe test_incomplete_quotes.py`: **Passed** (isolated temp DB).
- `.\venv\Scripts\python.exe test_whatsapp_retry.py`: **Passed** (isolated temp DB, simulated reply failure + retry).
- `.\venv\Scripts\python.exe test_backend.py`: **Passed** (confirmed `assistant.db` preserved: 2 registered suppliers, 14 quotations, 11 matching quotations, 20 recent messages, 2 suppliers in performance report).
