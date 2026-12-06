
from database import get_connection


# FACTORYMATE SHARED MESSAGE SERVICE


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
    """Save a Telegram or WhatsApp message."""

    allowed_directions = (
        "in",
        "out",
        "incoming",
        "outgoing"
    )

    allowed_channels = (
        "telegram",
        "whatsapp"
    )

    if direction not in allowed_directions:
        raise ValueError("Invalid message direction.")

    if channel not in allowed_channels:
        raise ValueError("Invalid message channel.")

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
                provider_message_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                direction,
                kind,
                text,
                file_path,
                channel,
                str(sender_id) if sender_id is not None else None,
                provider_message_id
            )
        )

        connection.commit()

        # Duplicate provider message:
        # Do not process or save it again.
        if cursor.rowcount == 0:
            return None

        return cursor.lastrowid

    finally:
        connection.close()


def get_messages_by_chat(chat_id):
    """Retrieve messages for a particular chat."""

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT * FROM messages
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

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT * FROM messages
            WHERE sender_id = ? AND channel = ?
            ORDER BY id
            """,
            (str(sender_id), channel)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_recent_messages(limit=20):
    """Retrieve the most recent messages."""

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT * FROM messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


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
            "| Text:", message["text"]
        )
