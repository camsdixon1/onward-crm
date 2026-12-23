# /// script
# requires-python = ">=3.10"
# dependencies = ["psycopg[binary]==3.3.11"]
# ///
"""Read a trusted local Relay installation. Preview unless --apply is supplied."""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb


def extract(root):
    # Relay initializes tables on import. Run that code only against memory.
    source = (root / "private.db").as_uri() + "?mode=ro"
    os.environ["CRM_DB"] = ":memory:"
    sys.path.insert(0, str(root))
    import attribution
    import crm
    import relationship_index

    db = sqlite3.connect(source, uri=True)
    try:
        db.backup(crm.db)
    finally:
        db.close()
    if not crm.rows("mapping"):
        raise ValueError("Missing cached company mapping")
    data = crm.build()
    data["reports"] = attribution.reports(data["metrics"])
    data["edges"] = relationship_index.project(dict(data, cases=[]))["rel_edge"]
    return data


def transform(data, workspace):
    tables = defaultdict(list)
    links = defaultdict(list)
    counts = Counter()

    def uid(kind, key):
        if not key:
            return None
        seed = json.dumps([workspace, kind, key]).encode()
        return "relay_" + hashlib.sha256(seed).hexdigest()

    def record(kind, key, provider, domain, target, payload):
        counts[provider + "/" + kind] += 1
        tables["SourceRecord"].append(
            {
                "kind": kind,
                "sourceKey": key,
                "provider": provider,
                "companyId": uid("Company", domain),
                "targetId": target,
                "payload": Jsonb(payload),
            }
        )

    for kind, key, relation, target, ref, _ in data["edges"]:
        if relation in ("participant", "opportunity"):
            links[kind, key, target].append(
                uid("Contact" if target == "person" else "Deal", ref)
            )

    def related(kind, key, target):
        return sorted(set(links[kind, key, target]))

    def only(items):
        return items[0] if len(items) == 1 else None

    for c in data["customers"]:
        domain = c["domain"]
        cid = uid("Company", domain)
        tables["Company"].append(
            {"id": cid, "name": c["name"] or domain, "website": "https://" + domain}
        )
        record(
            "company",
            domain,
            "Apollo" if c["apollo"] else "Relay",
            domain,
            cid,
            {"accounts": c["apollo"], "aliases": c.get("aliases", [])},
        )
        for key, (name, email, title) in c["contacts"].items():
            source = domain + "#" + key
            pid = uid("Contact", source)
            apollo = c.get("contactIds", {}).get(key)
            first, _, last = ((name or "").strip() or email or "Unknown").partition(" ")
            tables["Contact"].append(
                {
                    "id": pid,
                    "companyId": cid,
                    "firstName": first,
                    "lastName": last,
                    "title": title,
                    "email": email or None,
                }
            )
            record(
                "person",
                source,
                "Apollo" if apollo else "Relay",
                domain,
                pid,
                {"contactId": apollo},
            )

    for deal in data["deals"]:
        key, domain = deal["id"], deal.get("domain")
        did = uid("Deal", key) if domain else None
        contacts = related("deal", key, "person")
        record(
            "deal",
            key,
            deal.get("source") or "Relay",
            domain,
            did,
            {
                "name": deal["name"],
                "stage": deal.get("sourceStage") or deal["stage"],
                "contacts": contacts,
            },
        )
        if did:
            amount = deal.get("amount")
            stage = {"Won": "closed-won", "Lost": "closed-lost"}.get(
                deal["stage"], "prospect"
            )
            tables["Deal"].append(
                {
                    "id": did,
                    "companyId": uid("Company", domain),
                    "name": deal["name"],
                    "stage": stage,
                    "value": None if amount is None else amount / 100,
                    "closeDate": deal.get("close") or None,
                    "contactId": only(contacts),
                }
            )

    for group in [*data["customers"], {"events": data["review"]}]:
        for event in group["events"]:
            if event.get("formInternal"):
                continue
            key, domain = event["id"], event.get("matched")
            provider = "Framer" if event.get("formEmail") else event["kind"]
            aid = uid("Activity", key) if domain else None
            people = related("activity", key, "person")
            deals = related("activity", key, "deal")
            metadata = {
                k: event[k]
                for k in (
                    "date",
                    "title",
                    "formEmail",
                    "formCompany",
                    "formReferral",
                    "campaignId",
                    "campaignName",
                    "url",
                )
                if event.get(k)
            }
            metadata.update(contacts=people, deals=deals)
            record("activity", key, provider, domain, aid, metadata)
            if not aid:
                continue
            activity_type = {"Email": "email", "Gemini": "meeting"}.get(
                event["kind"], "note"
            )
            if key.startswith("apollo:phone:"):
                activity_type = "call"
            elif key.startswith("apollo:conversation:"):
                activity_type = "meeting"
            tables["Activity"].append(
                {
                    "id": aid,
                    "type": activity_type,
                    "subject": event.get("title") or provider,
                    "date": event["date"],
                    "description": (event.get("body") or "")[:2000],
                    "dealId": only(deals),
                }
            )
            tables["_ActivityContacts"].extend({"A": aid, "B": p} for p in people)

    for report in data["reports"]:
        key = json.dumps(
            [
                report.get(k)
                for k in (
                    "provider",
                    "start",
                    "end",
                    "timezone",
                    "hostname",
                    "currency",
                )
            ]
            + [report["period"] if not report["start"] else None]
        )
        record(
            "report",
            key,
            "Framer" if report["provider"] == "framer" else "ChatGPT Ads",
            None,
            None,
            report,
        )
    counts["unresolved"] = sum(
        r["targetId"] is None and r["kind"] != "report" for r in tables["SourceRecord"]
    )
    return tables, counts


