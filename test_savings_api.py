"""Isolated automated tests for GET /api/v1/savings in factorymate_api.py.

All tests construct temporary SQLite fixture databases inside pytest's
``tmp_path`` and never open, read, initialize, or modify production data.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from fastapi.testclient import TestClient

import bot
import database
import factorymate_api

OWNER_CHAT_ID = 999001
API_KEY = "test-savings-api-key"


class _SpyBot:
    def __init__(self):
        self.sent_messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent_messages.append((chat_id, text))


class _FakeMessage:
    def __init__(self, chat_id, text="", message_id=101):
        self.chat_id = chat_id
        self.message_id = message_id
        self.text = text
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


def _utc_days_ago(days, *, hours=0):
    dt = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _init_temp_db(tmp_path, monkeypatch, name="savings_api_test.db"):
    db_file = tmp_path / name
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_CHAT_ID))
    monkeypatch.setenv("FACTORYMATE_API_KEY", API_KEY)
    database.initialize_database()
    return db_file


def _insert_supplier(
    db_file,
    *,
    name="Alpha Metals",
    company="Alpha Steels Pvt Ltd",
    phone="+919876501111",
    telegram_chat_id=77110011,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO suppliers (
                supplier_name, company_name, phone_number, telegram_chat_id
            ) VALUES (?, ?, ?, ?)
            """,
            (name, company, phone, telegram_chat_id),
        )
        conn.commit()
        return cur.lastrowid


