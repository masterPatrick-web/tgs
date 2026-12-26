"""EcoPlass Telegram bot — two-channel member OR pending-request gate.

Each required channel passes when the user is EITHER an active member OR has
an outstanding join request for that same channel. Both channel checks must
pass before the bot offers the Mini App.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Union


def load_private_env() -> None:
    """Load the private .env beside this file; host variables take priority."""
    env_path = Path(__file__).resolve().with_name(".env")
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError(f"Cannot read private .env file: {exc}") from exc
    for line_number, raw_line in enumerate(lines, 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            logging.getLogger("ecoplass").warning("Ignoring invalid .env line %s", line_number)
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


load_private_env()

from join_access import build_access_stores, parse_channel_ids  # noqa: E402
from aiogram import Bot, Dispatcher, F, types  # noqa: E402
from aiogram.exceptions import TelegramAPIError  # noqa: E402
from aiogram.filters import Command, CommandStart  # noqa: E402
from aiogram.types import (  # noqa: E402
    CallbackQuery,
    ChatJoinRequest,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    WebAppInfo,
)

LOGGER = logging.getLogger("ecoplass.bot")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://ecoplass.ninjauzbek79.workers.dev").strip()
CHANNEL_IDS = parse_channel_ids()


def parse_invite_urls() -> dict[int, str]:
    raw = os.getenv("CHANNEL_INVITE_URLS", "").strip()
    if raw:
        urls = [part.strip() for part in raw.split(",")]
    else:
        # Backward-compatible single-channel fallback.
        urls = [os.getenv("CHANNEL_INVITE_URL", "https://t.me/+QBovbxmx1-JmMmQy").strip()]
        if len(CHANNEL_IDS) > 1:
            urls.append("https://t.me/+rGPz9XqGbLFhMDky")
    if len(urls) != len(CHANNEL_IDS):
        raise RuntimeError("CHANNEL_INVITE_URLS must contain one comma-separated invite URL for every CHANNEL_IDS entry, in the same order.")
    if any(not url.startswith("https://t.me/") for url in urls):
        raise RuntimeError("Every CHANNEL_INVITE_URLS value must be an https://t.me/ URL.")
    return dict(zip(CHANNEL_IDS, urls, strict=True))


if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing. Put it in the private .env file or hosting environment.")
if not WEBAPP_URL.startswith("https://"):
    raise RuntimeError("WEBAPP_URL must use HTTPS.")
if not os.getenv("JOIN_SYNC_SECRET", "").strip():
    raise RuntimeError("JOIN_SYNC_SECRET is missing. It must match the Cloudflare Worker secret.")

CHANNEL_INVITES = parse_invite_urls()
ADMIN_IDS = {5235995973, 8790634266}
FOUNDER_IDS = ADMIN_IDS  # Must match the Worker founder allow-list.
os.environ.setdefault("PENDING_FILE", str(Path(__file__).resolve().with_name("pending_joins.json")))
ACCESS = build_access_stores(CHANNEL_IDS)
BOT = Bot(token=BOT_TOKEN)
DP = Dispatcher()


def channel_label(channel_id: int) -> str:
    index = CHANNEL_IDS.index(channel_id) + 1
    return f"Channel {index}"


def is_admin(user_id: int) -> bool:
    return int(user_id) in ADMIN_IDS


def build_request_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for channel_id in CHANNEL_IDS:
        rows.append([InlineKeyboardButton(
            text=f"📨 {channel_label(channel_id)} — Join / Request",
            url=CHANNEL_INVITES[channel_id],
        )])
    rows.append([InlineKeyboardButton(text="🔄 Check access / Tekshirish", callback_data="check_join_access")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_webapp_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🌿 Open EcoPlass", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])


def build_admin_decision_keyboard(channel_id: int, user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Approve", callback_data=f"jr:approve:{channel_id}:{user_id}"),
        InlineKeyboardButton(text="❌ Reject", callback_data=f"jr:reject:{channel_id}:{user_id}"),
    ]])


def is_member_status(member: object) -> bool:
    status_value = getattr(member, "status", "")
    status = getattr(status_value, "value", status_value)
    if status in {"creator", "administrator", "member"}:
        return True
    if status == "restricted":
        return bool(getattr(member, "is_member", False))
    return False


async def telegram_is_member(user_id: int, channel_id: int) -> bool:
    """Use live Telegram membership; the bot must be an admin in both channels."""
    try:
        member = await BOT.get_chat_member(chat_id=channel_id, user_id=user_id)
        return is_member_status(member)
    except TelegramAPIError as exc:
        LOGGER.warning("Cannot inspect user %s in %s (%s). Ensure the bot is admin in this channel. %s", user_id, channel_label(channel_id), channel_id, exc)
        return False


async def revoke_pending(user_id: int, channel_id: int, reason: str) -> bool:
    ACCESS[channel_id].remove(user_id, channel_id)
    synced = await ACCESS[channel_id].sync_user(user_id, "revoke")
    if not synced:
        LOGGER.error("Could not revoke D1 pending row for user %s / channel %s (%s)", user_id, channel_id, reason)
    return synced


async def channel_access(user_id: int, channel_id: int) -> bool:
    """A channel is satisfied by membership OR an unapproved request."""
    if user_id in FOUNDER_IDS:
        return True

    store = ACCESS[channel_id]
    if await telegram_is_member(user_id, channel_id):
        # A request may still be in D1 after Telegram approval. Remove the stale
        # row only after live membership confirms that the user is now inside.
        if store.has_request(user_id):
            await revoke_pending(user_id, channel_id, "member status confirmed")
        return True

    if store.has_request(user_id):
        return await store.sync_user(user_id, "requested")
    return False


async def access_status(user_id: int) -> tuple[bool, dict[int, bool]]:
    status: dict[int, bool] = {}
    for channel_id in CHANNEL_IDS:
        status[channel_id] = await channel_access(user_id, channel_id)
    return all(status.values()), status


def access_message(status: dict[int, bool]) -> str:
    lines = ["EcoPlass access status:"]
    for channel_id in CHANNEL_IDS:
        state = "✅ Complete" if status.get(channel_id) else "❌ Not complete"
        lines.append(f"{channel_label(channel_id)}: {state} — member OR pending request")
    lines.append("\nFor each channel, choose either membership or a pending join request. You do not need both.")
    return "\n".join(lines)


async def show_app_or_request(target: Union[types.Message, CallbackQuery], user_id: int) -> bool:
    allowed, status = await access_status(user_id)
    text = access_message(status)

    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.answer(
                "✅ Both channel checks passed. Open EcoPlass below.\n\n" + text if allowed else text,
                reply_markup=build_webapp_keyboard() if allowed else build_request_keyboard(),
            )
        await target.answer("Access granted." if allowed else "Complete the missing channel check.", show_alert=not allowed)
        return allowed

    await target.answer(
        ("✅ Both channel checks passed. You can use EcoPlass now.\n\n" + text) if allowed else text,
        reply_markup=build_webapp_keyboard() if allowed else build_request_keyboard(),
    )
    return allowed


async def notify_admins(event: ChatJoinRequest) -> None:
    channel_id = int(event.chat.id)
    user = event.from_user
    user_id = int(user.id)
    name = " ".join(part for part in [user.first_name, user.last_name] if part) or "Telegram user"
    username = f"@{user.username}" if user.username else "username unavailable"
    message = (
        f"📨 New join request — {channel_label(channel_id)}\n\n"
        f"Name: {name}\nUsername: {username}\nTelegram ID: {user_id}\n"
        f"Channel ID: {channel_id}\n\nApprove or reject this request below."
    )
    for admin_id in ADMIN_IDS:
        try:
            await BOT.send_message(admin_id, message, reply_markup=build_admin_decision_keyboard(channel_id, user_id))
        except TelegramAPIError as exc:
            LOGGER.warning("Could not notify admin %s; they may need to /start the bot first. %s", admin_id, exc)


@DP.chat_join_request()
async def on_join_request(event: ChatJoinRequest) -> None:
    channel_id = int(event.chat.id)
    if channel_id not in ACCESS:
        LOGGER.warning("Ignoring join request from unconfigured channel %s", channel_id)
        return

    user_id = int(event.from_user.id)
    ACCESS[channel_id].record(user_id, channel_id)
    synced = await ACCESS[channel_id].sync_user(user_id, "requested")
    if not synced:
        LOGGER.error("Request stored locally but failed to sync: user=%s channel=%s", user_id, channel_id)

    # Re-check both channels. Send the app button only when both are complete.
    try:
        allowed, status = await access_status(user_id)
        if allowed:
            await BOT.send_message(
                user_id,
                "✅ Both channel requirements are complete. Open EcoPlass:",
                reply_markup=build_webapp_keyboard(),
            )
        else:
            await BOT.send_message(
                user_id,
                f"✅ Your request for {channel_label(channel_id)} was recorded.\n\n" + access_message(status),
                reply_markup=build_request_keyboard(),
            )
    except TelegramAPIError as exc:
        LOGGER.info("Could not DM requester %s; they can open the bot and use /start. %s", user_id, exc)

    await notify_admins(event)


@DP.callback_query(F.data.startswith("jr:"))
async def on_admin_join_decision(callback: CallbackQuery) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin permission required.", show_alert=True)
        return

    try:
        _, decision, raw_channel_id, raw_user_id = (callback.data or "").split(":", 3)
        channel_id = int(raw_channel_id)
        user_id = int(raw_user_id)
    except (ValueError, TypeError):
        await callback.answer("Invalid request data.", show_alert=True)
        return

    if channel_id not in ACCESS or decision not in {"approve", "reject"}:
        await callback.answer("Unknown channel or action.", show_alert=True)
        return
    if not ACCESS[channel_id].has_request(user_id):
        await callback.answer("This request is already closed or missing.", show_alert=True)
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
        return

    await callback.answer("Processing request…")
    try:
        if decision == "approve":
            await BOT.approve_chat_join_request(chat_id=channel_id, user_id=user_id)
            # Avoid a login race: remove the pending row only after Telegram
            # confirms the user is now a member. chat_member updates retry this.
            is_member = await telegram_is_member(user_id, channel_id)
            if is_member:
                await revoke_pending(user_id, channel_id, "approved and membership confirmed")
                admin_text = f"✅ {user_id} approved for {channel_label(channel_id)}. Membership verified; pending row cleared."
            else:
                admin_text = f"✅ {user_id} approved for {channel_label(channel_id)}. Waiting for Telegram membership confirmation; request access remains during sync."
            user_text = f"Your {channel_label(channel_id)} request was approved. EcoPlass will recognize you as a member. Send /start if the app button does not appear."
        else:
            await BOT.decline_chat_join_request(chat_id=channel_id, user_id=user_id)
            await revoke_pending(user_id, channel_id, "rejected by EcoPlass admin")
            admin_text = f"❌ {user_id} rejected for {channel_label(channel_id)}. Pending access removed."
            user_text = f"Your {channel_label(channel_id)} join request was declined. That channel is not complete; you can request again using /start."

        if callback.message:
            await callback.message.edit_text(admin_text)
        try:
            await BOT.send_message(user_id, user_text)
            await show_app_or_request_user_message(user_id)
        except TelegramAPIError:
            LOGGER.info("Could not send decision result to user %s", user_id)
    except TelegramAPIError as exc:
        LOGGER.exception("Telegram could not %s request for user %s / channel %s", decision, user_id, channel_id)
        if callback.message:
            await callback.message.edit_text(f"⚠️ Telegram could not {decision} this request: {str(exc)[:250]}")


async def show_app_or_request_user_message(user_id: int) -> None:
    allowed, status = await access_status(user_id)
    await BOT.send_message(
        user_id,
        "✅ Both channel requirements are complete. Open EcoPlass:" if allowed else access_message(status),
        reply_markup=build_webapp_keyboard() if allowed else build_request_keyboard(),
    )


@DP.chat_member()
async def on_chat_member_update(event: ChatMemberUpdated) -> None:
    channel_id = int(event.chat.id)
    if channel_id not in ACCESS:
        return
    subject = event.new_chat_member
    user_id = int(subject.user.id)
    if is_member_status(subject) and ACCESS[channel_id].has_request(user_id):
        await revoke_pending(user_id, channel_id, "Telegram membership update")


@DP.message(CommandStart())
async def start(message: types.Message) -> None:
    if message.from_user:
        await show_app_or_request(message, message.from_user.id)


@DP.callback_query(F.data == "check_join_access")
async def check_access(callback: CallbackQuery) -> None:
    await show_app_or_request(callback, callback.from_user.id)


@DP.message(Command("pending"))
async def list_pending(message: types.Message) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    rows = ACCESS[CHANNEL_IDS[0]].load()
    lines = []
    for channel_id in CHANNEL_IDS:
        ids = [uid for uid, channels in rows.items() if channel_id in channels]
        lines.append(f"{channel_label(channel_id)} ({channel_id}): {len(ids)} pending")
        lines.extend(f"  • {uid}" for uid in ids[:50])
    await message.answer("\n".join(lines) + "\n\nClear one with /clear_pending USER_ID CHANNEL_ID, or all channels with /clear_pending USER_ID")


@DP.message(Command("clear_pending"))
async def clear_pending(message: types.Message) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) not in {2, 3} or not parts[1].isdigit():
        await message.answer("Usage: /clear_pending USER_ID [CHANNEL_ID]")
        return
    user_id = int(parts[1])
    if user_id in FOUNDER_IDS:
        await message.answer("Founder access is protected.")
        return
    channel_ids = [int(parts[2])] if len(parts) == 3 and parts[2].lstrip("-").isdigit() else (CHANNEL_IDS if len(parts) == 2 else [])
    if not channel_ids or any(channel_id not in ACCESS for channel_id in channel_ids):
        await message.answer("Unknown channel ID. Use one of the configured channel IDs.")
        return
    outcomes = []
    for channel_id in channel_ids:
        ACCESS[channel_id].remove(user_id, channel_id)
        ok = await ACCESS[channel_id].sync_user(user_id, "revoke")
        outcomes.append(f"{channel_label(channel_id)}: {'cleared' if ok else 'D1 sync failed'}")
    await message.answer(f"User {user_id}\n" + "\n".join(outcomes))


async def verify_bot_channel_permissions() -> None:
    me = await BOT.get_me()
    LOGGER.info("Bot authenticated as @%s", me.username)
    all_ok = True
    for channel_id in CHANNEL_IDS:
        try:
            member = await BOT.get_chat_member(chat_id=channel_id, user_id=me.id)
            status_value = getattr(member, "status", "")
            status = getattr(status_value, "value", status_value)
            can_invite = bool(getattr(member, "can_invite_users", False))
            if status not in {"creator", "administrator"}:
                all_ok = False
                LOGGER.error("BOT IS NOT AN ADMIN IN %s (%s). Add it as admin; it cannot reliably verify subscribers or receive join requests otherwise.", channel_label(channel_id), channel_id)
            elif status == "administrator" and not can_invite:
                all_ok = False
                LOGGER.error("BOT lacks can_invite_users in %s (%s). Enable it so join-request events are delivered.", channel_label(channel_id), channel_id)
            else:
                LOGGER.info("%s permission check passed (status=%s, can_invite_users=%s).", channel_label(channel_id), status, can_invite)
        except TelegramAPIError as exc:
            all_ok = False
            LOGGER.error("Cannot access %s (%s). Add the bot as admin. Telegram: %s", channel_label(channel_id), channel_id, exc)
    if not all_ok:
        LOGGER.error("ACCESS GATE IS NOT FULLY CONFIGURED. Both channels must show permission check passed.")


async def main() -> None:
    LOGGER.info("Starting EcoPlass multi-channel access bot for channels: %s", ", ".join(map(str, CHANNEL_IDS)))
    try:
        await verify_bot_channel_permissions()
        await DP.start_polling(BOT, allowed_updates=DP.resolve_used_update_types())
    finally:
        await BOT.session.close()


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        LOGGER.info("EcoPlass bot stopped.")
