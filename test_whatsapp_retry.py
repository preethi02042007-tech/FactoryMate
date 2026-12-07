from contextlib import closing

import asyncio
import tempfile
from pathlib import Path

import database
import whatsapp_app


async def run_test():

    print("=" * 60)
    print("FACTORYMATE WHATSAPP RETRY TEST")
    print("=" * 60)

    # --------------------------------------------------
    # 1. CREATE AN ISOLATED TEMPORARY DATABASE
    # --------------------------------------------------

    with tempfile.TemporaryDirectory(
        prefix="factorymate_webhook_retry_", ignore_cleanup_errors=True
    ) as temp_dir:

        test_db = Path(temp_dir) / "retry_test.db"

        original_db_path = database.DB_PATH
        original_reply = whatsapp_app.reply_to_sender
        original_send_mode = whatsapp_app.WA_SEND_MODE

        try:

            database.DB_PATH = test_db
            whatsapp_app.WA_SEND_MODE = "mock"

            database.initialize_database()

            print("\nPASS: Temporary database initialized.")

            # --------------------------------------------------
            # 2. PREPARE A REALISTIC WHATSAPP WEBHOOK
            # --------------------------------------------------

            sender_id = "test_sender_retry_001"
            message_id = "wamid.FACTORYMATE_RETRY_TEST_001"

            message_text = (
                "Mild Steel Sheet, 100 kg, Rs 65/kg, "
                "GST included, transport free"
            )

            payload = {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "field": "messages",
                                "value": {
                                    "messages": [
                                        {
                                            "from": sender_id,
                                            "id": message_id,
                                            "type": "text",
                                            "text": {
                                                "body": message_text
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ]
            }

            # --------------------------------------------------
            # 3. SIMULATE FIRST REPLY FAILURE
            # --------------------------------------------------

            attempts = {"count": 0}

            async def simulated_reply(sender, message):

                attempts["count"] += 1

                if attempts["count"] == 1:

                    raise RuntimeError(
                        "SIMULATED WHATSAPP DELIVERY FAILURE"
                    )

                return await original_reply(sender, message)

            whatsapp_app.reply_to_sender = simulated_reply

            try:

                await whatsapp_app.process_webhook_payload(payload)

                raise AssertionError(
                    "Expected the first reply attempt to fail."
                )

            except RuntimeError as error:

                if "reply delivery failed" not in str(error).lower():
                    raise

                print(
                    "PASS: First reply failed as expected."
                )

            # --------------------------------------------------
            # 4. VERIFY BUSINESS OPERATION WAS SAVED ONCE
            # --------------------------------------------------

            with closing(database.get_connection()) as connection:

                quotation_count = connection.execute(
                    "SELECT COUNT(*) FROM quotations"
                ).fetchone()[0]

                event_count = connection.execute(
                    "SELECT COUNT(*) FROM whatsapp_processed_events"
                ).fetchone()[0]

                message = connection.execute(
                    """
                    SELECT processing_status, processing_attempts
                    FROM messages
                    WHERE provider_message_id = ?
                    """,
                    (message_id,)
                ).fetchone()

            assert quotation_count == 1, (
                f"Expected 1 quotation, got {quotation_count}"
            )

            assert event_count == 1, (
                f"Expected 1 event, got {event_count}"
            )

            assert message is not None
            assert message["processing_status"] == "FAILED"
            assert message["processing_attempts"] == 1

            print(
                "PASS: Quotation saved exactly once before retry."
            )

            print(
                "PASS: Event ledger saved before reply delivery."
            )

            print(
                "PASS: Failed message is marked FAILED."
            )

            # --------------------------------------------------
            # 5. RETRY THE SAME WEBHOOK
            # --------------------------------------------------

            await whatsapp_app.process_webhook_payload(payload)

            print(
                "PASS: Duplicate webhook retry completed."
            )

            # --------------------------------------------------
            # 6. VERIFY FINAL DATABASE STATE
            # --------------------------------------------------

            with closing(database.get_connection()) as connection:

                quotation_count = connection.execute(
                    "SELECT COUNT(*) FROM quotations"
                ).fetchone()[0]

                event_count = connection.execute(
                    "SELECT COUNT(*) FROM whatsapp_processed_events"
                ).fetchone()[0]

                outgoing_count = connection.execute(
                    """
                    SELECT COUNT(*)
                    FROM messages
                    WHERE channel = 'whatsapp'
                    AND direction = 'out'
                    """
                ).fetchone()[0]

                quotation = connection.execute(
                    "SELECT * FROM quotations"
                ).fetchone()

                message = connection.execute(
                    """
                    SELECT processing_status, processing_attempts
                    FROM messages
                    WHERE provider_message_id = ?
                    """,
                    (message_id,)
                ).fetchone()

            assert quotation_count == 1
            assert event_count == 1
            assert outgoing_count == 1

            assert quotation["status"] == "COMPLETE"

            assert message["processing_status"] == "PROCESSED"
            assert message["processing_attempts"] == 2

            assert attempts["count"] == 2

            print(
                "PASS: Only one quotation exists."
            )

            print(
                "PASS: Only one processed event exists."
            )

            print(
                "PASS: One successful outgoing reply was recorded."
            )

            print(
                "PASS: Message is PROCESSED after retry."
            )

            print(
                "PASS: Processing attempts = 2."
            )

            print(
                "PASS: Quotation status = COMPLETE."
            )

            print("\n" + "=" * 60)
            print("ALL WHATSAPP RETRY TESTS PASSED")
            print("=" * 60)

            print(
                "\nReal assistant.db was not changed."
            )

        finally:

            whatsapp_app.reply_to_sender = original_reply
            whatsapp_app.WA_SEND_MODE = original_send_mode
            database.DB_PATH = original_db_path


if __name__ == "__main__":
    asyncio.run(run_test())
