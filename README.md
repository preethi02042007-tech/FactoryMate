# FactoryMate

### AI-Powered Procurement and Cost Intelligence Assistant for Small Businesses

**GAVS Hackathon – Tech4Bharat 2026**
**Team:** preethi7443
**Problem Statement:** 4.1 – Small factories overpay for raw materials and quote orders at a loss.

---

## 1. The Problem

Small manufacturing businesses frequently contact multiple suppliers to purchase raw materials.

Their quotations arrive through different channels:

- WhatsApp or Telegram messages
- Voice notes
- Photographs of handwritten or printed quotations
- Phone calls

These quotations often contain incomplete information. GST, transportation, cutting charges and other additional costs may be missing.

Business owners must manually follow up with suppliers, compare prices and calculate the actual purchasing cost.

This can lead to:

- Overpaying for raw materials
- Missing additional charges
- Choosing suppliers based on incomplete prices
- Quoting customer orders at a loss
- Losing time on repetitive supplier communication

## 2. Our Solution – FactoryMate

FactoryMate is an AI-powered procurement assistant designed to simplify supplier quotation collection and cost comparison.

It helps business owners collect quotations, identify missing information, calculate the actual landed cost and compare suppliers.

### How FactoryMate works

1. The business owner collects supplier quotations through a chat interface.
2. FactoryMate processes quotation information.
3. The system identifies missing details such as GST and transportation charges.
4. It helps request clarification from suppliers.
5. The backend calculates the actual landed cost.
6. Complete quotations are compared and ranked.
7. The business owner reviews the results and approves the purchase.

**Important:** FactoryMate assists decision-making. It does not independently place orders or make payments.

## 3. Key Features

### Supplier Management

- Maintain a supplier directory.
- Store supplier contact information.
- Track supplier quotation history.

### Quotation Management

- Collect and store supplier quotations.
- Extract relevant quotation details.
- Identify incomplete quotations.
- Track missing information.

### Intelligent Incomplete Quotation Handling

A quotation should not be treated as complete when important cost information is missing.

For example:

A supplier provides:

- Material: Mild Steel Sheet
- Quantity: 100 kg
- Rate: ₹62/kg
- GST: 18%
- Transportation: Extra, amount not specified

FactoryMate identifies the missing transportation amount and marks the quotation as incomplete.

Incomplete quotations are excluded from final supplier cost rankings until the required information is available.

### Landed Cost Calculation

FactoryMate calculates procurement cost using:

- Material quantity
- Unit price
- GST
- Transportation charges
- Other applicable charges when available

The goal is to compare the actual cost rather than just the quoted unit price.

### Supplier Comparison

- Compare complete quotations.
- Rank suppliers based on calculated cost.
- Avoid misleading comparisons involving incomplete quotations.

### Price History

- Maintain historical quotation information.
- Help business owners observe price changes.
- Support better purchasing decisions.

### Supplier Reliability

- Maintain supplier performance information.
- Support comparison beyond price alone.

### Customer Order Costing

- Estimate material procurement costs for customer orders.
- Help businesses identify potentially loss-making quotations.

## 4. AI and Quotation Processing

FactoryMate uses AI-assisted processing to make supplier quotation collection easier.

### Gemini Integration

Google Gemini integration has been developed for quotation-processing workflows.

The project includes:

- Audio quotation processing experiments.
- Image-based quotation processing experiments.
- Integration support for extracting quotation information.

The extracted information is passed to the application backend for validation and cost calculations.

**Design principle:** AI assists with understanding unstructured information. Application code performs financial calculations.

AI-generated extraction must be validated before being used for purchasing decisions.

## 5. System Architecture

FactoryMate uses a shared backend architecture.

Telegram and WhatsApp adapters are designed to communicate with the same application services and database.

```text
                 SUPPLIER
                    |
          Messages / Quotations
                    |
          +---------+---------+
          |                   |
      Telegram             WhatsApp
       Adapter              Adapter
          |                   |
          +---------+---------+
                    |
              Shared Backend
                    |
       +------------+-------------+
       |            |             |
   Supplier     Quotation     Message
   Service       Service      Service
       |            |             |
       +------------+-------------+
                    |
              Cost Service
                    |
        Supplier Comparison
                    |
             SQLite Database
                    |
          Business Owner Review
                    |
             Purchase Approval
```

### Technology Stack

| Component               | Technology                 |
| ----------------------- | -------------------------- |
| Programming language    | Python                     |
| Messaging interface     | Telegram Bot API           |
| WhatsApp integration    | WhatsApp Cloud API adapter |
| AI processing           | Google Gemini              |
| Backend API             | FastAPI                    |
| Database                | SQLite                     |
| Development environment | VS Code                    |

