
from database import get_connection


# FACTORYMATE SUPPLIER PERFORMANCE SERVICE


def record_performance(
    supplier_id,
    delivery_status,
    quality_issue=False,
    notes=None
):
    """Record supplier delivery and quality performance."""

    delivery_status = delivery_status.strip().title()

    if delivery_status not in ("On Time", "Delayed"):
        raise ValueError(
            "Delivery status must be On Time or Delayed."
        )

    connection = get_connection()

    try:
        supplier = connection.execute(
            "SELECT id FROM suppliers WHERE id = ?",
            (supplier_id,)
        ).fetchone()

        if not supplier:
            raise ValueError("Supplier not found.")

        cursor = connection.execute(
            """
            INSERT INTO supplier_performance (
                supplier_id,
                delivery_status,
                quality_issue,
                notes
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                supplier_id,
                delivery_status,
                int(bool(quality_issue)),
                notes
            )
        )

        connection.commit()

        return cursor.lastrowid

    finally:
        connection.close()


def get_supplier_performance(supplier_id):
    """Retrieve performance records for one supplier."""

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT * FROM supplier_performance
            WHERE supplier_id = ?
            ORDER BY id DESC
            """,
            (supplier_id,)
        ).fetchall()

        return [dict(row) for row in rows]

    finally:
        connection.close()


def get_reliability_report():
    """Generate a reliability report for all suppliers."""

    connection = get_connection()

    try:
        rows = connection.execute(
            """
            SELECT
                s.id AS supplier_id,
                s.supplier_name,
                s.company_name,
                COUNT(p.id) AS total_deliveries,
                SUM(
                    CASE WHEN p.delivery_status = 'On Time'
                    THEN 1 ELSE 0 END
                ) AS on_time,
                SUM(
                    CASE WHEN p.delivery_status = 'Delayed'
                    THEN 1 ELSE 0 END
                ) AS delayed,
                SUM(
                    CASE WHEN p.quality_issue = 1
                    THEN 1 ELSE 0 END
                ) AS quality_issues
            FROM suppliers s
            LEFT JOIN supplier_performance p
                ON s.id = p.supplier_id
            GROUP BY s.id
            ORDER BY s.id
            """
        ).fetchall()

        report = []

        for row in rows:

            item = dict(row)

            total = item["total_deliveries"]

            item["on_time_percentage"] = (
                round(item["on_time"] * 100 / total, 2)
                if total else None
            )

            report.append(item)

        return report

    finally:
        connection.close()


if __name__ == "__main__":

    print("FACTORYMATE PERFORMANCE SERVICE")

    reports = get_reliability_report()

    for item in reports:

        print("\nSupplier:", item["supplier_name"])
        print("Company:", item["company_name"])
        print("Total deliveries:", item["total_deliveries"])

        if item["on_time_percentage"] is None:
            print("Reliability: No performance data available.")
        else:
            print(
                "On-time delivery:",
                str(item["on_time_percentage"]) + "%"
            )

        print("Delayed deliveries:", item["delayed"])
        print("Quality issues:", item["quality_issues"])
