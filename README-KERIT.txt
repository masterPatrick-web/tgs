ECOPLASS — TWO-CHANNEL TELEGRAM BOT
==================================

Upload main.py, join_access.py and requirements.txt to your Kerit Python app.
Copy .env.example to .env and fill in the secrets privately. Never upload .env
to GitHub or paste the bot token / sync secret into chat.

Required .env values:
  BOT_TOKEN=YOUR_CURRENT_TELEGRAM_BOT_TOKEN
  JOIN_SYNC_SECRET=THE_SAME_SECRET_CONFIGURED_ON_CLOUDFLARE
  WEBAPP_URL=https://ecoplass.ninjauzbek79.workers.dev
  CHANNEL_IDS=-1002941781737,-1005762852357
  CHANNEL_INVITE_URLS=https://t.me/+QBovbxmx1-JmMmQy,https://t.me/+rGPz9XqGbLFhMDky

The bot must be an administrator in BOTH channels and have can_invite_users
enabled in both. On startup, check the log for a permission pass for each.

Policy: every channel is satisfied by either current membership OR a pending
join request for that same channel. Both channels must independently pass.
Creators, administrators and normal members count as members.

Commands:
  /start — check both channels and show the Mini App or missing channel links
  /pending — show local pending request records for each channel (admins)
  /clear_pending USER_ID [CHANNEL_ID] — clear one channel or all records (admins)

Approving a request removes only that channel's pending row after Telegram
confirms membership; the user remains authorized through membership. Rejecting
a request removes only that channel's pending row.
