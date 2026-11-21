# FactoryMate

### Your Smart Manufacturing Partner

**An Agentic AI-powered Procurement and Cost Intelligence Assistant for Small Manufacturers.**

FactoryMate is an early-stage procurement and cost intelligence platform designed to help small manufacturing businesses manage supplier quotations, compare purchasing costs, track material prices and make better purchasing decisions.

---

## 1. Problem Statement

Small manufacturing businesses often depend on manual communication with suppliers to collect quotations and compare prices.

Managing multiple quotations, calculating material costs, GST and transportation expenses, tracking historical prices and preparing customer quotations manually can be time-consuming and error-prone.

Many small manufacturers also lack access to organized procurement tools and structured supplier information.

FactoryMate aims to simplify these activities through a centralized, intelligent procurement and cost intelligence assistant.

## 2. Proposed Solution

FactoryMate aims to provide a messaging-first procurement assistant that helps manufacturers:

- Collect supplier quotations through messaging platforms.
- Extract important quotation details.
- Maintain supplier and quotation records.
- Compare estimated purchasing costs.
- Track historical material prices.
- Identify missing quotation information.
- Prepare supplier follow-up drafts.
- Calculate production costs and expected profit.

The long-term vision is to make FactoryMate accessible through WhatsApp Business, with support for regional languages such as Kannada, Kanglish and Hindi.

## 3. Current Prototype Features

The current Python prototype includes the following features:

### Supplier Management

- Register and maintain supplier details.
- View and search registered suppliers.
- Link supplier Telegram accounts.

### Quotation Management

- Receive supplier messages through a Telegram bot.
- Store incoming messages.
- Extract basic quotation information using Python-based parsing.
- Save quotations in an SQLite database.
- Identify registered and unregistered suppliers.

### Supplier Cost Comparison

- Calculate material cost.
- Include transportation charges.
- Calculate GST on material cost when applicable and sufficient information is available.
- Compare registered supplier quotations.
- Rank quotations by estimated total cost.

### Supplier Price History

- Retrieve historical quotation records.
- Track changes in material prices.
- Display first and latest recorded prices.

### Supplier Follow-up Assistant

- Identify missing quotation information.
- Generate follow-up message drafts.
- Flag unregistered suppliers.
- Keep follow-up messages under human control.

**Note:** Follow-up messages are generated as drafts. Automatic supplier messaging is not implemented.

### Customer Order Costing

- Calculate raw material expenses.
- Include labour, transportation and other expenses.
- Calculate total production cost.
- Estimate expected profit and profit margin.

### Supplier Delivery and Payment Terms

- Scan quotation messages for delivery and payment terms.
- Identify missing information.
- Flag quotations requiring clarification.

### Supplier Reliability Tracking

- Record delivery performance and quality issues.
- Generate basic supplier reliability reports.
- Display performance history when records are available.

### FactoryMate Command Center

A central Python command-line interface provides access to the individual project modules.

## 4. How FactoryMate Works

The current prototype follows this workflow:

1. A supplier sends a quotation through the Telegram testing interface.
2. FactoryMate stores the incoming message.
3. The quotation parser extracts available details such as material, quantity, price, GST and transportation.
4. The system identifies the supplier using registered supplier information when possible.
5. The quotation service stores the quotation in the shared SQLite database.
6. The cost service calculates and compares estimated quotation costs.
7. The manufacturer can review quotation details and make purchasing decisions.

The current extraction process uses basic Python parsing rules. Advanced AI-based extraction is part of the future roadmap.

## 5. Phase 2 — Shared Backend Integration

Phase 2 focused on integrating the individual project modules through reusable backend services.

Instead of maintaining separate database operations in different modules, FactoryMate now uses shared services.

### Shared Backend Services

| Service                  | Responsibility                            |
| ------------------------ | ----------------------------------------- |
| `database.py`            | Database connection and initialization    |
| `supplier_service.py`    | Supplier registration and retrieval       |
| `quotation_service.py`   | Saving and retrieving quotations          |
| `message_service.py`     | Storing and retrieving messages           |
| `cost_service.py`        | Quotation cost calculation and comparison |
| `performance_service.py` | Supplier performance tracking             |

### Integration Improvements

- Centralized SQLite database access.
- Reusable supplier and quotation functions.
- Shared message storage.
- Common cost calculation logic.
- Integrated supplier performance records.
- Refactored existing modules to use shared services.
- Backend integration testing through `test_backend.py`.

The backend integration test verifies the database and the shared supplier, quotation, cost, message and performance services.

## 6. Technology Stack

| Technology                 | Purpose                             |
| -------------------------- | ----------------------------------- |
| Python                     | Core application and business logic |
| Telegram Bot API           | Temporary messaging prototype       |
| SQLite                     | Local database                      |
| Python regular expressions | Basic quotation extraction          |
| Python modules             | Shared backend services             |
| Visual Studio Code         | Development environment             |
| Git                        | Version control                     |
| GitHub                     | Source code repository              |

## 7. Project Structure

```text
FactoryMate/
│
├── bot.py
├── factorymate.py
│
├── database.py
├── supplier_service.py
├── quotation_service.py
├── message_service.py
├── cost_service.py
├── performance_service.py
│
├── quote_parser.py
├── supplier_directory.py
├── view_quotations.py
├── supplier_comparison.py
├── price_history.py
├── followup.py
├── order_costing.py
├── supplier_terms.py
├── supplier_reliability.py
│
├── cost_comparison.py
├── performance_service.py
├── test_backend.py
│
├── README.md
└── .gitignore
```

The local SQLite database, virtual environment, private configuration and test records are excluded from the public repository through `.gitignore`.

## 8. Running the Project

### Prerequisites

- Python installed on your computer.
- Git installed.
- A Telegram bot token for testing the messaging interface.

### Step 1: Clone the repository

```bash
git clone https://github.com/preethi02042007-tech/FactoryMate.git
cd FactoryMate
```

### Step 2: Create a virtual environment

```bash
python -m venv venv
```

### Step 3: Activate the virtual environment

**Windows PowerShell:**

```powershell
.\venv\Scripts\Activate.ps1
```

### Step 4: Install the Telegram dependency

```bash
python -m pip install python-telegram-bot==22.8
```

### Step 5: Configure the Telegram bot token

Set the token as a private environment variable in PowerShell:

```powershell
$env:TELEGRAM_TOKEN="YOUR_TELEGRAM_BOT_TOKEN"
```

Replace the placeholder with your own token. Never publish your actual token in GitHub or share it publicly.

### Step 6: Run FactoryMate

```bash
python factorymate.py
```

### Step 7: Run backend integration tests

```bash
python test_backend.py
```

A successful backend test displays the working status of the database and shared
