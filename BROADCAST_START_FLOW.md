# Broadcast Onboarding and Eligibility Workflow

## Operational behavior
- Promotional notification consent is obtained during Facebook onboarding before customers are transferred to Telegram.
- Customers receive **no duplicate Telegram opt-in notice, popup, or enrollment step** on `/start`. Existing welcome text, bonus options, and game selection remain unchanged.
- Customer-facing `/optin` and `/optout` commands are removed from command handlers, Telegram command menus, `/help`, and `/privacy`.
- Broadcast preview (`/broadcast`), confirmation, and final pre-send delivery checks enforce consistent eligibility rules:
  - Excluded: administratively blocked customers (`is_blocked`), Telegram-unreachable customers (`bot_blocked`), customers with withdrawn consent (`marketing_opted_out`), and deleted/removed customers.
  - Sending a broadcast still requires the authorized staff member who created the draft to confirm the preview; broadcast messages are paced with at least one second between sends, and staff-topic broadcast mirrors are delivered silently (`disable_notification=True`).
- Manual unsubscribe (`db.opt_in(uid, False)` setting `marketing_opted_out = TRUE`), customer blocking (`/block`), and customer deletion (`/delete_data` or `db.delete_user(uid)`) remain preserved and prevent queued or future promotional deliveries without resetting historical withdrawal flags.

## Known provenance limitation
- The existing PostgreSQL schema does not contain a separate Facebook-consent provenance column; `source` is only populated when customers enter via an explicit deep link (`/start src_facebook`), and legacy records may have `source IS NULL`.
- Consequently, the bot's SQL eligibility rules cannot technically distinguish an organic/direct Telegram registration from a Facebook-transferred customer whose `source` is `NULL`. Eligibility therefore relies on the owner's Facebook transfer workflow combined with manual removal, blocking, and consent-withdrawal records.
- Historical preference and withdrawal flags (`marketing_opted_out`) are never automatically reset, and removed customers are never silently re-enrolled.

## Verification after deployment
- Verify `/help`, `/privacy`, and the Telegram public command menu show no `/optin` or `/optout` entries while retaining `/start`, `/games`, `/support`, `/privacy`, and `/delete_data`.
- Verify `/bcheck <telegram_id>` and `/broadcast` draft previews reflect consistent eligibility and continue excluding blocked, unreachable, withdrawn, and deleted customers.