## 6. WhatsApp Integration Status

A WhatsApp adapter has been developed using the WhatsApp Cloud API.

The integration includes:

- Incoming webhook handling.
- Message processing through shared backend services.
- WhatsApp conversation tracking.
- Processed-event tracking.
- Retry handling for failed application-level message processing and replies.
- Outbound message integration.

### Current Limitation

The Meta test messaging account associated with our development setup is restricted.

Outgoing API requests have been accepted by Meta, but delivery-status webhooks report error **131031 – Business Account locked**.

Therefore:

- WhatsApp integration remains part of the project architecture.
- Live WhatsApp delivery is currently blocked by the Meta account restriction.
- WhatsApp mock mode is used for development and demonstration.
- Telegram is the primary live demonstration channel.

We are not presenting the restricted WhatsApp account as a working live messaging service.

## 7. Telegram Demonstration

Telegram is currently our primary live demonstration channel.

The Telegram bot supports supplier quotation collection and processing through the shared backend.

The demonstration focuses on:

1. Receiving supplier quotation information.
2. Processing quotation details.
3. Identifying missing information.
4. Calculating procurement costs.
5. Comparing eligible supplier quotations.

## 8. Reliability and Data Handling

FactoryMate is designed with safeguards for procurement workflows.

- Incomplete quotations are not included in final cost rankings.
- Financial calculations are performed by application code.
- Supplier purchase decisions remain under human control.
- Supplier-specific rates should remain private.
- Credentials are stored in environment variables.
- Database files and environment files are excluded from Git tracking.
- Retry handling is implemented for application-level WhatsApp message processing.

Application-level retry handling does not guarantee exactly-once delivery by an external messaging provider.

## 9. Running and Testing

### Running the Telegram Bot

Ensure `.env` contains `TELEGRAM_TOKEN`, `GEMINI_API_KEY`, and `FACTORYMATE_OWNER_TELEGRAM_ID` (loaded automatically on startup via `python-dotenv`).

```powershell
.\venv\Scripts\python.exe bot.py
```

### Running the Read-Only Procurement API

Ensure `FACTORYMATE_API_KEY` is configured in `.env`.

```powershell
.\venv\Scripts\uvicorn.exe factorymate_api:app --host 127.0.0.1 --port 8001
```

### Running Tests

The project includes automated tests and feature-specific verification scripts (isolated temporary databases are used so `assistant.db` is not altered):

| Test file                   | Purpose                                                     |
| --------------------------- | ----------------------------------------------------------- |
| `test_mvp_features.py`      | Pytest suite for Auto-RFQ, Quote Reader, Cost Comparison, Price Memory, Owner Approval Gate, and FastAPI auth |
| `test_incomplete_quotes.py` | Incomplete quotation and landed-cost calculation testing    |
| `test_whatsapp_retry.py`    | WhatsApp retry and event-processing testing                 |
| `test_backend.py`           | Read/integration smoke check against backend services       |
| `test_gemini_audio.py`      | Gemini audio processing experiment                          |
| `test_gemini_photo.py`      | Gemini image processing experiment                          |

Exact commands to run the test suite:

```powershell
.\venv\Scripts\python.exe -m pytest -v
.\venv\Scripts\python.exe test_incomplete_quotes.py
.\venv\Scripts\python.exe test_whatsapp_retry.py
.\venv\Scripts\python.exe test_backend.py
```

Previously completed and verified tests include:

- MVP pytest suite (`test_mvp_features.py` — 32 unit/mocked tests covering Auto-RFQ concurrency, retry & quotation linkage, Quote Reader text/follow-up/mocked voice & photo, Landed-Cost Comparison by `effective_cost_per_kg` & compatibility, Price Memory normalization & private owner alerts, Owner Approval Gate, Supplier separation/masking/onboarding, WhatsApp completion parity & retry, and FastAPI auth/read-only behavior).
- Backend integration checks (`test_backend.py`).
- Incomplete quotation handling and landed-cost calculation (`test_incomplete_quotes.py`).
- WhatsApp application-level retry handling (`test_whatsapp_retry.py`, simulated delivery).

Live Telegram multi-supplier RFQ delivery, live Telegram owner approval, live Gemini API extraction (`test_gemini_audio.py`, `test_gemini_photo.py`), and live Meta WhatsApp delivery are not claimed as live-verified from mocked unit tests.

## 10. Sample Calculation

**Illustrative example – SAMPLE / TEST DATA**

Suppose a supplier quotes:

