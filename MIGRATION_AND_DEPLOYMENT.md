# Winners Paradise Hub — Migration, Security, and Deployment Guide

> **Notice:** No production database migration, Railway restart, or deployment was executed as part of this code remediation. Execute these steps only after separate test verification and change approval.

## 1. Pre-Deployment Backup Requirements

1. Take a full logical PostgreSQL backup (`pg_dump --format=custom`) and/or Railway point-in-time snapshot of the production database before deploying.
2. Verify the backup is readable and note the exact production git baseline SHA (`37d82806fbcf6e5df36cd20be5cc9943a211b79c`).
3. Confirm only **one** Railway service / replica polls Telegram with `BOT_TOKEN` (never run a second poller instance).
4. Review existing Railway environment variables (`BOT_TOKEN`, `SUPPORT_GROUP_ID`, `DATABASE_URL`, `OWNER_IDS`, `AUTHORIZED_STAFF_IDS`, `PRIVACY_POLICY_URL`, `RETENTION_DAYS`, `MAX_DELIVERY_ATTEMPTS`, `BROADCAST_GAP_SECONDS`) and preserve them intact.

## 2. Additive Database Migration Summary

All schema changes run inside `Database.migrate()` within a single transaction serialized by `pg_advisory_xact_lock(77192837465519283)`. Every operation is additive and idempotent (`CREATE TABLE IF NOT EXISTS`, `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`). Existing tables, primary keys, foreign keys (`ON DELETE CASCADE`), customer IDs, topic mappings, staff records, and historical records are preserved untouched.

### Added Columns and Tables

- `winners_paradise_hub_users`:
  - `profile_content_hash TEXT`
  - `topic_title_cached TEXT`
  - `consent_updated_at TIMESTAMPTZ`
  - `bot_blocked_at TIMESTAMPTZ`
  - `topic_creation_uncertain BOOLEAN NOT NULL DEFAULT FALSE`, `topic_creation_uncertain_at TIMESTAMPTZ`, `topic_creation_error TEXT NOT NULL DEFAULT ''`, `topic_creation_op_id TEXT`, `topic_creation_started_at TIMESTAMPTZ`
  - `profile_creation_uncertain BOOLEAN NOT NULL DEFAULT FALSE`, `profile_creation_uncertain_at TIMESTAMPTZ`, `profile_creation_error TEXT NOT NULL DEFAULT ''`, `profile_creation_op_id TEXT`, `profile_creation_topic_id BIGINT`, `profile_creation_started_at TIMESTAMPTZ`
  - `profile_pin_pending BOOLEAN NOT NULL DEFAULT FALSE`, `profile_pinned_message_id BIGINT`
  - Non-unique partial lookup indexes `winners_paradise_hub_users_topic_id` and `winners_paradise_hub_users_profile_msg_id` for conflict-safe ownership validation.
- `winners_paradise_hub_accounts`:
  - `account_password_encrypted TEXT`
  - `password_migrated_at TIMESTAMPTZ`
  - *(Existing `account_password TEXT` is preserved until an explicitly approved post-migration cleanup.)*
- `winners_paradise_hub_outbox`:
  - `skip_reason TEXT`, `telegram_message_id BIGINT`, `finished_at TIMESTAMPTZ`, `first_attempt_at TIMESTAMPTZ`, `claim_token UUID`, `delivery_verified BOOLEAN`, `delivery_phase TEXT`, `broadcast_id BIGINT`
  - Indexes for lane-separated claiming, active lease expiry, broadcast reconciliation, per-customer ordering, and 24-hour support transport latency.
- `winners_paradise_hub_broadcasts`:
  - `completed_at TIMESTAMPTZ`, `queued_count INTEGER`, `queued_count_source TEXT`, `request_key TEXT`, `expires_at TIMESTAMPTZ`
  - Partial unique index on `request_key WHERE request_key IS NOT NULL`.
