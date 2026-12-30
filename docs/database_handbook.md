# Database handbook

How we look after the Rooms4You Postgres database on Render. Written for
someone doing it for the first time. Connection limits, upgrades and traffic
spikes are in [scaling_runbook.md](scaling_runbook.md).

## The rules

1. **Look freely, change carefully.** Reading is safe. Before any change to
   live data, have a backup and know how you would undo it.
2. **Table structure changes only through Django migrations.** Never add,
   rename or drop a table or column by hand: Django loses track and the next
   deploy can break.
3. **Everyday edits go through Django admin**, not SQL. Admin runs the app's
   own rules and keeps a history. SQL skips both.
4. **Never share the database URL.** It contains the password. Not in chat,
   screenshots, email or git.
5. **A backup counts only once it has been restored successfully.**
6. **Personal information stays put (POPIA).** The database holds phone
   numbers, addresses, private messages and locations. Don't export more than
   you need, and encrypt and later delete any copy.

## Connect with pgAdmin

1. Render → your database → **Info** → **Networking**: allow only your own IP
   address. By default any address can try to connect. Your site uses the
   *internal* URL, which this list does not affect; check that first (Render →
   web service → Environment → `DATABASE_URL`: an internal host has no
   `.render.com` in it). Home IP addresses change, so if you are suddenly
   locked out, update the list.
2. Render → your database → **Connect** → **External**. Keep that page open.
3. Install pgAdmin 4 from pgadmin.org, then **Add New Server**:

   | pgAdmin tab | Field | Value from Render |
   |---|---|---|
   | General | Name | `Rooms4You LIVE` |
   | Connection | Host | external hostname (ends in `.render.com`) |
   | Connection | Port | `5432` |
   | Connection | Maintenance database | database name |
   | Connection | Username / Password | as shown |
   | Parameters | SSL mode | `require` |

4. Tables are under Databases → your database → Schemas → public → Tables.
5. Start every Query Tool session with this line, so mistakes are refused:

   ```sql
   SET default_transaction_read_only = on;
   ```

   It lasts until that Query Tool tab closes. It guards against accidents; it
   is not a security lock.

## Where things are

| Table | Holds |
|---|---|
| `auth_user`, `listings_profile` | Accounts: login, then role, phone, verification |
| `listings_room`, `listings_roomimage` | Adverts and their photos |
| `listings_contact`, `listings_message` | Enquiries and private messages |
| `listings_roomstat` | Advert views (grows fastest) |
| `placements_*` | Viewings, move-ins, waitlist |
| `billing_*`, `accounts_membership` | Payments, boosts, plans |
| `stays_*` | Guest houses and bookings |
| `trust_fraudreport` | Scam reports |
| `services_*` | Movers and the safety features |
| `listings_scheduledjobrun` | When each automatic job last ran |
| `django_*` | Django's own records. Leave alone |

## Routine

| When | What |
|---|---|
| Weekly | Run `scripts/db/health_check.sql`, look into every `LOOK` |
| Weekly | Take an off-Render backup (below) |
| Monthly | Check disk, CPU and connections in Render → Metrics |
| Quarterly | Restore drill (below); review who has database and admin access |
| Before a risky deploy | Take a backup first |

## Backup and restore drill

Render's paid databases keep a rolling history: restore to a chosen moment in
the past 3 days (Hobby workspace) or 7 days (Pro). Restoring creates a **new**
database, leaving the live one alone. **Free databases have no backups, and
expire after 30 days.** Confirm the current limits on the database's
**Recovery** page.

Our own copy, in case the Render account itself is the problem. `pg_dump` must
be the same major version as the server, or newer. `LIVE_URL` is the external
URL, set in your terminal only:

```bash
pg_dump --format=custom --no-owner "$LIVE_URL" > rooms4you-$(date +%F).dump
```

Drill: restore into an **empty scratch database, never the live one**, then
compare the counts of accounts and rooms with live.

```bash
createdb restore_test
pg_restore --no-owner --no-privileges --exit-on-error -d restore_test rooms4you-YYYY-MM-DD.dump
```

## Changing live data with SQL

Only when Django admin can't do it. Look, change, check, then decide:

```sql
SELECT id, price FROM listings_room WHERE id = 123;   -- 1. is it the right row?

BEGIN;                                                -- 2. nothing is final yet
UPDATE listings_room SET price = 2500 WHERE id = 123;
-- 3. expected "UPDATE 1"? If the number is anything else: ROLLBACK;
COMMIT;                                               -- 4. or ROLLBACK; to undo
```

Don't walk away between `BEGIN` and `COMMIT`: the rows stay locked and the
site can hang waiting for them.

## When something goes wrong

| Problem | First step |
|---|---|
| Data deleted or changed by mistake | Note the time. Restore to just before it in a new database, copy back only the lost rows |
| Database password leaked | Replace the credentials in Render, update `DATABASE_URL` on the web service if it doesn't change by itself, redeploy, check the site |
| "too many connections" | Section 4 of the scaling runbook |
| Migration failed on deploy | Read the deploy log. Don't edit tables by hand to get past it |
