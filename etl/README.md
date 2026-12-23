# Local CRM import

This adapter depends on an existing **trusted Relay installation** with its own Python modules, cached company mapping and connector database. The public fork does not include those files or provider credentials. Run from the repository root with uv and PostgreSQL installed.

## Preview and verify

    uv run etl/import_relay.py --relay /path/to/relay
    bash etl/test_import.sh /path/to/relay

The default source is ~/customer-crm. The importer opens private.db read-only and copies a consistent SQLite snapshot into memory. It runs Relay's matching and deduplication code there. Preview prints counts without connecting to PostgreSQL. The integration test creates a temporary socket-only database, applies the SQL migrations, verifies repeated loads, updates, access checks and rollback, then removes it. Run tests locally on a trusted computer only.

## Refresh and load

Use Relay's scheduled connector or refresh selected feeds from its directory before importing.

    python3 relay_sync.py forms framer ads board dialer conversations outreach inbox team_mail meetings chatlio

Check the connector status first. An incomplete pull can leave older snapshots in place. This adapter imports the last available data and makes no provider requests. It does not install a scheduler.

Use an empty, dedicated local Onward workspace with a single active owner. Apply Prisma migrations to the local onward database and create the workspace through Onward. Keep the database and application private. The importer connects as the current OS user on port 5432 through a user-owned PostgreSQL socket directory with mode 0700. DATABASE_URL is not used by the loader.

    export ONWARD_SOCKET=/absolute/path/to/private/socket-directory
    uv run etl/import_relay.py --apply --workspace WORKSPACE_ID --owner USER_ID

Use the actual Workspace.id and User.id. Back up the destination before applying. A full refresh replaces SourceRecord rows for that workspace transactionally. Domain, company-scoped person key and original event/deal IDs generate deterministic workspace-specific IDs. Refreshes overwrite imported fields and rebuild imported participant links. Assignment, notes on companies and contacts, and unrelated manual links remain intact. Records absent from a later snapshot remain in native tables for manual review. A changed identity key can create a new native row.

## What gets loaded

- Apollo and resolved company contacts populate Company and Contact. Names without a known surname use a blank last name. Missing names fall back to email. Apollo account and contact IDs remain in SourceRecord.
- Active pipeline opportunities with a company become Deal rows. Integer cents convert to dollars. Won and lost map to closed stages. Open deals start at prospect. Only a single unambiguous contact becomes the primary contact.
- Gmail and Team Mail share Relay's deduplicated timeline with Apollo, Gemini meetings, Chatlio and other resolved activities. Descriptions include up to 2,000 characters. A form notification becomes one activity with Framer attribution. Internal submissions are skipped.
- SourceRecord stores unassigned activities and opportunities for review, including form details. No company is inferred from ad spend. Reports preserve period, timezone, campaign breakdowns and currency. Avoid summing overlapping windows. Reports and review rows are database-only.

Inspect counts without displaying customer content.

    SELECT provider, kind, count(*),
           count(*) FILTER (WHERE "targetId" IS NULL AND kind <> 'report') AS unresolved
    FROM "SourceRecord"
    WHERE "workspaceId" = 'WORKSPACE_ID'
    GROUP BY provider, kind ORDER BY provider, kind;
