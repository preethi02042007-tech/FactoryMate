"""Isolated automated tests for FactoryMate Commit 3 owner-only Telegram /savings."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3
from types import SimpleNamespace

import bot
import database
from savings import (
    GST_MATERIAL_ONLY_NOTE,
    LABEL_FIRST_RECORDED_BASELINE,
    LABEL_FIRST_RECORDED_UNPAIRED,
    QUOTE_PROTECTION_LIMITATION,
    QUOTE_SPREAD_LABEL,
    REASON_INCOMPLETE_QUOTATION,
    REASON_SAMPLE_SUPPLIER,
    REASON_UNAPPROVED_DECISION,
    REASON_UNMATCHED_MATERIAL_OR_SPECS,
    REJECTED_QUOTE_LABEL,
    TELEGRAM_MAX_MESSAGE_CHARS,
    format_savings_telegram_report,
)

OWNER_CHAT_ID = 999001
NON_OWNER_CHAT_ID = 888777


class SpyBot:
    def __init__(self):
        self.sent_messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent_messages.append((chat_id, text))


class FakeMessage:
    def __init__(self, chat_id, text="", message_id=101):
        self.chat_id = chat_id
        self.message_id = message_id
        self.text = text
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


_UNSET = object()


def _make_update(
    chat_id,
    text="",
    message_id=101,
    *,
    chat_type="private",
    user_id=_UNSET,
    is_bot=False,
    include_chat=True,
):
    resolved_user_id = chat_id if user_id is _UNSET else user_id
    eff_user = (
        None
        if resolved_user_id is None
        else SimpleNamespace(id=resolved_user_id, is_bot=is_bot)
    )
    eff_chat = SimpleNamespace(id=chat_id, type=chat_type) if include_chat else None
    msg = FakeMessage(chat_id, text=text, message_id=message_id)
    upd = SimpleNamespace(
        effective_chat=eff_chat,
        effective_user=eff_user,
        message=msg,
    )
    return upd, msg


def _make_context(args=None, spy_bot=None):
    return SimpleNamespace(
        args=list(args or []),
        user_data={},
        bot=spy_bot if spy_bot is not None else SpyBot(),
    )


def _init_temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_savings_telegram.db"
    monkeypatch.setattr(database, "DB_PATH", db_file)
    monkeypatch.setenv("FACTORYMATE_OWNER_TELEGRAM_ID", str(OWNER_CHAT_ID))
    database.initialize_database()
    return db_file


def _utc_days_ago(days, *, hours=0):
    dt = datetime.now(timezone.utc) - timedelta(days=days, hours=hours)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _insert_supplier(db_file, *, name, company, telegram_chat_id, phone="9999900001"):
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
    supplier_label,
    material="Mild Steel Sheet",
    quantity_kg=100,
    price_per_kg=70,
    gst="Extra",
    gst_rate=18,
    transport=500,
    transport_status="INCLUDED",
    status="COMPLETE",
    original_message="Mild Steel Sheet 2mm 100 kg",
    created=None,
):
    created_ts = created or _utc_days_ago(2)
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO quotations (
                supplier_id, supplier, material, quantity_kg, price_per_kg,
                gst, gst_rate, transport, transport_status, status,
                original_message, created
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                transport_status,
                status,
                original_message,
                created_ts,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _insert_purchase_decision(db_file, *, quotation_id, decided_at, status="APPROVED"):
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO purchase_decisions (
                quotation_id, decision_status, owner_telegram_id, decided_at
            ) VALUES (?, ?, ?, ?)
            """,
            (quotation_id, status, OWNER_CHAT_ID, decided_at),
        )
        conn.commit()
        return cur.lastrowid