- `winners_paradise_hub_broadcasts_mirrors`:
  - `skip_reason TEXT`, `finished_at TIMESTAMPTZ`, `claim_token UUID`, `telegram_message_id BIGINT`, `delivery_phase TEXT`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`
  - Pending mirror index.
- `winners_paradise_hub_profile_queue` (new additive table):
  - Coalesced per-customer background profile refresh queue with monotonic `generation BIGINT NOT NULL DEFAULT 1` fencing and `REFERENCES winners_paradise_hub_users(user_id) ON DELETE CASCADE`.

### Non-Destructive Backfills

1. **`broadcast_id` backfill:** Parses only strictly validated keys matching `^broadcast:[0-9]{1,18}:[0-9]{1,18}$`. Malformed or orphaned legacy keys are preserved untouched and logged as aggregate counts.
2. **Historical count reconstruction (`queued_count` & `queued_count_source`):** Backfills `queued_count` from surviving outbox rows for historical non-draft broadcasts and marks `queued_count_source = 'reconstructed_from_legacy_rows'`. Only newly confirmed broadcasts receive `queued_count_source = 'original_recorded'`. Reconstructed counts are never presented as verified original recipient totals.
3. **Historical parent state reconciliation:** Transitions previously stuck `queued` / `processing` parent rows (such as Broadcast #148) to their true terminal state (`completed`, `completed_with_skips`, `completed_with_errors`, `completed_with_uncertain`) **without** modifying, deleting, or resending any historical child jobs.
4. **Legacy delivery receipts:** Historical `sent` rows keep `delivery_verified = NULL` and `telegram_message_id = NULL` and are reported as `Legacy recorded sent` rather than fabricated as API-verified deliveries.

### Operational Caveats (In-Flight Sends & Ambiguous Creations)

- **Already-transmitted Telegram requests cannot necessarily be recalled:** Pre-send transactional eligibility checks (`outbox_authorize_and_mark_sending()`) run after rate-limit waiting and immediately before external API transmission, and manual unsubscribe (`db.opt_in(..., False)`) cancels both `pending` and pre-sending `processing` broadcast jobs. However, once a request has entered `delivery_phase = 'sending'` and been transmitted to Telegram, a concurrent unsubscribe, deletion, or `/block` cannot recall the in-flight HTTP request.
- **Durable topic/profile creation intents, reconciliation safety & pin recovery:** Before calling `create_forum_topic()` or creating a new profile with `send_message()`, the bot durably commits a unique operation ID (`topic_creation_op_id` / topic-fenced `profile_creation_op_id`) alongside `*_creation_uncertain = TRUE`. If persistence fails, the external Telegram call is not executed; if the process crashes, is cancelled, times out, or hits an uncertain database commit after initiating creation, the intent remains recorded and blocks blind duplicate creation (and newly created Telegram topics are never auto-deleted on uncertain DB commits). Intents clear only after transactional assignment or a definitive Telegram API rejection (`RetryAfter` / non-network 4xx). Topic assignment (`assign_topic()`) transactionally validates ownership across both `winners_paradise_hub_users` and `winners_paradise_hub_topics`, protects against concurrent races, and rolls back the entire transaction on ownership or fencing conflicts without overwriting another customer's mapping. Ordinary `/reconciletopic` and `/reconcileprofile` require an unresolved creation intent and enforce operation-ID fencing; linking an existing profile requires replying directly to the verified bot-generated profile card inside the customer's topic (bare unverifiable message IDs and unrelated messages are rejected). Authorized staff review pending intents with `/uncertain` and resolve them with `/reconciletopic <customer_id> <topic_id|recreate> [op_id]` or by replying with `/reconcileprofile [op_id]` (or `/reconcileprofile recreate [op_id]`). Profile pin completion is tracked independently via `profile_pin_pending` / `profile_pinned_message_id` so failed pins retry on subsequent refreshes without duplicating the profile message or skipping when `profile_content_hash` is unchanged.
- **Lifecycle ordering:** Worker draining runs in `post_stop()` before python-telegram-bot closes the Telegram HTTP client; `post_shutdown()` handles final idempotent PostgreSQL pool closure.

## 3. Recommended Deployment Order

1. **Run offline regression suite** (`python -m pytest -q`) and CI compilation checks on the release commit.
2. **Run PostgreSQL integration specifications** against a staging/disposable database using `TEST_DATABASE_URL` (never production `DATABASE_URL`).
3. **Take production PostgreSQL backup / snapshot.**
4. **Configure optional new Railway environment variables** (safe defaults apply if omitted):
   - `WORKER_SHUTDOWN_TIMEOUT_SECONDS=15`
   - `SUPPORT_QUEUE_WARN_SECONDS=30`
   - `DB_CONCURRENCY_LIMIT=8`
   - `DELIVERY_LEASE_SECONDS=120`
   - `BROADCAST_DRAFT_TTL_SECONDS=900`
   - `TELEGRAM_CONNECT_TIMEOUT_SECONDS=10`
   - `TELEGRAM_READ_TIMEOUT_SECONDS=20`
   - `TELEGRAM_WRITE_TIMEOUT_SECONDS=20`
   - `TELEGRAM_API_CALL_TIMEOUT_SECONDS=30`
   - `ACCOUNT_SECRET_STORAGE_ENABLED=false` (recommended default)
   - `ACCOUNT_ENCRYPTION_KEY=` (only required if encrypting/migrating legacy credentials or enabling encrypted storage)
   - `CREDENTIAL_ADMIN_IDS=` (separately authorized numeric Telegram IDs for audited private `/recoversecret`)
5. **Deploy the single Railway worker service.** On startup, `build_app()` runs `db.migrate()`, seeds owners/initial staff (respecting revoked accounts), and starts the four independent worker lanes (`support-outbox`, `notification-outbox`, `staff-mirror-outbox`, `profile-maintenance`).
6. **Verify post-deploy health** in the support group using `/health` and `/bstatus`.

## 4. Legacy Game Password Security and Resumable Migration

### Important Exposure Disclosure

- Historical Telegram messages already sent inside shared staff forum topics, customer chats, staff devices, and prior PostgreSQL backups may already contain plaintext game passwords.
- **Encryption at rest cannot retroactively remove prior exposures** in Telegram message history or older database backups. Rotate affected customer game passwords and expire old unencrypted backups according to your security policy.

### Resumable Legacy Migration Procedure

Legacy plaintext values in `winners_paradise_hub_accounts.account_password` are **not** automatically destroyed on deploy. When ready to migrate legacy credentials:

1. Generate a strong Fernet key offline and store it ONLY in Railway Variables as `ACCOUNT_ENCRYPTION_KEY`:
   ```bash
   python -c "from security import generate_encryption_key; print(generate_encryption_key())"
   ```
2. Run **Phase 1 & 2 (encrypt + verify, non-destructive)** in a controlled one-off task:
   ```python
   import asyncio
   from database import Database
   from security import AccountSecretVault, migrate_legacy_account_passwords
   from settings import Config

   async def main():
       cfg = Config()
       db = Database(cfg.db_url, max_concurrency=2)
       vault = AccountSecretVault(cfg.account_encryption_key, storage_enabled=cfg.account_secret_storage_enabled)
       result = await migrate_legacy_account_passwords(db, vault, clear_plaintext=False)
       print(result)
       db.close()

   asyncio.run(main())
   ```
3. Confirm `mismatched_ids == []` and `verified` matches the expected row count.
4. Only after explicit security sign-off, run **Phase 3 (clear verified plaintext)** passing `clear_plaintext=True, approved_by=<authorized_admin_telegram_id>`. Every cleared batch is audited in `winners_paradise_hub_activity`.
5. Keep `ACCOUNT_SECRET_STORAGE_ENABLED=false` unless ongoing encrypted storage is operationally required, and use `/resetsecret <Game>` to favor password resets over static credential storage.

## 5. Rollback Limitations

- **Code rollback:** Because all schema migrations are strictly additive (`ADD COLUMN IF NOT EXISTS`, `CREATE TABLE IF NOT EXISTS`), rolling back the application image to baseline `37d82806fbcf6e5df36cd20be5cc9943a211b79c` will not break existing table layouts, **with the following limitations**:
  1. New outbox states (`skipped`, `uncertain`) and parent broadcast states (`completed*`) created under the new release are not recognized by the older `/bstatus` display (though old workers will ignore terminal states and will **not** resend them).
  2. Any accounts saved with `account_password_encrypted` (and `account_password = NULL`) will not be decryptable by the older code.
  3. Rolling back reintroduces the legacy auto-opt-in `/start` behavior, single shared outbox worker head-of-line blocking, and plaintext `/accounts` exposure—avoid rolling back unless addressing a severe startup defect, and restore the pre-deploy PostgreSQL snapshot only if a full point-in-time state rollback is required (accepting loss of messages/records created after the snapshot).
