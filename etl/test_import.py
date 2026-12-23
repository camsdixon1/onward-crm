"""Run via test_import.sh. Test both an initial load and a refresh."""

import os
import sys
from pathlib import Path

import psycopg
from import_relay import extract, load, transform


def main():
    root = (
        Path(sys.argv[1]).resolve()
        if len(sys.argv) > 1
        else Path.home() / "customer-crm"
    )
    tables, counts = transform(extract(root), "test")
    print(counts)
    with psycopg.connect(
        host=os.environ["ONWARD_SOCKET"], dbname="onward", autocommit=True
    ) as db:

        def check():
            for table, rows in tables.items():
                total = db.execute(
                    psycopg.sql.SQL("SELECT count(*) FROM {}").format(
                        psycopg.sql.Identifier(table)
                    )
                ).fetchone()[0]
                assert total == len(rows), (table, total, len(rows))
                print(table, total)
            assert not db.execute("""SELECT 1 FROM "SourceRecord" WHERE kind='report'
                AND ("companyId" IS NOT NULL OR "targetId" IS NOT NULL)""").fetchone()
            assert not db.execute('''SELECT 1 FROM "_ActivityContacts" l JOIN "Contact" c ON c.id=l."B"
                JOIN "SourceRecord" r ON r."targetId"=l."A" WHERE c."companyId"<>r."companyId"''').fetchone()

        load(db, "test", "owner", tables)
        check()
        last = db.execute('SELECT max("updatedAt") FROM "Activity"').fetchone()
        load(db, "test", "owner", tables)
        check()
        assert last == db.execute('SELECT max("updatedAt") FROM "Activity"').fetchone()
        tables["Contact"][0]["title"] = "Updated title"
        load(db, "test", "owner", tables)
        assert db.execute(
            'SELECT title FROM "Contact" WHERE id=%s', (tables["Contact"][0]["id"],)
        ).fetchone() == ("Updated title",)
        try:
            load(db, "test", "other", tables)
        except ValueError:
            pass
        else:
            raise AssertionError("Non-owner accepted")
        tables["Company"].append(tables["Company"][0] | {"id": None})
        try:
            load(db, "test", "owner", tables)
        except psycopg.errors.NotNullViolation:
            pass
        else:
            raise AssertionError("Invalid import accepted")
        tables["Company"].pop()
        check()


if __name__ == "__main__":
    main()