def _insert_customer_quote(
    db_file,
    *,
    material="Mild Steel Sheet",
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
    ts = created_at or _utc_days_ago(2)
    with sqlite3.connect(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO customer_quotes (
                owner_telegram_id, material, quantity_kg, hours_estimate,
                material_rate_per_kg, hourly_rate, power_cost_per_hour,
                waste_pct, rework_pct, target_margin_pct, min_margin_pct,
                material_cost, waste_cost, labour_cost, power_cost, rework_cost,
                total_cost, suggested_price, minimum_safe_price,
                proposed_price, actual_margin_pct, shortfall, loss_amount,
                guardrail_status, status, created_at, decided_at
            ) VALUES (
                ?, ?, '100.00', '5.00',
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
                ts,
                decided_at,
            ),
        )
        conn.commit()
        return cur.lastrowid


def test_01_savings_requires_owner_authorization(tmp_path, monkeypatch):
    """Non-owners and missing owner config must be refused with no report leaks."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        spy = SpyBot()
        upd, msg = _make_update(NON_OWNER_CHAT_ID, text="/savings")
        await bot.savings_command(upd, _make_context([], spy_bot=spy))
        assert "Unauthorized" in msg.replies[-1]
        assert spy.sent_messages == []

        # Missing owner config
        monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
        upd2, msg2 = _make_update(OWNER_CHAT_ID, text="/savings")
        await bot.savings_command(upd2, _make_context([], spy_bot=spy))
        assert "not configured" in msg2.replies[-1]
        assert spy.sent_messages == []

    asyncio.run(run())


def test_02_savings_invalid_periods_rejected_without_default_fallback(tmp_path, monkeypatch):
    """Invalid periods (0, -1, abc, 99999, floats, extra args) must be rejected without falling back to 30."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        for bad_args in (["0"], ["-1"], ["abc"], ["99999"], ["30.5"], ["90", "extra"]):
            spy = SpyBot()
            upd, msg = _make_update(OWNER_CHAT_ID)
            await bot.savings_command(upd, _make_context(bad_args, spy_bot=spy))
            reply = msg.replies[-1]
            assert "Invalid period" in reply, f"Expected explicit rejection for args={bad_args}"
            assert "FACTORYMATE SAVINGS" not in reply
            assert spy.sent_messages == []

    asyncio.run(run())


def test_03_savings_default_30d_and_custom_90d_window_plus_sections_and_privacy(tmp_path, monkeypatch):
    """Test default 30d window, custom /savings 90, all 3 sections, Decimal formatting, and zero leaks."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a_tg = 77110011
    sup_b_tg = 77110022
    sup_a_phone = "9876501111"
    sup_b_phone = "9876502222"

    sup_a = _insert_supplier(
        db,
        name="Alpha Metals",
        company="Alpha Steels Pvt Ltd",
        telegram_chat_id=sup_a_tg,
        phone=sup_a_phone,
    )
    sup_b = _insert_supplier(
        db,
        name="Beta Alloys",
        company="Beta Alloys Corp",
        telegram_chat_id=sup_b_tg,
        phone=sup_b_phone,
    )

    # Prior qualifying baseline 45 days ago: rate Rs 65/kg + 18% GST + Rs 500 = Rs 8170 / 100 = 81.70/kg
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

    # Recent qualifying approval 5 days ago: rate Rs 60/kg + 18% GST + Rs 436 -> 75.16/kg (saving Rs 654.00)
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

    # Customer quote records inside last 30 days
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
    _insert_customer_quote(
        db,
        material="Rejected Flange",
        total_cost="6000.00",
        min_margin_pct="10.00",
        minimum_safe_price="6666.67",
        proposed_price="5000.00",
        actual_margin_pct="-20.00",
        shortfall="1666.67",
        loss_amount="1000.00",
        guardrail_status="BLOCKED_BELOW_COST",
        status="REJECTED",
        decided_at=_utc_days_ago(1),
    )

    async def run():
        # Default /savings (30 days): baseline was 45d ago (within 180d look-back!), spread only has q_new inside 30d
        spy30 = SpyBot()
        upd30, msg30 = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd30, _make_context([], spy_bot=spy30))
        rep30 = msg30.replies[-1]

        assert len(rep30) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "Last 30 days" in rep30
        assert "As of (UTC): " in rep30
        assert "1. PROCUREMENT SAVINGS (OWNER APPROVAL ONLY)" in rep30
        assert "Based on owner approval only, not confirmed purchase, invoice, or delivery." in rep30
        assert GST_MATERIAL_ONLY_NOTE in rep30
        assert "(81.70 - 75.16) x 100.00 = Rs 654.00 [SAVING]" in rep30
        assert "Saving at approval (net): Rs 654.00" in rep30
        assert "Gross savings at approval: Rs 654.00" in rep30
        assert "Price increases at approval: Rs 0.00" in rep30
        assert "2. CUSTOMER QUOTE PROTECTION" in rep30
        assert "Flagged shortfall: Rs 764.71" in rep30
        assert "Flagged loss: Rs 1000.00" in rep30
        assert "Flagged shortfall: Rs 1666.67" in rep30
        assert REJECTED_QUOTE_LABEL in rep30
        assert "Rejected by owner (reason not recorded): 1" in rep30
        assert QUOTE_PROTECTION_LIMITATION in rep30
        assert "3. SUPPLIER QUOTE SPREAD" in rep30
        assert "Status: Not enough history" in rep30
        assert QUOTE_SPREAD_LABEL in rep30
        assert "Decimal(" not in rep30

        # Privacy & no external sends
        for secret in (str(OWNER_CHAT_ID), str(sup_a_tg), str(sup_b_tg), sup_a_phone, sup_b_phone):
            assert secret not in rep30
        assert spy30.sent_messages == []

        # Custom /savings 90: spread now includes both q_old (45d) and q_new (5d),
        # and baseline q_old inside 90d appears under Baseline-only decisions!
        spy90 = SpyBot()
        upd90, msg90 = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd90, _make_context(["90"], spy_bot=spy90))
        rep90 = msg90.replies[-1]

        assert len(rep90) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "Last 90 days" in rep90
        assert "As of (UTC): " in rep90
        assert LABEL_FIRST_RECORDED_BASELINE in rep90
        assert "(81.70 - 75.16) x 100.00 = Rs 654.00 [SAVING]" in rep90
        assert GST_MATERIAL_ONLY_NOTE in rep90
        assert "Qualifying groups: 1" in rep90
        assert "Rs 75.16/kg to Rs 81.70/kg" in rep90
        assert "spread Rs 6.54/kg" in rep90
        assert spy90.sent_messages == []

    asyncio.run(run())


def test_04_savings_caps_lists_at_5_with_and_n_more_and_stays_under_4096(tmp_path, monkeypatch):
    """Long reports must cap every item list at 5 with 'and N more' and stay < 4096 chars."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a = _insert_supplier(db, name="A", company="Alpha Steels", telegram_chat_id=66001, phone="9000011111")
    sup_b = _insert_supplier(db, name="B", company="Beta Steels", telegram_chat_id=66002, phone="9000022222")

    # Seed 8 pairs across 8 distinct materials, plus 8 spread groups, plus 8 blocked customer quotes
    for idx in range(1, 9):
        mat = f"Material Type {idx:02d} 2mm"
        q1 = _insert_quotation(
            db,
            supplier_id=sup_a,
            supplier_label="Alpha Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=80,
            gst="Included",
            gst_rate=None,
            transport=0,
            created=_utc_days_ago(10 + idx),
        )
        _insert_purchase_decision(db, quotation_id=q1, decided_at=_utc_days_ago(10 + idx))

        q2 = _insert_quotation(
            db,
            supplier_id=sup_b,
            supplier_label="Beta Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=70,
            gst="Included",
            gst_rate=None,
            transport=0,
            created=_utc_days_ago(idx),
        )
        _insert_purchase_decision(db, quotation_id=q2, decided_at=_utc_days_ago(idx))

        _insert_customer_quote(
            db,
            material=f"Blocked Part {idx:02d} " + ("X" * 35),
            shortfall="500.00",
            guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
            status="BLOCKED_BELOW_MIN_MARGIN",
        )

    async def run():
        upd, msg = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd, _make_context([]))
        reply = msg.replies[-1]

        assert len(reply) < TELEGRAM_MAX_MESSAGE_CHARS
        assert reply.count("... and 3 more") == 4
        assert QUOTE_PROTECTION_LIMITATION in reply
        assert QUOTE_SPREAD_LABEL in reply

        sec1 = reply.split("2. CUSTOMER QUOTE PROTECTION")[0]
        sec2 = reply.split("2. CUSTOMER QUOTE PROTECTION")[1].split("3. SUPPLIER QUOTE SPREAD")[0]
        sec3 = reply.split("3. SUPPLIER QUOTE SPREAD")[1]

        pairs_block, baseline_block = sec1.split("Baseline-only decisions:")
        assert len([ln for ln in pairs_block.splitlines() if ln.startswith("  - ")]) == 5
        assert len([ln for ln in baseline_block.splitlines() if ln.startswith("  - ")]) == 5
        assert LABEL_FIRST_RECORDED_BASELINE in baseline_block
        assert "Procurement exclusion reasons:" not in sec1
        assert len([ln for ln in sec2.splitlines() if ln.startswith("  - ")]) == 5
        assert len([ln for ln in sec3.splitlines() if ln.startswith("  - ")]) == 5

        # Both pairs and baseline-only items sort chronologically ascending, so newest 3 (idx 03, 02, 01) are omitted from first 5
        assert "Material Type 01" not in pairs_block
        assert "Material Type 01" not in baseline_block
        # Blocked customer quotes inserted sequentially (idx 06, 07, 08 omitted after first 5)
        assert "Blocked Part 08" not in sec2

    asyncio.run(run())


