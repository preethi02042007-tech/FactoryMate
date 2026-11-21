
from database import get_connection


# FACTORYMATE MESSAGE SERVICE


def save_message(
    chat_id,
    direction,
    kind,
    text=None,
    file_path=None
):
    """Save an incoming or outgoing message."""

    allowed_directions = (
        "in",
        "out",
        "incoming",
        "outgoing"
    )

    if direction not in allowed_directions:
        raise ValueError("Invalid message direction.")

    connection = get_connection()

    try:
        cursor = connection.execute(
            """
            INSERT INTO messages (
                chat_id,
                direction,
                kind,
                text,
                file_path
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                direction,
                kind,
                text,
                file_path
            )
        )

        connection.commit()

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
            "| Direction:", message["direction"],
            "| Type:", message["kind"],
            "| Text:", message["text"]
        )