| Particular                | Amount (Current Backend Formula) |
| ------------------------- | -------------------------------: |
| Material quantity         |                           100 kg |
| Rate per kg               |                              ₹62 |
| Material cost             |                           ₹6,200 |
| GST at 18% (on material)  |                           ₹1,116 |
| Transportation            |                             ₹900 |
| Final landed cost         |                           ₹8,216 |
| Effective cost per kg     |                        ₹82.16/kg |

Current `cost_service.py` formula (freight GST excluded):

```text
Material Cost = Quantity × Unit Rate

GST Amount = Material Cost × (GST Rate / 100)   [if GST is Extra; 0 if Included]

Final Landed Cost = Material Cost + Transport + GST Amount

Effective Cost per kg = Final Landed Cost / Quantity
```

**Costing Policy Note (GST on Transport):**
The backend (`cost_service.py` and `test_incomplete_quotes.py`) intentionally calculates GST on `Material Cost` only (`₹8,216` in the example above). If a supplier or Goods Transport Agency (GTA) charges GST on transportation as part of a composite supply (`Subtotal = ₹7,100`, `GST at 18% = ₹1,278`, `Total = ₹8,378`), the final tax amount differs. Actual tax treatment on freight must be validated against the supplier's tax invoice before finalizing a purchase.

Suppliers are ranked by **effective cost per kg** ascending, using **estimated total cost** as the tie-breaker, and only compatible materials, grades/specifications, and units are compared.

These figures are illustrative and are not measured customer savings.

## 11. Privacy and Human Approval

FactoryMate follows three important principles:

**AI reads and assists.**
It helps process supplier messages and quotations.

**Code calculates.**
Cost calculations and supplier comparisons are performed by application logic.

**Humans decide.**
The business owner reviews and approves purchases.

FactoryMate does not independently award supplier contracts, place purchases or make payments.

**Limitation (Supplier Opt-In):** Supplier opt-in is currently per supplier, with a single-owner assumption (`FACTORYMATE_OWNER_TELEGRAM_ID`).

## 12. Current Development Status

| Module                           | Status                                                                 |
| -------------------------------- | ---------------------------------------------------------------------- |
| Supplier directory & onboarding  | Implemented & unit-tested (CLI + `/registersupplier`, `/linksupplier`; Telegram IDs masked) |
| Auto-RFQ (draft, preview, send, retry, linkage) | Implemented & unit-tested (live multi-supplier delivery pending 2nd real Telegram-linked supplier) |
| Quotation management & follow-up | Implemented & unit-tested (live Telegram re-test pending for auto follow-up) |
| Quote Reader (text/voice/photo)  | Text unit-tested; voice & photo mocked-tested (live Gemini calls require `GEMINI_API_KEY` verification) |
| Landed-cost comparison (`/kg` & compatibility) | Implemented & unit-tested (single genuine supplier in current `assistant.db`) |
| Price Memory & private alerts    | Implemented & unit-tested (alias-normalized; live owner alert test pending 2nd supplier) |
| Owner Approval Gate              | Implemented & unit-tested (enriched with real terms & reliability; live Telegram test pending) |
| Procurement API (read-only)      | Implemented & tested via `TestClient` (`X-API-Key` auth)               |
| Supplier reliability & terms     | CLI implemented (`0` rows in `assistant.db`); surfaced in owner proposals |
| WhatsApp adapter & retry ledger  | Implemented & tested in mock mode (completion parity aligned)          |
| WhatsApp-first live intake       | Postponed / blocked by Meta account restriction (`131031`)             |
| Buyer-side & Phase 2/3 features  | Planned (see `FACTORYMATE_ROADMAP.md`)                                 |

## 13. Future Roadmap

- Improve quotation extraction accuracy.
- Expand multilingual support for Kannada, Kanglish, Hindi and English.
- Improve supplier follow-up workflows.
- Add more detailed procurement analytics.
- Improve the business-owner dashboard.
- Validate cost-saving potential through real small-business interviews.
- Explore legitimate WhatsApp deployment when account eligibility and verification requirements are met.
- Extend the shared procurement engine to additional small-business sectors.

## 14. Expected Impact

FactoryMate aims to help small businesses:

- Reduce manual quotation comparison.
- Identify hidden procurement costs.
- Make more informed supplier selections.
- Improve material cost estimation.
- Reduce the risk of quoting customer orders at a loss.

**Note:** Savings and business-impact figures have not yet been validated through real customer deployments. They will be measured through user interviews and pilot testing.

## 15. Repository

GitHub:

https://github.com/preethi02042007-tech/FactoryMate

---

**Project:** FactoryMate
**Team:** preethi7443
**Hackathon:** GAVS Hackathon – Tech4Bharat 2026
**Problem Statement:** 4.1 – Small factories overpay for raw materials and quote orders at a loss.