def test_05_savings_fallback_slash_dispatch_and_empty_db(tmp_path, monkeypatch):
    """Fallback /savings command dispatch via on_text works cleanly and handles empty history safely."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        upd, msg = _make_update(OWNER_CHAT_ID, text="/savings 14")
        await bot.on_text(upd, _make_context([]))
        reply = msg.replies[-1]
        assert len(reply) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "Last 14 days" in reply
        assert "Status: Not enough history" in reply
        assert QUOTE_PROTECTION_LIMITATION in reply
        assert QUOTE_SPREAD_LABEL in reply

        # Non-owner via fallback slash text is still refused
        upd2, msg2 = _make_update(NON_OWNER_CHAT_ID, text="/savings 14")
        await bot.on_text(upd2, _make_context([]))
        assert "Unauthorized" in msg2.replies[-1]

    asyncio.run(run())


def test_06_formatter_extreme_payload_never_exceeds_4096():
    """Even with artificially oversized category item sets, formatter stays strictly < 4096 characters."""

    many_pairs = [
        {
            "actual": {"material": f"Extremely Long Material Spec {idx}", "supplier_label": f"Supplier Name {idx}"},
            "derivation": {
                "saving_at_approval_display": Decimal("10.00"),
                "direction": "SAVING",
                "baseline_landed_rate_per_kg_display": Decimal("80.00"),
                "actual_landed_rate_per_kg_display": Decimal("70.00"),
                "actual_quantity_kg_display": Decimal("100.00"),
            },
        }
        for idx in range(50)
    ]
    proc = {
        "status": "OK",
        "net_saving_display": Decimal("500.00"),
        "gross_savings_display": Decimal("500.00"),
        "price_increases_display": Decimal("0.00"),
        "eligible_pairs_count": 50,
        "baseline_only_decisions_count": 1,
        "excluded_records_count": 0,
        "pairs": many_pairs,
    }
    prot = {
        "limitation": QUOTE_PROTECTION_LIMITATION,
        "categories": {
            "blocked_below_min_margin_not_overridden": {
                "count": 1,
                "flagged_shortfall_display": Decimal("500.00"),
                "items": [],
            },
            "blocked_below_cost_not_overridden": {
                "count": 1,
                "flagged_loss_display": Decimal("200.00"),
                "flagged_shortfall_display": Decimal("400.00"),
                "items": [],
            },
            "overridden_quotes": {
                "count": 0,
                "below_min_margin_count": 0,
                "below_cost_count": 0,
                "shortfall_total_display": Decimal("0.00"),
                "loss_total_display": Decimal("0.00"),
                "items": [],
            },
            "clean_approved_quotes": {"count": 0, "items": []},
            "rejected_quotes": {
                "count": 1,
                "label": REJECTED_QUOTE_LABEL,
                "with_blocked_guardrail_count": 1,
                "without_blocked_guardrail_count": 0,
                "items": [],
            },
        },
    }
    spr = {
        "status": "OK",
        "label": QUOTE_SPREAD_LABEL,
        "qualifying_groups_count": 1,
        "excluded_quotations_count": 0,
        "groups": [],
    }

    report = format_savings_telegram_report(proc, prot, spr, max_items=50)
    assert len(report) < TELEGRAM_MAX_MESSAGE_CHARS
    assert "Rs 500.00" in report
    assert "Decimal(" not in report
    assert REJECTED_QUOTE_LABEL in report
    assert QUOTE_PROTECTION_LIMITATION in report
    assert QUOTE_SPREAD_LABEL in report


def test_07_audit_fields_and_exclusion_reasons_in_telegram_report(tmp_path, monkeypatch):
    """Report shows UTC as-of timestamp, baseline-only label, GST note, derivation, and exclusion reasons."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a = _insert_supplier(db, name="Alpha", company="Alpha Steels Pvt Ltd", telegram_chat_id=67001, phone="9000033331")
    sup_b = _insert_supplier(db, name="Beta", company="Beta Alloys Corp", telegram_chat_id=67002, phone="9000033332")
    sup_sample = _insert_supplier(db, name="Sample (Sample)", company="Sample Co (Sample)", telegram_chat_id=67003, phone="9000033333")

    # Baseline purchase 20d ago: rate 88.70/kg
    q1 = _insert_quotation(
        db,
        supplier_id=sup_a,
        supplier_label="Alpha Steels Pvt Ltd",
        price_per_kg="88.70",
        gst="Included",
        gst_rate=None,
        transport=0,
        created=_utc_days_ago(20),
    )
    _insert_purchase_decision(db, quotation_id=q1, decided_at=_utc_days_ago(20))

    # Actual purchase 5d ago: rate 82.16/kg -> (88.70 - 82.16) x 100.00 = Rs 654.00
    q2 = _insert_quotation(
        db,
        supplier_id=sup_b,
        supplier_label="Beta Alloys Corp",
        price_per_kg="82.16",
        gst="Included",
        gst_rate=None,
        transport=0,
        created=_utc_days_ago(5),
    )
    _insert_purchase_decision(db, quotation_id=q2, decided_at=_utc_days_ago(5))

    # Excluded procurement: unapproved decision + incomplete quotation
    _insert_purchase_decision(db, quotation_id=q2, decided_at=_utc_days_ago(4), status="REJECTED")
    q_inc = _insert_quotation(
        db,
        supplier_id=sup_a,
        supplier_label="Alpha Steels Pvt Ltd",
        price_per_kg=70,
        gst="Extra",
        gst_rate=18,
        transport=0,
        transport_status="UNKNOWN",
        status="INCOMPLETE",
        created=_utc_days_ago(3),
    )
    _insert_purchase_decision(db, quotation_id=q_inc, decided_at=_utc_days_ago(3))

    # Excluded spread-only sample supplier quote
    _insert_quotation(
        db,
        supplier_id=sup_sample,
        supplier_label="Sample Co (Sample)",
        price_per_kg=60,
        gst="Included",
        gst_rate=None,
        transport=0,
        created=_utc_days_ago(2),
    )

    async def run():
        upd, msg = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd, _make_context(["90"]))
        reply = msg.replies[-1]

        assert len(reply) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "As of (UTC): " in reply
        assert GST_MATERIAL_ONLY_NOTE in reply
        assert "(88.70 - 82.16) x 100.00 = Rs 654.00 [SAVING]" in reply
        assert "Baseline-only decisions:" in reply
        assert LABEL_FIRST_RECORDED_BASELINE in reply
        assert "Procurement exclusion reasons:" in reply
        assert f"  - {REASON_INCOMPLETE_QUOTATION}: 1" in reply
        assert f"  - {REASON_UNAPPROVED_DECISION}: 1" in reply
        assert "Spread exclusion reasons:" in reply
        assert f"  - {REASON_SAMPLE_SUPPLIER}: 1" in reply
        assert QUOTE_PROTECTION_LIMITATION in reply
        assert QUOTE_SPREAD_LABEL in reply

    asyncio.run(run())


