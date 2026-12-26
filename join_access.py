"""Multi-channel pending-join registry synchronized with the EcoPlass Worker."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

LOGGER = logging.getLogger("ecoplass.join_access")


class JoinRequestAccess:
    def __init__(self, pending_file: Path, channel_id: int, sync_url: str, sync_secret: str):
        self.pending_file = Path(pending_file)
        self.channel_id = int(channel_id)
        self.sync_url = sync_url.rstrip("/")
        self.sync_secret = sync_secret.strip()
        if not self.sync_url:
            raise ValueError("JOIN_SYNC_URL is required")
        if not self.sync_secret:
            raise ValueError("JOIN_SYNC_SECRET is required")

    def load(self) -> dict[str, list[int]]:
        if not self.pending_file.exists():
            return {}
        try:
            raw = json.loads(self.pending_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("pending_joins.json must contain an object")
            cleaned: dict[str, list[int]] = {}
            for user_id, channels in raw.items():
                try:
                    uid = str(int(user_id))
                except (TypeError, ValueError):
                    continue
                if not isinstance(channels, list):
                    continue
                valid: set[int] = set()
                for channel in channels:
                    try:
                        valid.add(int(channel))
                    except (TypeError, ValueError):
                        continue
                if valid:
                    cleaned[uid] = sorted(valid)
            return cleaned
        except (OSError, json.JSONDecodeError, ValueError):
            LOGGER.exception("Could not load pending join-request file: %s", self.pending_file)
            raise

    def save(self, data: dict[str, list[int]]) -> None:
        self.pending_file.parent.mkdir(parents=True, exist_ok=True)
        temp = self.pending_file.with_suffix(self.pending_file.suffix + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.pending_file)

    def record(self, user_id: int, channel_id: int) -> None:
        channel = int(channel_id)
        if channel != self.channel_id:
            return
        data = self.load()
        key = str(int(user_id))
        channels = set(data.get(key, []))
        channels.add(channel)
        data[key] = sorted(channels)
        self.save(data)

    def remove(self, user_id: int, channel_id: int | None = None) -> bool:
        channel = self.channel_id if channel_id is None else int(channel_id)
        data = self.load()
        key = str(int(user_id))
        channels = data.get(key)
        if not channels or channel not in channels:
            return False
        remaining = [item for item in channels if int(item) != channel]
        if remaining:
            data[key] = remaining
        else:
            data.pop(key, None)
        self.save(data)
        return True

    def has_request(self, user_id: int) -> bool:
        return self.channel_id in self.load().get(str(int(user_id)), [])

    def _sync_blocking(self, user_id: int, action: str) -> bool:
        if action not in {"requested", "revoke"}:
            raise ValueError("Unsupported join-request sync action")
        body = json.dumps({
            "userId": str(int(user_id)),
            "channelId": str(self.channel_id),
            "action": action,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.sync_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Join-Sync-Secret": self.sync_secret,
                "User-Agent": "EcoPlassJoinBot/2.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
                return response.status == 200 and result.get("success") is True
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            LOGGER.error("Cloudflare join-request sync returned HTTP %s for channel %s: %s", exc.code, self.channel_id, detail)
            return False
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            LOGGER.warning("Cloudflare join-request sync failed for user %s / channel %s: %s", user_id, self.channel_id, exc)
            return False

    async def sync_user(self, user_id: int, action: str = "requested") -> bool:
        return await asyncio.to_thread(self._sync_blocking, int(user_id), action)


def parse_channel_ids() -> list[int]:
    # Default to both configured EcoPlass channels. Do not silently fall back
    # to the legacy one-channel CHANNEL_ID setting.
    raw = os.getenv("CHANNEL_IDS", "-1002941781737,-1005762852357").strip()
    try:
        ids = [int(part.strip()) for part in raw.split(",") if part.strip()]
    except ValueError as exc:
        raise RuntimeError("CHANNEL_IDS must be a comma-separated list of Telegram channel IDs.") from exc
    if not ids or len(set(ids)) != len(ids):
        raise RuntimeError("CHANNEL_IDS must contain at least one unique channel ID.")
    return ids


def build_access_stores(channel_ids: list[int] | None = None) -> dict[int, JoinRequestAccess]:
    ids = channel_ids or parse_channel_ids()
    webapp_url = os.getenv("WEBAPP_URL", "https://ecoplass.ninjauzbek79.workers.dev").rstrip("/")
    sync_url = os.getenv("JOIN_SYNC_URL", f"{webapp_url}/api/internal/join-request")
    secret = os.getenv("JOIN_SYNC_SECRET", "")
    pending_file = Path(os.getenv("PENDING_FILE", str(Path(__file__).with_name("pending_joins.json"))))
    return {
        channel_id: JoinRequestAccess(pending_file, channel_id, sync_url, secret)
        for channel_id in ids
    }