def load(conn, workspace, owner, tables):
    # Only a dedicated private workspace can receive mailbox excerpts.
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL TIME ZONE 'UTC'")
        cur.execute('SELECT id FROM "Workspace" WHERE id=%s FOR UPDATE', (workspace,))
        members = cur.execute(
            """SELECT m."userId", m.role, u."isActive" FROM "UserWorkspace" m
            JOIN "User" u ON u.id=m."userId" WHERE m."workspaceId"=%s AND m."removedAt" IS NULL
            FOR UPDATE""",
            (workspace,),
        ).fetchall()
        if members != [(owner, "owner", True)] or not tables["Company"]:
            raise ValueError(
                "Expected a sole active workspace owner and nonempty snapshot"
            )
        if not cur.execute(
            'SELECT 1 FROM "SourceRecord" WHERE "workspaceId"=%s LIMIT 1', (workspace,)
        ).fetchone():
            for table in ("Company", "Contact", "Deal", "Activity"):
                if cur.execute(
                    sql.SQL('SELECT 1 FROM {} WHERE "workspaceId"=%s LIMIT 1').format(
                        sql.Identifier(table)
                    ),
                    (workspace,),
                ).fetchone():
                    raise ValueError("First load requires an empty workspace")

        # Remove only previously imported participant links. Keep manual additions.
        cur.execute(
            '''DELETE FROM "_ActivityContacts" link USING "SourceRecord" r
            WHERE r."workspaceId"=%s AND r.kind='activity' AND link."A"=r."targetId"
            AND (r.payload->'contacts') ? link."B"''',
            (workspace,),
        )
        cur.execute('DELETE FROM "SourceRecord" WHERE "workspaceId"=%s', (workspace,))
        for table in (
            "Company",
            "Contact",
            "Deal",
            "Activity",
            "_ActivityContacts",
            "SourceRecord",
        ):
            rows = tables[table]
            if not rows:
                continue
            extra = {} if table == "_ActivityContacts" else {"workspaceId": workspace}
            native = table not in ("_ActivityContacts", "SourceRecord")
            if native:
                extra["userId"] = owner
            fields = list(rows[0]) + list(extra)
            cols = sql.SQL(", ").join(map(sql.Identifier, fields))
            values = sql.SQL(", ").join(sql.Placeholder() for _ in fields)
            suffix = sql.SQL("")
            if native:
                cols += sql.SQL(', "updatedAt"')
                values += sql.SQL(", CURRENT_TIMESTAMP")
                updates = sql.SQL(", ").join(
                    sql.SQL("{0}=EXCLUDED.{0}").format(sql.Identifier(k))
                    for k in rows[0]
                    if k != "id"
                )
                changed = sql.SQL(" OR ").join(
                    sql.SQL("{0}.{1} IS DISTINCT FROM EXCLUDED.{1}").format(
                        sql.Identifier(table), sql.Identifier(k)
                    )
                    for k in rows[0]
                    if k != "id"
                )
                suffix = sql.SQL(
                    ' ON CONFLICT (id) DO UPDATE SET {0}, "updatedAt"=CASE WHEN {1}'
                    ' THEN CURRENT_TIMESTAMP ELSE {2}."updatedAt" END'
                    ' WHERE {2}."workspaceId"=EXCLUDED."workspaceId"'
                ).format(updates, changed, sql.Identifier(table))
            elif table == "_ActivityContacts":
                suffix = sql.SQL(" ON CONFLICT DO NOTHING")
            query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table), cols, values
            )
            cur.executemany(
                query + suffix, [(*row.values(), *extra.values()) for row in rows]
            )
            if native and cur.rowcount != len(rows):
                raise ValueError("Unexpected workspace collision")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--relay", type=Path, default=Path.home() / "customer-crm")
    parser.add_argument("--workspace")
    parser.add_argument("--owner")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.apply and not (
        args.owner and args.workspace and os.getenv("ONWARD_SOCKET")
    ):
        parser.error("--apply requires --workspace, --owner and ONWARD_SOCKET")
    tables, counts = transform(
        extract(args.relay.resolve()), args.workspace or "preview"
    )
    if args.apply:
        socket = Path(os.environ["ONWARD_SOCKET"]).resolve(strict=True)
        if (
            not socket.is_dir()
            or socket.stat().st_uid != os.getuid()
            or socket.stat().st_mode & 0o077
        ):
            raise ValueError(
                "Expected a private local socket directory owned by this user"
            )
        if any(
            os.getenv(k) for k in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS")
        ) or "," in str(socket):
            raise ValueError("Unexpected PostgreSQL connection override")
        with psycopg.connect(
            host=str(socket),
            dbname="onward",
            port=5432,
            user=os.environ["USER"],
            autocommit=True,
        ) as conn:
            if conn.execute("SELECT inet_server_addr()").fetchone()[0] is not None:
                raise ValueError("Expected a Unix socket connection")
            load(conn, args.workspace, args.owner, tables)
    print(json.dumps({"applied": args.apply, "counts": counts}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error as error:
        # Database errors may contain email excerpts and contact details.
        raise SystemExit(f"Database import failed ({type(error).__name__})") from None