def test_08_large_20_plus_items_report_caps_at_5_preserves_sections_and_stays_under_4096(tmp_path, monkeypatch):
    """With 20+ items across report lists, stay < 4096 chars, cap lists at 5, show '... and 15 more', keep all sections."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a = _insert_supplier(db, name="A", company="Alpha Steels", telegram_chat_id=68001, phone="9000044441")
    sup_b = _insert_supplier(db, name="B", company="Beta Steels", telegram_chat_id=68002, phone="9000044442")

    # 20 distinct materials -> 20 pairs + 20 baseline-only decisions + 20 spread groups + 20 blocked customer quotes
    for idx in range(1, 21):
        mat = f"Alloy {idx:02d} 2mm"
        q1 = _insert_quotation(
            db,
            supplier_id=sup_a,
            supplier_label="Alpha Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=80,
            gst="Included",
            gst_rate=None,
            transport=0,
            created=_utc_days_ago(25, hours=idx),
        )
        _insert_purchase_decision(db, quotation_id=q1, decided_at=_utc_days_ago(25, hours=idx))

        q2 = _insert_quotation(
            db,
            supplier_id=sup_b,
            supplier_label="Beta Steels",
            material=mat,
            original_message=f"{mat} 100 kg",
            price_per_kg=70,
            gst="Included",
            gst_rate=None,
            transport=0,
            created=_utc_days_ago(1, hours=idx),
        )
        _insert_purchase_decision(db, quotation_id=q2, decided_at=_utc_days_ago(1, hours=idx))

        _insert_customer_quote(
            db,
            material=f"Part {idx:02d}",
            shortfall="500.00",
            guardrail_status="BLOCKED_BELOW_MIN_MARGIN",
            status="BLOCKED_BELOW_MIN_MARGIN",
        )

    async def run():
        upd, msg = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd, _make_context([]))
        reply = msg.replies[-1]

        assert len(reply) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "As of (UTC): " in reply
        assert "1. PROCUREMENT SAVINGS (OWNER APPROVAL ONLY)" in reply
        assert GST_MATERIAL_ONLY_NOTE in reply
        assert "2. CUSTOMER QUOTE PROTECTION" in reply
        assert QUOTE_PROTECTION_LIMITATION in reply
        assert REJECTED_QUOTE_LABEL in reply
        assert "3. SUPPLIER QUOTE SPREAD" in reply
        assert QUOTE_SPREAD_LABEL in reply

        assert reply.count("... and 15 more") == 4

        sec1 = reply.split("2. CUSTOMER QUOTE PROTECTION")[0]
        sec2 = reply.split("2. CUSTOMER QUOTE PROTECTION")[1].split("3. SUPPLIER QUOTE SPREAD")[0]
        sec3 = reply.split("3. SUPPLIER QUOTE SPREAD")[1]

        pairs_block, baseline_block = sec1.split("Baseline-only decisions:")
        assert len([ln for ln in pairs_block.splitlines() if ln.startswith("  - ")]) == 5
        assert len([ln for ln in baseline_block.splitlines() if ln.startswith("  - ")]) == 5
        assert LABEL_FIRST_RECORDED_BASELINE in baseline_block
        assert "Excluded: 0" in sec1
        assert "Procurement exclusion reasons:" not in sec1
        assert len([ln for ln in sec2.splitlines() if ln.startswith("  - ")]) == 5
        assert len([ln for ln in sec3.splitlines() if ln.startswith("  - ")]) == 5

    asyncio.run(run())


def test_09_worst_case_all_sections_overloaded_stays_strictly_under_4096_without_losing_disclaimers():
    """Worst-case report with 25 items in EVERY section and long strings still fits < 4096 chars cleanly."""

    many_pairs = [
        {
            "actual": {
                "material": f"Heavy Structural Steel Grade S355 Beam {idx:02d} 12mm",
                "supplier_label": f"Mega Industrial Metals Supplier Pvt Ltd {idx:02d}",
            },
            "derivation": {
                "baseline_landed_rate_per_kg_display": Decimal("88.70"),
                "actual_landed_rate_per_kg_display": Decimal("82.16"),
                "actual_quantity_kg_display": Decimal("100.00"),
                "saving_at_approval_display": Decimal("654.00"),
                "direction": "SAVING",
            },
        }
        for idx in range(1, 26)
    ]
    many_baselines = [
        {
            "decision_id": idx,
            "material": f"Heavy Structural Steel Grade S355 Beam {idx:02d} 12mm",
            "classification_label": LABEL_FIRST_RECORDED_BASELINE,
            "landed_rate_per_kg_display": Decimal("88.70"),
        }
        for idx in range(1, 26)
    ]
    many_info = [
        {
            "decision_id": 100 + idx,
            "material": f"Special Stainless Seamless Pipe 316L {idx:02d} 8mm",
            "classification_label": LABEL_FIRST_RECORDED_UNPAIRED,
        }
        for idx in range(1, 26)
    ]
    many_excl = {f"exclusion_reason_code_{idx:02d}": idx for idx in range(1, 9)}
    many_min_margin = [
        {"quote_id": idx, "material": f"Customer Fabrication Assembly Item {idx:02d}", "flagged_shortfall_display": Decimal("764.71")}
        for idx in range(1, 26)
    ]
    many_below_cost = [
        {
            "quote_id": 100 + idx,
            "material": f"Customer Loss Quotation Assembly Item {idx:02d}",
            "flagged_loss_display": Decimal("1000.00"),
            "flagged_shortfall_display": Decimal("1666.67"),
        }
        for idx in range(1, 26)
    ]
    many_overrides = [
        {
            "quote_id": 200 + idx,
            "material": f"Overridden Custom Part Assembly Item {idx:02d}",
            "shortfall_display": Decimal("1414.71"),
            "loss_amount_display": Decimal("0.00"),
        }
        for idx in range(1, 26)
    ]
    many_clean = [
        {"quote_id": 300 + idx, "material": f"Clean Approved Fabrication Assembly {idx:02d}", "proposed_price_display": Decimal("12500.00")}
        for idx in range(1, 26)
    ]
    many_rejected = [
        {"quote_id": 400 + idx, "material": f"Rejected Fabrication Order Assembly {idx:02d}"}
        for idx in range(1, 26)
    ]
    many_groups = [
        {
            "normalized_material": f"heavy structural steel grade s355 beam {idx:02d}",
            "spec_tokens": ["s355", "12mm", "is2062"],
            "gst_basis_label": "Extra 18.00%",
            "min_landed_rate_per_kg_display": Decimal("75.16"),
            "max_landed_rate_per_kg_display": Decimal("88.70"),
            "spread_per_kg_display": Decimal("13.54"),
            "distinct_supplier_count": 3,
        }
        for idx in range(1, 26)
    ]

    proc = {
        "status": "OK",
        "as_of_utc": "2026-12-10 06:00:00",
        "net_saving_display": Decimal("16350.00"),
        "gross_savings_display": Decimal("16350.00"),
        "price_increases_display": Decimal("0.00"),
        "eligible_pairs_count": 25,
        "baseline_only_decisions_count": 25,
        "informational_decisions_count": 25,
        "excluded_records_count": 36,
        "pairs": many_pairs,
        "baseline_only_decisions": many_baselines,
        "informational_decisions": many_info,
        "exclusions_by_reason": many_excl,
    }
    prot = {
        "limitation": QUOTE_PROTECTION_LIMITATION,
        "categories": {
            "blocked_below_min_margin_not_overridden": {"count": 25, "flagged_shortfall_display": Decimal("19117.75"), "items": many_min_margin},
            "blocked_below_cost_not_overridden": {"count": 25, "flagged_loss_display": Decimal("25000.00"), "flagged_shortfall_display": Decimal("41666.75"), "items": many_below_cost},
            "overridden_quotes": {"count": 25, "below_min_margin_count": 25, "below_cost_count": 0, "shortfall_total_display": Decimal("35367.75"), "loss_total_display": Decimal("0.00"), "items": many_overrides},
            "clean_approved_quotes": {"count": 25, "items": many_clean},
            "rejected_quotes": {"count": 25, "label": REJECTED_QUOTE_LABEL, "with_blocked_guardrail_count": 20, "without_blocked_guardrail_count": 5, "items": many_rejected},
        },
    }
    spr = {
        "status": "OK",
        "label": QUOTE_SPREAD_LABEL,
        "qualifying_groups_count": 25,
        "excluded_quotations_count": 36,
        "groups": many_groups,
        "exclusions_by_reason": many_excl,
    }

    report = format_savings_telegram_report(proc, prot, spr)
    assert len(report) < TELEGRAM_MAX_MESSAGE_CHARS
    assert "... (truncated)" not in report
    assert "As of (UTC): 2026-12-10 06:00:00" in report
    assert "1. PROCUREMENT SAVINGS (OWNER APPROVAL ONLY)" in report
    assert GST_MATERIAL_ONLY_NOTE in report
    assert "2. CUSTOMER QUOTE PROTECTION" in report
    assert REJECTED_QUOTE_LABEL in report
    assert QUOTE_PROTECTION_LIMITATION in report
    assert "3. SUPPLIER QUOTE SPREAD" in report
    assert QUOTE_SPREAD_LABEL in report
    assert "... and " in report
    assert "Decimal(" not in report


def test_10_telegram_report_distinguishes_case_a_case_b_and_case_c_across_materials(tmp_path, monkeypatch):
    """Telegram report renders Case A (baseline), Case B (informational), and Case C (empty spec excluded)."""

    db = _init_temp_db(tmp_path, monkeypatch)
    sup_a = _insert_supplier(db, name="Alpha", company="Alpha Steels", telegram_chat_id=69001, phone="9000055551")
    sup_b = _insert_supplier(db, name="Beta", company="Beta Alloys", telegram_chat_id=69002, phone="9000055552")

    # Material 1 (Mild Steel 2mm): Case A baseline + paired actual
    q1a = _insert_quotation(db, supplier_id=sup_a, supplier_label="Alpha Steels", material="Mild Steel 2mm", original_message="Mild Steel 2mm 100 kg", price_per_kg=80, gst="Included", gst_rate=None, transport=0, created=_utc_days_ago(20))
    _insert_purchase_decision(db, quotation_id=q1a, decided_at=_utc_days_ago(20))
    q1b = _insert_quotation(db, supplier_id=sup_b, supplier_label="Beta Alloys", material="Mild Steel 2mm", original_message="Mild Steel 2mm 100 kg", price_per_kg=75, gst="Included", gst_rate=None, transport=0, created=_utc_days_ago(5))
    _insert_purchase_decision(db, quotation_id=q1b, decided_at=_utc_days_ago(5))

    # Material 2 (Copper Bar 4mm): single valid purchase -> Case B informational (NOT excluded!)
    q2 = _insert_quotation(db, supplier_id=sup_a, supplier_label="Alpha Steels", material="Copper Bar 4mm", original_message="Copper Bar 4mm 100 kg", price_per_kg=500, gst="Included", gst_rate=None, transport=0, created=_utc_days_ago(4))
    _insert_purchase_decision(db, quotation_id=q2, decided_at=_utc_days_ago(4))

    # Material 3 (no spec tokens): Case C -> excluded under unmatched_material_or_specs
    q3 = _insert_quotation(db, supplier_id=sup_a, supplier_label="Alpha Steels", material="Brass Bar", original_message="Brass Bar 100 kg", price_per_kg=400, gst="Included", gst_rate=None, transport=0, created=_utc_days_ago(3))
    _insert_purchase_decision(db, quotation_id=q3, decided_at=_utc_days_ago(3))

    async def run():
        upd, msg = _make_update(OWNER_CHAT_ID)
        await bot.savings_command(upd, _make_context(["30"]))
        reply = msg.replies[-1]

        assert len(reply) < TELEGRAM_MAX_MESSAGE_CHARS
        assert "Eligible pairs: 1 | Baseline-only: 1 | Informational: 1 | Excluded: 1" in reply
        assert LABEL_FIRST_RECORDED_BASELINE in reply
        assert LABEL_FIRST_RECORDED_UNPAIRED in reply
        assert f"  - {REASON_UNMATCHED_MATERIAL_OR_SPECS}: 1" in reply or "unmatched_material_or_specs: 1" in reply

    asyncio.run(run())


def test_11_owner_authorization_matrix_for_savings_settings_and_enquiry(tmp_path, monkeypatch, caplog):
    """Strict owner auth matrix across /savings, /settings, and /enquiry plus masked warning logs."""

    _init_temp_db(tmp_path, monkeypatch)

    unauthorized_cases = [
        ("non_owner_private", NON_OWNER_CHAT_ID, "private", NON_OWNER_CHAT_ID, False),
        ("owner_in_group", -100999001, "group", OWNER_CHAT_ID, False),
        ("owner_in_supergroup", -100999002, "supergroup", OWNER_CHAT_ID, False),
        ("non_owner_in_group", -100999001, "group", NON_OWNER_CHAT_ID, False),
        ("non_owner_group_spoofing_owner_chat_id", OWNER_CHAT_ID, "group", NON_OWNER_CHAT_ID, False),
        ("missing_effective_user", OWNER_CHAT_ID, "private", None, False),
        ("bot_account", OWNER_CHAT_ID, "private", OWNER_CHAT_ID, True),
    ]

    async def run():
        # 1. Correct owner in private chat: ALLOWED
        for cmd_name, fn, args in (
            ("savings", bot.savings_command, []),
            ("settings", bot.settings_command, []),
            ("enquiry", bot.enquiry_command, ["Need", "50", "kg", "MS", "sheet"]),
        ):
            spy = SpyBot()
            upd, msg = _make_update(OWNER_CHAT_ID, chat_type="private", user_id=OWNER_CHAT_ID, is_bot=False)
            await fn(upd, _make_context(args, spy_bot=spy))
            reply = msg.replies[-1]
            assert "Unauthorized" not in reply, f"Expected allowed for {cmd_name}"
            assert spy.sent_messages == []

        # 2. All unauthorized matrix scenarios: DENIED across all representative commands
        caplog.clear()
        with caplog.at_level("WARNING"):
            for label, cid, ctype, uid, is_bot in unauthorized_cases:
                for cmd_name, fn, args in (
                    ("savings", bot.savings_command, []),
                    ("settings", bot.settings_command, []),
                    ("enquiry", bot.enquiry_command, ["Need", "50", "kg", "MS"]),
                ):
                    spy = SpyBot()
                    upd, msg = _make_update(
                        cid,
                        chat_type=ctype,
                        user_id=uid,
                        is_bot=is_bot,
                    )
                    await fn(upd, _make_context(args, spy_bot=spy))
                    reply = msg.replies[-1]
                    assert "Unauthorized" in reply, f"{cmd_name} failed to deny {label}"
                    assert "FACTORYMATE SAVINGS" not in reply
                    assert "OWNER QUOTE SETTINGS" not in reply
                    assert "BUYER ENQUIRY" not in reply
                    assert spy.sent_messages == []

        # Warning logs must never expose full Telegram IDs
        log_text = caplog.text
        assert "Rejected unauthorized owner access attempt" in log_text
        assert str(OWNER_CHAT_ID) not in log_text
        assert str(NON_OWNER_CHAT_ID) not in log_text

        # 3. Missing owner config: DENIED
        monkeypatch.delenv("FACTORYMATE_OWNER_TELEGRAM_ID", raising=False)
        for fn, args in (
            (bot.savings_command, []),
            (bot.settings_command, []),
            (bot.enquiry_command, ["Need", "50", "kg"]),
        ):
            upd_m, msg_m = _make_update(OWNER_CHAT_ID)
            await fn(upd_m, _make_context(args))
            assert "not configured" in msg_m.replies[-1]

    asyncio.run(run())


def test_12_fallback_slash_dispatch_enforces_strict_owner_auth(tmp_path, monkeypatch):
    """Fallback /savings via on_text enforces the exact same private-owner checks."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        # Owner in private chat succeeds via fallback
        upd_ok, msg_ok = _make_update(OWNER_CHAT_ID, text=" /savings 7")
        await bot.on_text(upd_ok, _make_context())
        assert "FACTORYMATE SAVINGS & PROTECTION REPORT" in msg_ok.replies[-1]

        # Group, missing user, bot account, and non-owner are denied via fallback
        for cid, ctype, uid, is_bot in (
            (OWNER_CHAT_ID, "group", NON_OWNER_CHAT_ID, False),
            (-100777, "supergroup", OWNER_CHAT_ID, False),
            (OWNER_CHAT_ID, "private", None, False),
            (OWNER_CHAT_ID, "private", OWNER_CHAT_ID, True),
            (NON_OWNER_CHAT_ID, "private", NON_OWNER_CHAT_ID, False),
        ):
            upd_bad, msg_bad = _make_update(
                cid, text="/savings", chat_type=ctype, user_id=uid, is_bot=is_bot
            )
            await bot.on_text(upd_bad, _make_context())
            assert "Unauthorized" in msg_bad.replies[-1]
            assert "FACTORYMATE SAVINGS" not in msg_bad.replies[-1]

    asyncio.run(run())


