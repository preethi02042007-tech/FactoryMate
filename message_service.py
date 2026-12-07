
from database import get_connection


# ============================================================
# FACTORYMATE SHARED MESSAGE SERVICE
# ============================================================

ALLOWED_DIRECTIONS = (
    "in",
    "out",
    "incoming",
    "outgoing"
)

ALLOWED_CHANNELS = (
    "telegram",
    "whatsapp"
)


# ============================================================
# SAVE MESSAGE
# ============================================================

def save_message(
    chat_id,
    direction,
    kind,
    text=None,
    file_path=None,
    channel="telegram",
    sender_id=None,
    provider_message_id=None
):
    """Save a Telegram or WhatsApp message.

    New incoming WhatsApp messages start as PENDING.
    Other messages start as PROCESSED.
    Duplicate provider IDs are ignored.
    """

    if direction not in ALLOWED_DIRECTIONS:
        raise ValueError("Invalid message direction.")

    if channel not in ALLOWED_CHANNELS:
        raise ValueError("Invalid message channel.")

    is_incoming = direction in ("in", "incoming")

    processing_status = (
        "PENDING"
        if channel == "whatsapp" and is_incoming
        else "PROCESSED"
    )

    connection = get_connection()

    try:

        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO messages (
                chat_id,
                direction,
                kind,
                text,
                file_path,
                channel,
                sender_id,
                provider_message_id,
                processing_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                direction,
                kind,
                text,
                file_path,
                channel,
                str(sender_id) if sender_id is not None else None,
                provider_message_id,
                processing_status
            )
        )

        connection.commit()

        if cursor.rowcount == 0:
            return None

        return cursor.lastrowid

    finally:
        connection.close()


# ============================================================
# FIND MESSAGE BY PROVIDER ID
# ============================================================

def get_message_by_provider_id(
    provider_message_id,
    channel="whatsapp"
):
    """Find a message using its provider-assigned ID."""

    if not provider_message_id:
        return None

    if channel not in ALLOWED_CHANNELS:
        raise ValueError("Invalid message channel.")

    connection = get_connection()

    try:

        row = connection.execute(
            """
            SELECT *
            FROM messages
            WHERE channel = ?
              AND provider_message_id = ?
            LIMIT 1
            """,
            (channel, provider_message_id)
        ).fetchone()

        return dict(row) if row else None

    finally:
        connection.close()


# ============================================================
# CLAIM MESSAGE FOR PROCESSING
# ============================================================

def claim_message_for_processing(
    message_id,
    stale_after_seconds=300
):
    """Atomically claim a pending or failed message.

    A PROCESSING message can be reclaimed if its processing
    lease has expired.

    Returns True only when this caller successfully claims it.
    """

    if not isinstance(message_id, int) or message_id <= 0:
        raise ValueError("A valid message ID is required.")

    if (
        not isinstance(stale_after_seconds, int)
        or stale_after_seconds <= 0
    ):
        raise ValueError("Stale timeout must be positive.")

    connection = get_connection()

    try:

        connection.execute("BEGIN IMMEDIATE")

        cursor = connection.execute(
            """
            UPDATE messages
            SET
                processing_status = 'PROCESSING',
                processing_attempts = processing_attempts + 1,
                processing_started_at = CURRENT_TIMESTAMP,
                processed_at = NULL,
                last_error = NULL

            WHERE id = ?
              AND channel = 'whatsapp'
              AND direction IN ('in', 'incoming')
              AND (
                    processing_status IN ('PENDING', 'FAILED')

                    OR (
                        processing_status = 'PROCESSING'
                        AND processing_started_at IS NOT NULL
                        AND processing_started_at <=
                            datetime('now', ?)
                    )
              )
            """,
            (
                message_id,
                f"-{stale_after_seconds} seconds"
            )
        )

        claimed = cursor.rowcount == 1

        connection.commit()

        return claimed

    except Exception:

        connection.rollback()
        raise

    finally:
        connection.close()


# ============================================================
# MARK MESSAGE AS PROCESSED
# ============================================================

def mark_message_processed(message_id):
    """Mark a successfully processed incoming WhatsApp message."""

    connection = get_connection()

    try:

        cursor = connection.execute(
            """
            UPDATE messages
            SET
                processing_status = 'PROCESSED',
                processed_at = CURRENT_TIMESTAMP,
                processing_started_at = NULL,
                last_error = NULL

            WHERE id = ?
              AND channel = 'whatsapp'
              AND processing_status = 'PROCESSING'
            """,
            (message_id,)
        )

        connection.commit()

        return cursor.rowcount == 1

    finally:
        connection.close()


# ============================================================
# MARK MESSAGE AS FAILED
# ============================================================

def mark_message_failed(message_id, error):
    """Mark an unsuccessful processing or reply attempt as FAILED.

    Accepts PROCESSING messages when business processing fails.

    Also accepts PROCESSED messages when the business operation
    succeeded but outgoing WhatsApp reply delivery failed.
    """

    error_text = str(error)[:2000]

    connection = get_connection()

    try:

        cursor = connection.execute(
            """
            UPDATE messages
            SET
                processing_status = 'FAILED',
                processing_started_at = NULL,
                processed_at = NULL,
                last_error = ?

            WHERE id = ?
              AND channel = 'whatsapp'
              AND processing_status IN ('PROCESSING', 'PROCESSED')
            """,
            (
                error_text,
                message_id
            )
        )

        connection.commit()

        return cursor.rowcount == 1

    finally:
        connection.close()


# ============================================================
# MESSAGE RETRIEVAL
# ============================================================

def get_messages_by_chat(chat_id):
    """Retrieve messages for a particular chat."""

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM messages
            WHERE chat_id = ?
            ORDER BY id
            """,
            (chat_id,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_messages_by_sender(sender_id, channel="whatsapp"):
    """Retrieve messages for a platform sender."""

    if channel not in ALLOWED_CHANNELS:
        raise ValueError("Invalid message channel.")

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM messages
            WHERE sender_id = ?
              AND channel = ?
            ORDER BY id
            """,
            (str(sender_id), channel)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_recent_messages(limit=20):
    """Retrieve the most recent messages."""

    if not isinstance(limit, int) or limit <= 0:
        raise ValueError("Limit must be a positive integer.")

    connection = get_connection()

    try:

        rows = connection.execute(
            """
            SELECT *
            FROM messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


# ============================================================
# BASIC TEST
# ============================================================

if __name__ == "__main__":

    messages = get_recent_messages()

    print("FACTORYMATE MESSAGE SERVICE")
    print("Saved messages:", len(messages))

    for message in messages:

        print(
            "ID:", message["id"],
            "| Channel:", message["channel"],
            "| Direction:", message["direction"],
            "| Type:", message["kind"],
            "| Status:", message.get("processing_status"),
            "| Attempts:", message.get("processing_attempts"),
            "| Text:", message["text"]
        )