def _insert_quotation(
    db_file,
    *,
    supplier_id,
    supplier_label="Alpha Steels Pvt Ltd",
    material="Mild Steel Sheet 2mm",
    quantity_kg=100,
    price_per_kg=65,
    gst="Extra",
    gst_rate=18,
    transport=500,
    status="COMPLETE",
    original_message="Mild Steel Sheet 2mm 100 kg",
    created=None,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO quotations (
                supplier_id, supplier, material, quantity_kg, price_per_kg,
                gst, gst_rate, transport, transport_status, status,
                original_message, created
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'KNOWN_AMOUNT', ?, ?, ?)
            """,
            (
                supplier_id,
                supplier_label,
                material,
                quantity_kg,
                price_per_kg,
                gst,
                gst_rate,
                transport,
                status,
                original_message,
                created or _utc_days_ago(2),
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_purchase_decision(
    db_file,
    *,
    quotation_id,
    decision_status="APPROVED",
    decided_at=None,
    owner_telegram_id=OWNER_CHAT_ID,
):
    ts = decided_at or _utc_days_ago(2)
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO purchase_decisions (
                quotation_id, proposed_by_chat_id, decision_status,
                owner_telegram_id, created_at, decided_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                quotation_id,
                owner_telegram_id,
                decision_status,
                owner_telegram_id,
                ts,
                ts,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_customer_quote(
    db_file,
    *,
    material="MS Bracket",
    total_cost="10000.00",
    min_margin_pct="15.00",
    minimum_safe_price="11764.71",
    proposed_price="11000.00",
    actual_margin_pct="9.09",
    shortfall="764.71",
    loss_amount="0.00",
    guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
    status="BLOCKED_BELOW_MIN_MARGIN",
    created_at=None,
    decided_at=None,
):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO customer_quotes (
                owner_telegram_id, customer_label, material, quantity_kg, hours_estimate,
                material_rate_per_kg, hourly_rate, power_cost_per_hour,
                waste_pct, rework_pct, target_margin_pct, min_margin_pct,
                material_cost, waste_cost, labour_cost, power_cost, rework_cost,
                total_cost, suggested_price, minimum_safe_price,
                proposed_price, actual_margin_pct, shortfall, loss_amount,
                guardrail_status, status, created_at, decided_at
            ) VALUES (
                ?, 'Private Buyer 9876508888', ?, '100.00', '5.00',
                '70.00', '250.00', '60.00',
                '5.00', '2.00', '25.00', ?,
                '7000.00', '350.00', '1250.00', '300.00', '178.00',
                ?, '13333.33', ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            """,
            (
                OWNER_CHAT_ID,
                material,
                min_margin_pct,
                total_cost,
                minimum_safe_price,
                proposed_price,
                actual_margin_pct,
                shortfall,
                loss_amount,
                guardrail_status,
                status,
                created_at or _utc_days_ago(1),
                decided_at,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _assert_no_float_values(obj, path="root"):
    if isinstance(obj, float):
        raise AssertionError(f"Unexpected float at {path}: {obj!r}")
    if isinstance(obj, str):
        assert "Decimal(" not in obj, f"Unexpected Decimal repr at {path}: {obj!r}"
    elif isinstance(obj, dict):
        for key, val in obj.items():
            _assert_no_float_values(val, f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, val in enumerate(obj):
            _assert_no_float_values(val, f"{path}[{idx}]")


def test_01_savings_api_auth_401_503_and_readonly(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    client = TestClient(factorymate_api.app)

    assert client.get("/api/v1/savings").status_code == 401
    assert client.get("/api/v1/savings", headers={"X-API-Key": "wrong-key"}).status_code == 401
    assert client.post("/api/v1/savings", headers={"X-API-Key": API_KEY}).status_code == 405
    assert client.put("/api/v1/savings", headers={"X-API-Key": API_KEY}).status_code == 405
    assert client.delete("/api/v1/savings", headers={"X-API-Key": API_KEY}).status_code == 405

    monkeypatch.delenv("FACTORYMATE_API_KEY", raising=False)
    assert client.get("/api/v1/savings", headers={"X-API-Key": API_KEY}).status_code == 503


def test_02_savings_api_200_empty_db_preserves_not_enough_history(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    client = TestClient(factorymate_api.app)

    res = client.get("/api/v1/savings", headers={"X-API-Key": API_KEY})
    assert res.status_code == 200
    body = res.json()
    _assert_no_float_values(body)

    assert body["period_days"] == 30
    assert body["baseline_days"] == 180
    assert body["procurement_savings"]["status"] == "NOT_ENOUGH_HISTORY"
    assert body["procurement_savings"]["user_summary"] == "Not enough history"
    assert body["quote_spread"]["status"] == "NOT_ENOUGH_HISTORY"
    assert body["quote_spread"]["user_summary"] == "Not enough history"


def test_03_savings_api_422_on_invalid_params(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    client = TestClient(factorymate_api.app)
    headers = {"X-API-Key": API_KEY}

    for bad in ("0", "-1", "3651", "abc", "30.5", "", "true", "false"):
        res_p = client.get("/api/v1/savings", params={"period_days": bad}, headers=headers)
        assert res_p.status_code == 422, f"Expected 422 for period_days={bad!r}, got {res_p.status_code}"

        res_b = client.get("/api/v1/savings", params={"baseline_days": bad}, headers=headers)
        assert res_b.status_code == 422, f"Expected 422 for baseline_days={bad!r}, got {res_b.status_code}"

    assert client.get(
        "/api/v1/savings",
        params={"period_days": 1, "baseline_days": 3650},
        headers=headers,
    ).status_code == 200


def test_04_savings_api_matches_telegram_figures_and_lookback(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a = _insert_supplier(
        db,
        name="Alpha Metals",
        company="Alpha Steels Pvt Ltd",
        phone="+919876501111",
        telegram_chat_id=77110011,
    )
    sup_b = _insert_supplier(
        db,
        name="Beta Alloys",
        company="Beta Alloys Corp",
        phone="+919876502222",
        telegram_chat_id=77110022,
    )

    # Baseline 45 days ago: Rs 65/kg + 18% GST + Rs 500 = Rs 8170 / 100 = 81.70/kg
    q_old = _insert_quotation(
        db,
        supplier_id=sup_a,
        supplier_label="Alpha Steels Pvt Ltd",
        price_per_kg=65,
        gst="Extra",
        gst_rate=18,
        transport=500,
        created=_utc_days_ago(45),
    )
    _insert_purchase_decision(db, quotation_id=q_old, decided_at=_utc_days_ago(45))

    # Actual 5 days ago: Rs 60/kg + 18% GST + Rs 436 = Rs 7516 / 100 = 75.16/kg (saving Rs 654.00)
    q_new = _insert_quotation(
        db,
        supplier_id=sup_b,
        supplier_label="Beta Alloys Corp",
        price_per_kg=60,
        gst="Extra",
        gst_rate=18,
        transport=436,
        created=_utc_days_ago(5),
    )
    _insert_purchase_decision(db, quotation_id=q_new, decided_at=_utc_days_ago(5))

    _insert_customer_quote(
        db,
        material="MS Bracket",
        shortfall="764.71",
        loss_amount="0.00",
        guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
        status="BLOCKED_BELOW_MIN_MARGIN",
    )
    _insert_customer_quote(
        db,
        material="Copper Busbar",
        total_cost="6000.00",
        min_margin_pct="10.00",
        minimum_safe_price="6666.67",
        proposed_price="5000.00",
        actual_margin_pct="-20.00",
        shortfall="1666.67",
        loss_amount="1000.00",
        guardrail_status="BLOCKED_BELOW_COST",
        status="BLOCKED_BELOW_COST",
    )

    client = TestClient(factorymate_api.app)
    headers = {"X-API-Key": API_KEY}

    # 30d period, 180d baseline -> saving 654.00, spread Not enough history
    res30 = client.get("/api/v1/savings", headers=headers)
    assert res30.status_code == 200
    body30 = res30.json()
    _assert_no_float_values(body30)

    proc30 = body30["procurement_savings"]
    assert proc30["status"] == "OK"
    assert proc30["net_saving_display"] == "654.00"
    assert proc30["gross_savings_display"] == "654.00"
    assert proc30["price_increases_display"] == "0.00"
    assert proc30["eligible_pairs_count"] == 1
    assert isinstance(proc30["net_saving_display"], str)
    assert body30["quote_spread"]["user_summary"] == "Not enough history"

    prot30 = body30["quote_protection"]["categories"]
    assert prot30["blocked_below_min_margin_not_overridden"]["count"] == 1
    assert prot30["blocked_below_min_margin_not_overridden"]["flagged_shortfall_display"] == "764.71"
    assert prot30["blocked_below_cost_not_overridden"]["count"] == 1
    assert prot30["blocked_below_cost_not_overridden"]["flagged_loss_display"] == "1000.00"
    assert prot30["blocked_below_cost_not_overridden"]["flagged_shortfall_display"] == "1666.67"

    # Compare directly against Telegram /savings and /savings 90 output
    async def _run_tg(args):
        spy = _SpyBot()
        msg = _FakeMessage(OWNER_CHAT_ID)
        upd = SimpleNamespace(
            effective_chat=SimpleNamespace(id=OWNER_CHAT_ID, type="private"),
            effective_user=SimpleNamespace(id=OWNER_CHAT_ID, is_bot=False),
            message=msg,
        )
        ctx = SimpleNamespace(args=args, user_data={}, bot=spy)
        await bot.savings_command(upd, ctx)
        return msg.replies[-1]

    tg_30 = asyncio.run(_run_tg([]))
    assert f"Saving at approval (net): Rs {proc30['net_saving_display']}" in tg_30
    assert f"Gross savings at approval: Rs {proc30['gross_savings_display']}" in tg_30
    assert f"Price increases at approval: Rs {proc30['price_increases_display']}" in tg_30
    assert f"Flagged shortfall: Rs {prot30['blocked_below_min_margin_not_overridden']['flagged_shortfall_display']}" in tg_30
    assert f"Flagged loss: Rs {prot30['blocked_below_cost_not_overridden']['flagged_loss_display']}" in tg_30
    assert body30["quote_spread"]["user_summary"] in tg_30

    # 90d period, 180d baseline -> spread now has 1 qualifying group (75.16 to 81.70, spread 6.54)
    res90 = client.get(
        "/api/v1/savings",
        params={"period_days": 90, "baseline_days": 180},
        headers=headers,
    )
    assert res90.status_code == 200
    body90 = res90.json()
    _assert_no_float_values(body90)
    assert body90["quote_spread"]["status"] == "OK"
    assert body90["quote_spread"]["qualifying_groups_count"] == 1
    grp = body90["quote_spread"]["groups"][0]
    assert grp["min_landed_rate_per_kg_display"] == "75.16"
    assert grp["max_landed_rate_per_kg_display"] == "81.70"
    assert grp["spread_per_kg_display"] == "6.54"

    tg_90 = asyncio.run(_run_tg(["90"]))
    assert f"Rs {grp['min_landed_rate_per_kg_display']}/kg to Rs {grp['max_landed_rate_per_kg_display']}/kg" in tg_90
    assert f"spread Rs {grp['spread_per_kg_display']}/kg" in tg_90

    # baseline_days=30 excludes the 45-day-old baseline as outside_lookback_window
    res_narrow = client.get(
        "/api/v1/savings",
        params={"period_days": 30, "baseline_days": 30},
        headers=headers,
    )
    assert res_narrow.status_code == 200
    narrow_proc = res_narrow.json()["procurement_savings"]
    assert narrow_proc["status"] == "NOT_ENOUGH_HISTORY"
    assert narrow_proc["user_summary"] == "Not enough history"
    assert narrow_proc["exclusions_by_reason"]["outside_lookback_window"] == 1


def test_05_savings_api_masks_all_telegram_ids_and_phones(tmp_path, monkeypatch):
    db = _init_temp_db(tmp_path, monkeypatch)
    sup_tg = 77119988
    sup_phone = "+919876501234"
    embedded_phone = "98765 09999"
    prefixed_phone = "09876507777"
    embedded_email = "ravi@metals.example"

    sup_id = _insert_supplier(
        db,
        name=f"Ravi {embedded_phone}",
        company=f"Ravi Metals +91 {embedded_phone} ({embedded_email})",
        phone=sup_phone,
        telegram_chat_id=sup_tg,
    )
    q1 = _insert_quotation(
        db,
        supplier_id=sup_id,
        supplier_label=f"Ravi Metals {prefixed_phone}",
        price_per_kg=70,
        gst="Included",
        gst_rate=None,
        transport=0,
        created=_utc_days_ago(10),
    )
    _insert_purchase_decision(db, quotation_id=q1, decided_at=_utc_days_ago(10))
    _insert_customer_quote(db)

    client = TestClient(factorymate_api.app)
    res = client.get("/api/v1/savings", headers={"X-API-Key": API_KEY})
    assert res.status_code == 200
    raw_json = json.dumps(res.json())

    for sensitive in (
        str(OWNER_CHAT_ID),
        str(sup_tg),
        sup_phone,
        "9876501234",
        embedded_phone,
        "09999",
        prefixed_phone,
        embedded_email,
        "9876508888",
        "Private Buyer",
    ):
        assert sensitive not in raw_json

    assert "****9999" in raw_json
    assert "***@***" in raw_json

    sanitized_dict = factorymate_api._sanitize_savings_value({
        "owner_telegram_id": OWNER_CHAT_ID,
        "phone_number": sup_phone,
        "customer_label": "Private Buyer 9876508888",
        "note": f"Call {prefixed_phone} or {embedded_email}",
    })
    assert str(OWNER_CHAT_ID) not in json.dumps(sanitized_dict)
    assert "9876501234" not in json.dumps(sanitized_dict)
    assert "9876508888" not in json.dumps(sanitized_dict)
    assert prefixed_phone not in json.dumps(sanitized_dict)
    assert embedded_email not in json.dumps(sanitized_dict)
    assert sanitized_dict["note"] == "Call ****7777 or ***@***"


def test_06_savings_api_fixture_isolated_and_readonly(tmp_path, monkeypatch):
    fixture_db = _init_temp_db(tmp_path, monkeypatch)
    sup_id = _insert_supplier(db_file=fixture_db)
    q1 = _insert_quotation(fixture_db, supplier_id=sup_id, created=_utc_days_ago(10))
    _insert_purchase_decision(fixture_db, quotation_id=q1, decided_at=_utc_days_ago(10))

    pre_size = fixture_db.stat().st_size
    pre_hash = hashlib.sha256(fixture_db.read_bytes()).hexdigest()

    opened_targets = []
    real_connect = sqlite3.connect

    def spy_connect(database_arg, *args, **kwargs):
        opened_targets.append(str(database_arg))
        return real_connect(database_arg, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy_connect)

    client = TestClient(factorymate_api.app)
    headers = {"X-API-Key": API_KEY}
    assert client.get("/api/v1/savings", headers=headers).status_code == 200
    assert client.get("/api/v1/savings", params={"period_days": 0}, headers=headers).status_code == 422

    assert len(opened_targets) == 3
    expected_uri = f"file:{fixture_db.resolve().as_posix()}?mode=ro"
    assert all(target == expected_uri for target in opened_targets)
    assert all("assistant" not in Path(target.split("?")[0]).name.lower() for target in opened_targets)

    assert fixture_db.stat().st_size == pre_size
    assert hashlib.sha256(fixture_db.read_bytes()).hexdigest() == pre_hash

    root = Path(__file__).resolve().parent
    assert "assistant" + ".db" not in Path(__file__).read_text(encoding="utf-8")
    assert "assistant" + ".db" not in (root / "factorymate_api.py").read_text(encoding="utf-8")