def test_13_interactive_owner_continuations_reject_non_private_or_non_owner(tmp_path, monkeypatch):
    """Interactive owner continuations in on_text must fail closed outside private owner chat."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        for cid, ctype, uid, is_bot in (
            (OWNER_CHAT_ID, "group", NON_OWNER_CHAT_ID, False),
            (-100555, "group", OWNER_CHAT_ID, False),
            (OWNER_CHAT_ID, "private", None, False),
            (OWNER_CHAT_ID, "private", OWNER_CHAT_ID, True),
        ):
            ctx = _make_context()
            ctx.user_data = {
                "newquote_state": {"step": "awaiting_description"},
                "enquiry_state": {"awaiting_text": True},
                "pending_rfq_id": 99,
                "pending_supplier_registration": {"supplier_name": "Test"},
            }
            upd, msg = _make_update(
                cid, text="CONFIRM", chat_type=ctype, user_id=uid, is_bot=is_bot
            )
            await bot.on_text(upd, ctx)
            # Must NOT trigger newquote, enquiry, RFQ send, or supplier registration
            reply = msg.replies[-1]
            assert "Message received and saved" in reply
            assert "RFQ #" not in reply
            assert "SUPPLIER REGISTERED" not in reply
            assert "BUYER ENQUIRY" not in reply

    asyncio.run(run())


def test_14_on_voice_newquote_continuation_requires_private_owner(tmp_path, monkeypatch):
    """Voice /newquote awaiting_description must not run when update is non-private or missing user."""

    _init_temp_db(tmp_path, monkeypatch)
    monkeypatch.setattr(bot, "transcribe_voice_gemini", lambda path: "Mild steel 50 kg 4 hours")
    monkeypatch.setattr(
        bot,
        "_begin_newquote_extraction",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must not enter owner newquote flow")),
    )

    class _VoiceObj:
        async def get_file(self):
            class _F:
                async def download_to_drive(self, path):
                    with open(path, "wb") as f:
                        f.write(b"fake-ogg")

            return _F()

    async def run():
        for cid, ctype, uid in (
            (OWNER_CHAT_ID, "group", NON_OWNER_CHAT_ID),
            (-100321, "supergroup", OWNER_CHAT_ID),
            (OWNER_CHAT_ID, "private", None),
        ):
            msg = SimpleNamespace(
                chat_id=cid,
                message_id=202,
                voice=_VoiceObj(),
                replies=[],
            )

            async def _reply(text, target=msg):
                target.replies.append(text)

            msg.reply_text = _reply
            upd = SimpleNamespace(
                effective_chat=SimpleNamespace(id=cid, type=ctype),
                effective_user=None if uid is None else SimpleNamespace(id=uid, is_bot=False),
                message=msg,
            )
            ctx = _make_context()
            ctx.user_data["newquote_state"] = {"step": "awaiting_description"}
            await bot.on_voice(upd, ctx)
            assert "VOICE TRANSCRIPTION COMPLETED" in msg.replies[-1]

    asyncio.run(run())


def test_15_public_commands_and_supplier_intake_remain_accessible(tmp_path, monkeypatch):
    """Public/supplier commands (/start, /myid, /cancelquote, quotation intake) remain available to non-owners."""

    _init_temp_db(tmp_path, monkeypatch)

    async def run():
        upd_start, msg_start = _make_update(NON_OWNER_CHAT_ID)
        await bot.start(upd_start, _make_context())
        assert "Welcome to FactoryMate" in msg_start.replies[-1]

        upd_id, msg_id = _make_update(NON_OWNER_CHAT_ID)
        await bot.my_id(upd_id, _make_context())
        assert str(NON_OWNER_CHAT_ID) in msg_id.replies[-1]

        upd_cancel, msg_cancel = _make_update(NON_OWNER_CHAT_ID)
        await bot.cancel_quote(upd_cancel, _make_context())
        assert "pending quotation has been cancelled" in msg_cancel.replies[-1]

        upd_quote, msg_quote = _make_update(
            NON_OWNER_CHAT_ID,
            text="Mild Steel Sheet 100 kg Rs 65/kg GST extra 18% Transport 1200",
        )
        await bot.on_text(upd_quote, _make_context())
        assert "QUOTATION COMPLETED AND SAVED" in msg_quote.replies[-1]

    asyncio.run(run())
