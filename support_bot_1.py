# =============================================================================
# support_bot_1.py  —  Jarvis Backup Security Bot #1
#                      PRIMARY ROLE: Channel & Role Restoration Guardian
# =============================================================================
#
# ── PRIMARY RESPONSIBILITIES ─────────────────────────────────────────────────
#   1. BAN bots that delete channels or roles (anti-nuke)
#   2. RESTORE deleted channels, roles, and server names automatically
#   3. DETECT coordinated multi-bot nuke attacks and neutralise them
#   4. SELF-DEFENCE: restore Admin permission if a bot strips it
#   5. AUTO-KICK impersonation bots (CRITICAL risk) on join
#
# ── SECONDARY (BACKUP) RESPONSIBILITIES ──────────────────────────────────────
#   • Handle mass-ban attacks if the primary bot is offline
#   • Kick HIGH-risk bots on join if the primary bot is offline
#
# ── DEFERRED TO BACKUP BOT #2 (Member & Bot Guardian) ───────────────────────
#   • MEDIUM / LOW risk bot-join approval votes → handled by Bot #2
#
# Required env var: DISCORD_TOKEN_SUPPORT_1
# Shared data dir:  data/  (reads the same channel_backup.json as main.py so
#                   restores work even if the primary bot is offline)
#
# Optimizations:
#   • asyncio.create_task on every security event (non-blocking fast path)
#   • aiohttp.ClientSession shared across all HTTP calls
#   • Minimal intents — only what's needed for security monitoring
#   • uvloop on Linux (Railway) for lowest possible event-loop latency
#   • Guild log channel cached per-guild (no utils.get on every event)
#   • chunk_guilds_at_startup=False for fast connect
# =============================================================================

from __future__ import annotations
import asyncio
import aiohttp
import contextlib
import datetime
import difflib
import fcntl
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict, deque

import discord
from discord.ext import commands, tasks
from discord import app_commands

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s SUPPORT-1 %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ── Data directory (shared with main bot) ─────────────────────────────────
_SCRIPT_DIR  = os.path.dirname(os.path.abspath(__file__))
_DATA_DIR    = os.path.join(_SCRIPT_DIR, "data")
_BACKUP_FILE = os.path.join(_DATA_DIR, "channel_backup.json")
_MSG_LOG_DIR = os.path.join(_DATA_DIR, "messages")

_RESTORE_MSG_DELAY = 0.4
MAX_CHANNELS       = 100   # maximum channels (categories + text/voice) backed up and restored per guild

# ── Regex ──────────────────────────────────────────────────────────────────
INVITE_RE = re.compile(r"discord(?:\.gg|\.com/invite)/\S+", re.IGNORECASE)

# ── Shared aiohttp session ─────────────────────────────────────────────────
_http_session: aiohttp.ClientSession | None = None

# ── Cached log channel per guild ──────────────────────────────────────────
_log_cache: dict[int, int | None] = {}   # guild_id -> channel_id or None

def _invalidate_log_cache(guild_id: int):
    _log_cache.pop(guild_id, None)

async def _get_log_channel(guild: discord.Guild) -> discord.TextChannel | None:
    gid = guild.id
    if gid in _log_cache:
        cid = _log_cache[gid]
        if cid is None: return None
        ch = guild.get_channel(cid)
        if ch: return ch
        _log_cache.pop(gid, None)
    ch = discord.utils.get(guild.text_channels, name="jarvis")
    _log_cache[gid] = ch.id if ch else None
    return ch

# ── JSON helpers ──────────────────────────────────────────────────────────

def _load_json(path: str, default=None):
    os.makedirs(_DATA_DIR, exist_ok=True)
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return default if default is not None else {}

def _save_json(path: str, data):
    os.makedirs(_DATA_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)

# ─────────────────────────────────────────────────────────────────────────────
# Logging helper
# ─────────────────────────────────────────────────────────────────────────────

async def _log(guild: discord.Guild, title: str, actor, description: str, color=None):
    if color is None: color = discord.Color.blurple()
    ch = await _get_log_channel(guild)
    if ch is None: return
    embed = discord.Embed(color=color, timestamp=datetime.datetime.now(datetime.timezone.utc))
    embed.set_author(name=f"\u200b> | AUTHORISED : BACKUP BOT #1 | 🦋",
                     icon_url=guild.me.display_avatar.url if guild.me else None)
    embed.add_field(name="\u200b", value=f"**{title}**", inline=False)
    embed.add_field(name="\u200b", value=description, inline=False)
    embed.set_footer(text="Jarvis Backup Bot #1 | Secure Unbypassable Security | 🦋")
    try: await ch.send(embed=embed)
    except (discord.Forbidden, discord.HTTPException): pass


# ─────────────────────────────────────────────────────────────────────────────
# Cross-process backup file lock
# ─────────────────────────────────────────────────────────────────────────────
# main.py, support_bot_1.py and support_bot_2.py are three INDEPENDENT
# processes that all read and write the same multi-guild channel_backup.json.
# Every mutation must go through this lock, re-read the file fresh from disk,
# touch only the one guild bucket it cares about, and write the merged result
# straight back — never a long-held in-memory snapshot of the entire file.
# Without this, one bot process could persist a stale copy of the whole file
# (taken before another bot's write for a DIFFERENT guild landed) and
# silently stomp that other guild's bucket. That is what caused one server's
# channels/categories to be recreated when restoring an unrelated server.
# The lock is a plain flock on a sidecar file, which the OS releases
# automatically even if a bot process dies, so it can never wedge the other
# two bots.
_BACKUP_LOCK_FILE = _BACKUP_FILE + ".lock"

@contextlib.contextmanager
def _backup_file_lock():
    os.makedirs(_DATA_DIR, exist_ok=True)
    fh = open(_BACKUP_LOCK_FILE, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


# ─────────────────────────────────────────────────────────────────────────────
# Lightweight BackupStore (read-only except mark_deleted + restore)
# ─────────────────────────────────────────────────────────────────────────────

class BackupStore:
    def __init__(self):
        with _backup_file_lock():
            self._data = _load_json(_BACKUP_FILE, default={})
        self._restore_locks: dict = defaultdict(asyncio.Lock)

    def _read_fresh(self) -> dict:
        """Reload the whole backup file from disk under the cross-process
        lock. Call before reading any guild's bucket for a
        restore-affecting decision."""
        with _backup_file_lock():
            self._data = _load_json(_BACKUP_FILE, default={})
        return self._data

    def _commit_guild_bucket(self, guild_id: int, mutate) -> dict:
        """Atomically read-modify-write ONLY this guild's bucket, always
        against the freshest on-disk state, so this process can never
        clobber another guild's bucket or lose a concurrent update to the
        same guild made by main.py or support_bot_2.py."""
        key = str(guild_id)
        with _backup_file_lock():
            disk = _load_json(_BACKUP_FILE, default={})
            bucket = disk.get(key) or {"channels": {}, "settings": {}}
            mutate(bucket)
            disk[key] = bucket
            _save_json(_BACKUP_FILE, disk)
            self._data = disk
        return self._data[key]

    def _guild_bucket(self, guild_id: int) -> dict:
        key = str(guild_id)
        if key not in self._data:
            self._data[key] = {"channels": {}, "settings": {}}
        return self._data[key]

    def _pack_overwrites(self, channel) -> dict:
        packed = {}
        for target, ow in channel.overwrites.items():
            allow, deny = ow.pair()
            packed[str(target.id)] = {
                "kind": "role" if isinstance(target, discord.Role) else "member",
                "allow": allow.value, "deny": deny.value,
            }
        return packed

    def _channel_type_val(self, ch) -> int:
        return ch.type.value

    def cache_channel(self, channel: discord.abc.GuildChannel):
        if isinstance(channel, discord.CategoryChannel):
            record = {"id": channel.id, "type": self._channel_type_val(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": None, "overwrites": self._pack_overwrites(channel), "status": "active"}
        elif isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            record = {"id": channel.id, "type": self._channel_type_val(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "bitrate": channel.bitrate, "user_limit": channel.user_limit,
                      "rtc_region": str(channel.rtc_region) if channel.rtc_region else None,
                      "nsfw": getattr(channel, "nsfw", False), "status": "active"}
        elif isinstance(channel, discord.ForumChannel):
            record = {"id": channel.id, "type": self._channel_type_val(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "topic": channel.topic, "nsfw": channel.nsfw,
                      "slowmode_delay": channel.slowmode_delay, "status": "active"}
        elif isinstance(channel, discord.TextChannel):
            record = {"id": channel.id, "type": self._channel_type_val(channel),
                      "name": channel.name, "position": channel.position,
                      "category_id": channel.category_id, "overwrites": self._pack_overwrites(channel),
                      "topic": channel.topic, "nsfw": channel.nsfw,
                      "slowmode_delay": channel.slowmode_delay, "is_news": channel.is_news(), "status": "active"}
        else:
            return

        def _mutate(bucket, _channel_id=channel.id, _record=record):
            existing = bucket["channels"].get(str(_channel_id))
            if existing and existing.get("status") == "deleted":
                _record["status"] = "active"
            bucket["channels"][str(_channel_id)] = _record

        self._commit_guild_bucket(channel.guild.id, _mutate)

    def cache_guild(self, guild: discord.Guild):
        settings = {
            "name": guild.name,
            "rules_channel_id": guild.rules_channel.id if guild.rules_channel else None,
            "public_updates_channel_id": guild.public_updates_channel.id if guild.public_updates_channel else None,
            "system_channel_id": guild.system_channel.id if guild.system_channel else None,
            "afk_channel_id": guild.afk_channel.id if guild.afk_channel else None,
        }

        def _mutate(bucket, _settings=settings):
            bucket["settings"] = _settings

        self._commit_guild_bucket(guild.id, _mutate)
        for role in guild.roles:
            self.cache_role(role)
        all_channels = (list(guild.categories) +
                        [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)])
        for ch in all_channels[:MAX_CHANNELS]:
            self.cache_channel(ch)

    # ── Roles (part of a server's "template": permissions live on roles) ────

    def cache_role(self, role: discord.Role):
        if role.is_default():
            return
        record = {"id": role.id, "name": role.name, "color": role.color.value,
                  "hoist": role.hoist, "mentionable": role.mentionable,
                  "permissions": role.permissions.value, "position": role.position, "status": "active"}

        def _mutate(bucket, _role_id=role.id, _record=record):
            roles = bucket.setdefault("roles", {})
            existing = roles.get(str(_role_id))
            if existing and existing.get("status") == "deleted":
                _record["status"] = "active"
            roles[str(_role_id)] = _record

        self._commit_guild_bucket(role.guild.id, _mutate)

    def mark_role_deleted(self, guild_id: int, role_id: int):
        deleted_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _mutate(bucket, _role_id=role_id, _deleted_at=deleted_at):
            roles = bucket.setdefault("roles", {})
            record = roles.get(str(_role_id))
            if record is None: return
            record["status"] = "deleted"
            record["deleted_at"] = _deleted_at

        self._commit_guild_bucket(guild_id, _mutate)

    def get_deleted_role_ids(self, guild_id: int) -> list:
        self._read_fresh()
        bucket = self._guild_bucket(guild_id)
        return [int(rid) for rid, rec in bucket.get("roles", {}).items() if rec.get("status") == "deleted"]

    def _mark_role_restored(self, guild_id: int, old_id: int, new_id: int):
        def _mutate(bucket, _old_id=old_id, _new_id=new_id):
            rec = bucket.get("roles", {}).get(str(_old_id))
            if rec is not None:
                rec["status"] = "restored"
                rec["restored_as"] = _new_id

        self._commit_guild_bucket(guild_id, _mutate)

    def _resolve_role(self, guild: discord.Guild, old_role_id: int):
        role = guild.get_role(old_role_id)
        if role: return role
        bucket = self._guild_bucket(guild.id)
        roles_bucket = bucket.get("roles", {})
        seen = set()
        rec = roles_bucket.get(str(old_role_id))
        while rec and rec.get("restored_as") and rec["restored_as"] not in seen:
            seen.add(rec["restored_as"])
            role = guild.get_role(rec["restored_as"])
            if role: return role
            rec = roles_bucket.get(str(rec["restored_as"]))
        return None

    def _resolve_channel(self, guild: discord.Guild, old_channel_id: int):
        """Find the current channel object for a backed-up channel ID.

        When restore_channels is called one channel at a time (e.g. from
        _restore_and_report), a category is recreated in one call and gets a
        brand-new Discord ID. A subsequent call for a child channel looks up
        the OLD category ID — guild.get_channel(old_id) returns None because
        the old ID is gone. This method follows the 'restored_as' pointer
        stored by _mark_channel_restored so category lookups succeed across
        separate restore_channels calls, keeping channels in their correct
        categories instead of being orphaned at the top level."""
        ch = guild.get_channel(old_channel_id)
        if ch:
            return ch
        bucket = self._guild_bucket(guild.id)
        channels_bucket = bucket.get("channels", {})
        seen = set()
        rec = channels_bucket.get(str(old_channel_id))
        while rec and rec.get("restored_as") and rec["restored_as"] not in seen:
            seen.add(rec["restored_as"])
            ch = guild.get_channel(rec["restored_as"])
            if ch:
                return ch
            rec = channels_bucket.get(str(rec["restored_as"]))
        return None

    async def restore_roles(self, guild: discord.Guild, role_ids: list, reason: str) -> dict:
        lock = self._restore_locks[("roles", guild.id)]
        async with lock:
            self._read_fresh()
            bucket = self._guild_bucket(guild.id)
            roles_bucket = bucket.get("roles", {})
            records = {int(rid): rec for rid, rec in roles_bucket.items() if int(rid) in role_ids}
            records = {rid: rec for rid, rec in records.items() if guild.get_role(rid) is None}
            summary = {"restored": [], "failed": []}
            if not records:
                return summary
            for rec in sorted(records.values(), key=lambda r: r.get("position", 0), reverse=True):
                try:
                    new_role = await guild.create_role(
                        name=rec["name"], colour=discord.Colour(rec.get("color", 0) or 0),
                        hoist=rec.get("hoist", False), mentionable=rec.get("mentionable", False),
                        permissions=discord.Permissions(rec.get("permissions", 0)), reason=reason)
                except (discord.Forbidden, discord.HTTPException) as e:
                    logger.warning(f"[BACKUP-1] Role restore failed for {rec['name']}: {e}")
                    summary["failed"].append(rec["name"])
                    continue
                summary["restored"].append(new_role.name)
                self.cache_role(new_role)
                self._mark_role_restored(guild.id, rec["id"], new_role.id)
                await asyncio.sleep(0.3)
            return summary

    def mark_deleted(self, guild_id: int, channel_id: int):
        deleted_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _mutate(bucket, _channel_id=channel_id, _deleted_at=deleted_at):
            record = bucket["channels"].get(str(_channel_id))
            if record is None: return
            record["status"] = "deleted"
            record["deleted_at"] = _deleted_at

        self._commit_guild_bucket(guild_id, _mutate)

    def get_deleted_channel_ids(self, guild_id: int) -> list:
        self._read_fresh()
        bucket = self._guild_bucket(guild_id)
        return [int(cid) for cid, rec in bucket["channels"].items() if rec.get("status") == "deleted"]

    def _mark_channel_restored(self, guild_id: int, old_id: int, new_id: int, perm_pending: bool = False):
        def _mutate(bucket, _old_id=old_id, _new_id=new_id, _pending=perm_pending):
            rec = bucket["channels"].get(str(_old_id))
            if rec is not None:
                rec["status"] = "restored"
                rec["restored_as"] = _new_id
                # perm_pending=True means this channel/category was recreated with
                # its STRUCTURE only (name/type/position) — its permission
                # overwrites were deliberately left blank so Backup Bot #2 can
                # apply them once it has also recreated the roles they reference.
                rec["perm_pending"] = _pending

        self._commit_guild_bucket(guild_id, _mutate)

    def set_pending_permission_restore(self, guild_id: int, value: bool = True):
        """Flag (or clear) this guild's bucket so Backup Bot #2's watcher loop
        knows a channel/category recovery just finished and it should now
        recreate roles + reapply permission overwrites."""
        def _mutate(bucket, _value=value):
            bucket["pending_permission_restore"] = _value
        self._commit_guild_bucket(guild_id, _mutate)

    def _msg_log_path(self, guild_id: int, channel_id: int) -> str:
        d = os.path.join(_MSG_LOG_DIR, str(guild_id))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{channel_id}.jsonl")

    def read_messages(self, guild_id: int, channel_id: int, limit: int = 5000) -> list:
        """Return up to `limit` most-recent messages, sorted oldest-first,
        deduplicated by message ID."""
        path = self._msg_log_path(guild_id, channel_id)
        if not os.path.exists(path): return []
        out = []
        try:
            with open(path) as f:
                for line in f:
                    line = line.strip()
                    if not line: continue
                    try: out.append(json.loads(line))
                    except json.JSONDecodeError: continue
        except OSError:
            pass
        if len(out) > limit:
            out = out[-limit:]
        out.sort(key=lambda m: m.get("ts", ""))
        seen_ids: set = set()
        deduped = []
        for m in out:
            mid = m.get("id")
            if mid:
                if mid in seen_ids: continue
                seen_ids.add(mid)
            deduped.append(m)
        react_path = self._reaction_log_path(guild_id, channel_id)
        if os.path.exists(react_path):
            try:
                with open(react_path) as f:
                    reactions_by_id: dict = json.load(f)
                for m in deduped:
                    mid = m.get("id")
                    if mid and mid in reactions_by_id:
                        m["reactions"] = reactions_by_id[mid]
            except (OSError, json.JSONDecodeError):
                pass
        return deduped

    def log_message(self, message: discord.Message):
        """Persist a message to the per-channel JSONL log so it can be
        replayed into a recreated channel after a nuke attack.
        Mirrors the same logic in main.py so all three bots capture messages
        independently — whichever bot is online at the time will log it."""
        if message.guild is None: return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply): return
        has_content     = bool(message.content)
        has_attachments = bool(message.attachments)
        has_stickers    = bool(message.stickers)
        has_embeds      = bool(message.embeds)
        if not has_content and not has_attachments and not has_stickers and not has_embeds: return

        embed_urls: list = []
        for embed in message.embeds:
            url = embed.url or (embed.image.url if embed.image else None)
            if url and url not in (message.content or ""):
                embed_urls.append(url)

        reply_to = None
        if message.type == discord.MessageType.reply and message.reference:
            ref = message.reference.resolved
            if isinstance(ref, discord.Message):
                snippet = (ref.content[:100] if ref.content
                           else ("[sticker]" if ref.stickers
                                 else ("[attachment]" if ref.attachments else "[embed]")))
                reply_to = {"author": ref.author.display_name, "content": snippet}

        entry = {
            "id":           str(message.id),
            "author_name":  message.author.display_name,
            "author_avatar": str(message.author.display_avatar.url),
            "content":      message.content[:2000],
            "attachments":  [a.url for a in message.attachments],
            "stickers":     [s.name for s in message.stickers],
            "embed_urls":   embed_urls,
            "reply_to":     reply_to,
            "ts":           message.created_at.isoformat(),
        }
        try:
            with open(self._msg_log_path(message.guild.id, message.channel.id), "a") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            logger.warning(f"[BACKUP-1] Could not append message backup: {e}")

    def _reaction_log_path(self, guild_id: int, channel_id: int) -> str:
        d = os.path.join("data", "reactions", str(guild_id))
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{channel_id}.json")

    def log_reaction(self, guild_id: int, channel_id: int, message_id: int, emoji_str: str) -> None:
        """Record that emoji_str was used on message_id.  Idempotent."""
        path = self._reaction_log_path(guild_id, channel_id)
        try:
            data: dict = {}
            if os.path.exists(path):
                with open(path) as f:
                    data = json.load(f)
            mid = str(message_id)
            bucket: list = data.setdefault(mid, [])
            if emoji_str not in bucket:
                bucket.append(emoji_str)
                with open(path, 'w') as f:
                    json.dump(data, f)
        except OSError as e:
            logger.warning(f"[BACKUP-1] Could not update reaction log: {e}")

    def _move_msg_log(self, guild_id: int, old_id: int, new_id: int):
        old = self._msg_log_path(guild_id, old_id)
        if os.path.exists(old):
            try: os.replace(old, self._msg_log_path(guild_id, new_id))
            except OSError: pass

    async def _bulk_set_positions(self, guild: discord.Guild, entries: list, reason: str):
        """Atomically reorder every category/channel we just recreated in a
        SINGLE request instead of one `.edit(position=...)` call per channel.

        The old approach (sequential per-channel edits, interleaved with
        creation calls for other channels) is what caused restored servers to
        keep coming back mis-aligned: every individual position edit makes
        Discord re-number ALL sibling channels server-side, so a position
        computed from the ORIGINAL snapshot could already be stale by the
        time its `.edit()` call landed, if any sibling was created/edited in
        between. A single bulk PATCH (Discord's "Modify Guild Channel
        Positions" endpoint) applies every position in one atomic operation,
        so there is no window for drift.

        `entries` is a list of (channel_id, position, parent_id_or_None).
        """
        if not entries:
            return
        payload = []
        for cid, pos, parent_id in entries:
            item = {"id": str(cid), "position": pos}
            if parent_id is not None:
                item["parent_id"] = str(parent_id)
            payload.append(item)
        try:
            route = discord.http.Route("PATCH", "/guilds/{guild_id}/channels", guild_id=guild.id)
            await guild._state.http.request(route, json=payload, reason=reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"[BACKUP-1] Bulk position restore failed: {e}")

    async def restore_channels(self, guild: discord.Guild, channel_ids: list, reason: str,
                                apply_overwrites: bool = True) -> dict:
        """Recreate deleted categories/channels.

        apply_overwrites=False recreates STRUCTURE ONLY (name/type/position,
        no permission overwrites) and flags each record `perm_pending` so
        Backup Bot #2 can apply the real overwrites once it has recreated the
        roles they reference — role recreation and permission-overwrite
        restoration are Backup Bot #2's exclusive responsibility.
        """
        lock = self._restore_locks[guild.id]
        async with lock:
            # Re-read backup from disk (locked) so we get the latest data
            # written by main.py / support_bot_2.py, and never act on a
            # stale in-memory copy of THIS guild's bucket.
            self._read_fresh()
            bucket = self._guild_bucket(guild.id)
            records = {int(cid): rec for cid, rec in bucket["channels"].items() if int(cid) in channel_ids}
            records = {cid: rec for cid, rec in records.items() if guild.get_channel(cid) is None}
            if not records:
                return {"restored": [], "messages": 0, "failed": []}
            summary = {"restored": [], "messages": 0, "failed": []}
            id_map: dict = {}
            position_entries: list = []  # (channel_id, position, parent_id) for the final bulk reorder
            # ── Step 1: Recreate categories (sorted by original position) ──────
            for rec in sorted([r for r in records.values() if r["type"] == discord.ChannelType.category.value], key=lambda r: r.get("position",0)):
                new_cat = await self._create_from_record(guild, rec, id_map, reason, apply_overwrites)
                if new_cat:
                    id_map[rec["id"]] = new_cat
                    summary["restored"].append(new_cat.name)
                    self.cache_channel(new_cat)
                    self._mark_channel_restored(guild.id, rec["id"], new_cat.id, perm_pending=not apply_overwrites)
                    if rec.get("position") is not None:
                        position_entries.append((new_cat.id, rec["position"], None))
                else:
                    summary["failed"].append(rec["name"])
            # ── Step 2: Recreate channels inside their correct categories ─────
            # Discord's channel `position` field is relative *within* a category,
            # not absolute across the server.  Grouping channels by category_id
            # and iterating in category-position order preserves the exact layout.
            non_cat_recs = [r for r in records.values() if r["type"] != discord.ChannelType.category.value]
            by_cat: dict = defaultdict(list)
            for r in non_cat_recs:
                by_cat[r.get("category_id")].append(r)
            # Build a position map for every category: restored ones + surviving ones.
            cat_pos: dict = {r["id"]: r.get("position", 0) for r in records.values()
                             if r["type"] == discord.ChannelType.category.value}
            for ex_cat in guild.categories:
                cat_pos.setdefault(ex_cat.id, ex_cat.position)
            # None (uncategorized) sorts before any category.
            ordered_cat_ids = sorted(by_cat.keys(),
                                     key=lambda cid: cat_pos.get(cid, 0) if cid is not None else -1)
            for cat_id in ordered_cat_ids:
                new_parent = id_map.get(cat_id)
                # Also resolve categories restored in a previous call whose
                # Discord ID changed — _resolve_channel follows restored_as.
                if new_parent is None and cat_id is not None:
                    new_parent = self._resolve_channel(guild, cat_id)
                new_parent_id = new_parent.id if new_parent else cat_id
                for rec in sorted(by_cat[cat_id], key=lambda r: r.get("position", 0)):
                    new_ch = await self._create_from_record(guild, rec, id_map, reason, apply_overwrites)
                    if new_ch is None: summary["failed"].append(rec["name"]); continue
                    id_map[rec["id"]] = new_ch; summary["restored"].append(new_ch.name)
                    self.cache_channel(new_ch)
                    self._mark_channel_restored(guild.id, rec["id"], new_ch.id, perm_pending=not apply_overwrites)
                    if rec.get("position") is not None:
                        position_entries.append((new_ch.id, rec["position"], new_parent_id if rec.get("category_id") else None))
                    msgs = self.read_messages(guild.id, rec["id"])
                    if msgs and isinstance(new_ch, discord.TextChannel):
                        replayed = await self._replay_messages(new_ch, msgs)
                        summary["messages"] += replayed
                        self._move_msg_log(guild.id, rec["id"], new_ch.id)
            # ── Step 3: Apply every recorded position in ONE atomic bulk call ──
            # (see _bulk_set_positions for why this replaces per-channel edits)
            await self._bulk_set_positions(guild, position_entries, reason)
            if not apply_overwrites and summary["restored"]:
                self.set_pending_permission_restore(guild.id, True)
            return summary

    async def full_recover(self, guild: discord.Guild, reason: str) -> dict:
        # NOTE: unused — /recovery now calls restore_channels(apply_overwrites=False)
        # directly and hands roles/permissions off to Backup Bot #2. Kept for reference.
        role_ids = self.get_deleted_role_ids(guild.id)
        role_summary = await self.restore_roles(guild, role_ids, reason) if role_ids else {"restored": [], "failed": []}
        channel_ids = self.get_deleted_channel_ids(guild.id)
        channel_summary = await self.restore_channels(guild, channel_ids, reason) if channel_ids else {"restored": [], "messages": 0, "failed": []}
        return {"roles": role_summary, "channels": channel_summary}

    async def _create_from_record(self, guild, rec, id_map, reason, apply_overwrites: bool = True):
        overwrites = {}
        if apply_overwrites:
            for tid, ow in rec.get("overwrites", {}).items():
                target = self._resolve_role(guild, int(tid)) if ow["kind"] == "role" else guild.get_member(int(tid))
                if target:
                    overwrites[target] = discord.PermissionOverwrite.from_pair(
                        discord.Permissions(ow["allow"]), discord.Permissions(ow["deny"]))
        old_cat_id = rec.get("category_id")
        # id_map covers categories restored in THIS call; _resolve_channel
        # also follows the 'restored_as' pointer for categories restored in
        # a previous call (e.g. per-channel auto-restore via _restore_and_report).
        category = id_map.get(old_cat_id) or (self._resolve_channel(guild, old_cat_id) if old_cat_id else None)
        ow_arg = overwrites or discord.utils.MISSING
        try:
            ct = rec["type"]
            if ct == discord.ChannelType.category.value:
                return await guild.create_category(rec["name"], overwrites=ow_arg, reason=reason)
            if ct == discord.ChannelType.voice.value:
                return await guild.create_voice_channel(rec["name"], category=category, overwrites=ow_arg,
                    bitrate=min(rec.get("bitrate",64000), guild.bitrate_limit), user_limit=rec.get("user_limit",0), reason=reason)
            if ct == discord.ChannelType.stage_voice.value:
                return await guild.create_stage_channel(rec["name"], category=category, overwrites=ow_arg,
                    bitrate=min(rec.get("bitrate",64000), guild.bitrate_limit), user_limit=rec.get("user_limit",0), reason=reason)
            if ct == discord.ChannelType.forum.value:
                return await guild.create_forum(rec["name"], category=category, overwrites=ow_arg,
                    topic=rec.get("topic") or discord.utils.MISSING, nsfw=rec.get("nsfw",False),
                    slowmode_delay=rec.get("slowmode_delay",0), reason=reason)
            return await guild.create_text_channel(rec["name"], category=category, overwrites=ow_arg,
                topic=rec.get("topic") or discord.utils.MISSING, nsfw=rec.get("nsfw",False),
                slowmode_delay=rec.get("slowmode_delay",0), news=rec.get("is_news",False), reason=reason)
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning(f"Restore failed for #{rec['name']}: {e}"); return None

    async def _replay_messages(self, channel: discord.TextChannel, msgs: list) -> int:
        replayed = 0
        try: wh = await channel.create_webhook(name="Jarvis Restore (Backup)", reason="Jarvis: message replay")
        except (discord.Forbidden, discord.HTTPException): return 0
        try:
            for msg in msgs:
                parts: list = []

                reply_to = msg.get("reply_to")
                if reply_to:
                    parts.append(f"> **{reply_to['author']}**: {reply_to['content']}")

                if msg.get("content"):
                    parts.append(msg["content"])

                attachments = msg.get("attachments") or []
                if attachments:
                    parts.append(" ".join(attachments))

                embed_urls = msg.get("embed_urls") or []
                if embed_urls:
                    parts.append(" ".join(embed_urls))

                stickers = msg.get("stickers") or []
                if stickers:
                    parts.append(" ".join(f"[sticker: {s}]" for s in stickers))

                content = "\n".join(parts)[:2000]
                if not content: continue
                try:
                    sent = await wh.send(content=content,
                                         username=(msg.get("author_name") or "Unknown")[:80],
                                         avatar_url=msg.get("author_avatar") or None,
                                         wait=True)
                    replayed += 1
                    for emoji_str in (msg.get("reactions") or []):
                        try:
                            await sent.add_reaction(emoji_str)
                            await asyncio.sleep(0.3)
                        except (discord.HTTPException, discord.Forbidden, discord.NotFound):
                            pass
                except (discord.HTTPException, discord.Forbidden): pass
                await asyncio.sleep(_RESTORE_MSG_DELAY)
        finally:
            try: await wh.delete()
            except (discord.HTTPException, discord.Forbidden): pass
        return replayed


# ─────────────────────────────────────────────────────────────────────────────
# Security constants
# ─────────────────────────────────────────────────────────────────────────────

RAID_ACTIONS = {
    discord.AuditLogAction.channel_delete,
    # channel_create intentionally excluded: Jarvis bots create channels
    # during restoration; treating this as a raid action caused the bots to
    # ban each other every time they tried to recover from an attack.
    discord.AuditLogAction.guild_update,
    discord.AuditLogAction.role_delete,
    discord.AuditLogAction.webhook_create,
}

NAME_IMPERSONATION_THRESHOLD = 0.72
DANGEROUS_PERMS = ("administrator","manage_guild","manage_roles","manage_channels",
                   "manage_webhooks","ban_members","kick_members")

NUKE_INCIDENT_WINDOW = 20
TRIGGER_LOOKBACK     = 8
TRIGGER_KEYWORDS     = ("nuke","raid","destroy","wipe","delete all","purge server","!nuke",".nuke")

MASS_BAN_THRESHOLD = 3
MASS_BAN_WINDOW    = 10.0

_RECOVERY_DM = (
    "**Server Recovery Notice**\n\nYou were automatically banned during a malicious bot attack on **{server}**. "
    "The issue has been resolved and your ban has been removed.\n\n"
    "You can rejoin the server using the invitation below:\n{invite}\n\nWe look forward to seeing you back!"
)

SELF_DEFENSE_OWNER_ALERT = (
    "**Security Alert**\n\nA bot attempted to remove the Administrator permission from the backup security bot.\n\n"
    "The Administrator permission has been automatically restored.\n\n"
    "The offending bot has been kicked."
)


def _bot_risk_analysis(bot_member: discord.Member, guild: discord.Guild) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc)
    age_days = (now - bot_member.created_at).days
    perms = bot_member.guild_permissions
    dangerous = [p.replace("_"," ") for p in DANGEROUS_PERMS if getattr(perms, p, False)]
    ref_names = {guild.me.name.lower(), guild.me.display_name.lower()}
    for m in guild.members:
        if m.bot and ("secur" in m.name.lower() or "secur" in m.display_name.lower()):
            ref_names.add(m.name.lower()); ref_names.add(m.display_name.lower())
    candidate  = bot_member.name.lower()
    best_ratio = max((difflib.SequenceMatcher(None, candidate, ref).ratio() for ref in ref_names), default=0.0)
    impersonation = best_ratio >= NAME_IMPERSONATION_THRESHOLD and candidate not in (guild.me.name.lower(),)
    flags = []
    if impersonation: flags.append(f"Name closely mimics a security bot ({best_ratio*100:.0f}% similar)")
    if age_days < 3:  flags.append(f"Very new account ({age_days} day(s) old)")
    elif age_days < 14: flags.append(f"Recently created ({age_days} days old)")
    if not bot_member.avatar: flags.append("No custom avatar")
    if dangerous: flags.append(f"High-risk permission(s): {', '.join(dangerous)}")
    risk = "CRITICAL" if impersonation else ("HIGH" if len(flags) >= 2 else ("MEDIUM" if flags else "LOW"))
    return {"risk": risk, "flags": flags, "impersonation": impersonation, "account_age_days": age_days, "dangerous_perms": dangerous}


# ── Trusted bots & authorized-invite detection ─────────────────────────────
# Comma-separated Discord user/bot IDs that should NEVER be risk-analyzed or
# kicked by this bot. Set this env var (same value) on ALL THREE bot services
# to each of the three Jarvis bots' own bot user IDs, so they always
# recognize and never flag each other — no matter how "new" any of them look
# to Discord's account-age/avatar heuristics.
TRUSTED_BOT_IDS = {int(x) for x in os.environ.get("TRUSTED_BOT_IDS", "").split(",") if x.strip().isdigit()}

# ── NukeCommandShield: symbol-prefixed nuker commands ───────────────────────
# These symbol-prefixed "commands" (e.g. "!!!nuke", "-->wipe", ";;;;raid",
# "###ban") are ultimately triggered by a human. ANY member — including
# admins/the server owner, with no rank-based exception — who sends a
# message starting with one-or-more of these symbols immediately followed by
# a word is treated as attempting an unauthorized nuker-style command and is
# immediately banned. The only exception is a verified/trusted bot
# (TRUSTED_BOT_IDS): its own messages are never flagged, and since we never
# try to trace who is "driving" it, whoever is legitimately using that
# trusted bot is never touched either.
NUKE_PREFIX_SYMBOLS = "~`!@#$%^&*()_+=-\\|]}[{/.'\":;?><,"
_NUKE_PREFIX_CLASS = "".join(re.escape(c) for c in dict.fromkeys(NUKE_PREFIX_SYMBOLS))
NUKE_PREFIX_RE = re.compile(rf"^[{_NUKE_PREFIX_CLASS}]+[A-Za-z]")


def _matched_nuke_prefix(content: str):
    """Return the matched symbol prefix if `content` looks like a disguised
    nuker command (1+ flagged symbols immediately followed by a word, right
    at the start of the message), else None."""
    stripped = (content or "").lstrip()
    if not stripped:
        return None
    match = NUKE_PREFIX_RE.match(stripped)
    if not match:
        return None
    prefix = match.group(0)[:-1]
    return prefix or None


def _is_nuke_shield_exempt(author: discord.abc.User, bot_user_id: int) -> bool:
    """True if `author` should never be symbol-flagged by NukeCommandShield,
    no matter how many times or which of the flagged symbols they use:
    this bot itself, any of the three trusted Jarvis bots (TRUSTED_BOT_IDS),
    or any bot carrying Discord's official "Verified Bot" badge."""
    if author.id == bot_user_id or author.id in TRUSTED_BOT_IDS:
        return True
    if getattr(author, "bot", False):
        flags = getattr(author, "public_flags", None)
        if flags is not None and getattr(flags, "verified_bot", False):
            return True
    return False


async def _handle_nuke_prefix_command(message: discord.Message, prefix: str):
    guild = message.guild
    author = message.author
    try:
        await message.delete()
    except (discord.Forbidden, discord.HTTPException):
        pass
    try:
        await author.ban(delete_message_seconds=0,
                         reason=f"Jarvis Backup-1 NukeCommandShield: unauthorized nuker-style command (`{prefix}`)")
        outcome = "banned"
    except (discord.Forbidden, discord.HTTPException) as e:
        outcome = f"message removed only — ban failed ({e})"
    await _log(
        guild, "[BACKUP-1] 🚨 NukeCommandShield: Suspicious Prefix Command", author,
        f"Removed in {message.channel.mention} — message started with `{prefix}` immediately followed by a "
        f"word (matches disguised nuker command syntax).\n**Result:** {outcome}",
        discord.Color.dark_red(),
    )

async def _get_bot_add_executor(guild: discord.Guild, bot_member: discord.Member):
    """Look up who actually authorized this bot's OAuth invite via the audit
    log. Returns the inviting Member, or None if it can't be determined.

    Uses fetch_member() as a fallback when the member is not in the local
    cache (which happens frequently because chunk_guilds_at_startup=False).
    Without this fallback, cache misses silently return None and the executor
    check becomes non-deterministic across servers.
    """
    try:
        for _ in range(3):
            async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.bot_add):
                if entry.target and entry.target.id == bot_member.id:
                    age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                    if age <= 30 and entry.user:
                        member = guild.get_member(entry.user.id)
                        if member is None:
                            try:
                                member = await guild.fetch_member(entry.user.id)
                            except (discord.NotFound, discord.HTTPException):
                                member = None
                        return member
            await asyncio.sleep(1.0)
    except discord.Forbidden:
        return None
    return None

def _is_authorized_inviter(executor) -> bool:
    """True if `executor` is the server owner or otherwise holds the
    permission (Manage Server) Discord itself requires to generate a
    bot-invite link in the first place."""
    if executor is None:
        return False
    guild = executor.guild
    if executor.id == guild.owner_id:
        return True
    perms = executor.guild_permissions
    return perms.administrator or perms.manage_guild


def _describe_entry(entry: discord.AuditLogEntry) -> str:
    target_name = ""
    if entry.target:
        target_name = getattr(entry.target,"name",None) or getattr(entry.target,"id","unknown")
    if entry.action == discord.AuditLogAction.channel_delete: return f"deleted channel **#{target_name}**"
    if entry.action == discord.AuditLogAction.channel_create: return f"created channel **#{target_name}**"
    if entry.action == discord.AuditLogAction.role_delete:    return f"deleted role **{target_name}**"
    if entry.action == discord.AuditLogAction.webhook_create: return f"created webhook **{target_name}**"
    if entry.action == discord.AuditLogAction.guild_update and entry.changes:
        bef = entry.changes.before; aft = entry.changes.after
        old_name = getattr(bef,"name",None); new_name = getattr(aft,"name",None)
        if old_name != new_name and old_name: return f"server renamed **{old_name}** → **{new_name}**"
        return "modified server settings"
    return f"performed action: {entry.action}"


# ─────────────────────────────────────────────────────────────────────────────
# Bot client
# ─────────────────────────────────────────────────────────────────────────────

intents = discord.Intents(
    guilds=True, members=True, bans=True, voice_states=True,
    guild_messages=True, message_content=True, guild_scheduled_events=False,
    moderation=True,
)
bot = commands.Bot(command_prefix="!jarvis-backup1 ", intents=intents,
                   help_command=None, chunk_guilds_at_startup=False)

# Shared state
_punishing:  set = set()   # (guild_id, member_id)
_handling_sd: set = set()  # guild_id  (SelfDefense)
_handling_mb: dict = defaultdict(set)   # guild_id -> set of bot_ids (MassBanShield)
_ban_log:    dict = defaultdict(lambda: defaultdict(list))
_recent_bot_msgs: dict = defaultdict(lambda: deque(maxlen=200))  # guild_id -> deque
_incidents:  dict = {}    # guild_id -> {actors, channels, timer}
_punished_actors: set = set()

store: BackupStore | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Events
# ─────────────────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    logger.info(f"[BACKUP-1] Online as {bot.user} (ID: {bot.user.id})")
    for guild in bot.guilds:
        if store: store.cache_guild(guild)
    try:
        await bot.tree.sync()
        logger.info("[BACKUP-1] Slash commands synced.")
    except discord.HTTPException as e:
        logger.warning(f"[BACKUP-1] Slash command sync failed: {e}")
    logger.info("[BACKUP-1] Guild cache primed. Ready.")


# ─────────────────────────────────────────────────────────────────────────────
# /recovery — the ONLY way channel/category recovery ever runs
# ─────────────────────────────────────────────────────────────────────────────

@bot.tree.command(name="recovery", description="Manually re-run channel/category recovery (auto-recovery already runs after every detected nuke)")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def recovery(interaction: discord.Interaction):
    # Structure recovery already runs automatically the instant a channel
    # deletion is detected and the attacker is banned (see
    # _restore_and_report / _close_incident above) — this command exists as
    # a manual backfill for anything that wasn't caught automatically (e.g.
    # a deletion that happened while this bot was offline).
    await interaction.response.defer(thinking=True)
    guild = interaction.guild
    if store is None:
        await interaction.followup.send("Backup store not ready yet — try again in a moment.")
        return
    channel_ids = store.get_deleted_channel_ids(guild.id)
    if not channel_ids:
        await interaction.followup.send(embed=discord.Embed(
            title="✅ Nothing to Recover",
            description="No deleted categories/channels found in this server's backup — auto-recovery already handles new deletions as they happen.",
            color=discord.Color.green()))
        return
    # Structure only (apply_overwrites=False): names/types/order come back
    # immediately; permission overwrites are Backup Bot #2's job and are
    # applied once it recreates the roles they point to (it picks this up
    # automatically via the pending_permission_restore flag this call sets).
    summary = await store.restore_channels(
        guild, channel_ids, reason=f"Jarvis Backup-1: /recovery by {interaction.user}",
        apply_overwrites=False)
    embed = discord.Embed(
        title="🛠️ Channel/Category Recovery Complete",
        description=("Recreated from backup. Roles and permission overwrites will be "
                      "reapplied automatically by Backup Bot #2 in a moment." if summary["restored"] else
                      "Nothing could be recreated."),
        color=discord.Color.green() if summary["restored"] else discord.Color.orange())
    embed.add_field(name="Channels/Categories Restored", value=str(len(summary["restored"])) +
                    (f"\n{', '.join(summary['restored'][:20])}" if summary["restored"] else ""), inline=False)
    embed.add_field(name="Messages Replayed", value=str(summary["messages"]), inline=True)
    if summary["failed"]:
        embed.add_field(name="Failed", value=", ".join(summary["failed"][:20]), inline=False)
    await interaction.followup.send(embed=embed)
    await _log(guild, "[BACKUP-1] /recovery Run", interaction.user,
               f"Restored {len(summary['restored'])} channel(s)/categor(y/ies), replayed {summary['messages']} message(s)" +
               (f", failed: {', '.join(summary['failed'])}" if summary["failed"] else ""),
               discord.Color.green())

@bot.event
async def on_disconnect():
    logger.warning("[BACKUP-1] Disconnected from Discord.")

@bot.event
async def on_resumed():
    logger.info("[BACKUP-1] Connection resumed.")

@bot.event
async def on_guild_join(guild: discord.Guild):
    if store: store.cache_guild(guild)

@bot.event
async def on_guild_channel_create(channel: discord.abc.GuildChannel):
    if store: store.cache_channel(channel)

@bot.event
async def on_guild_channel_update(before, after: discord.abc.GuildChannel):
    if store: store.cache_channel(after)

@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    if store: store.mark_deleted(channel.guild.id, channel.id)
    _invalidate_log_cache(channel.guild.id)
    # Proactively poll the audit log right now, before Discord's
    # on_audit_log_entry_create fires (it can lag 1–5 s). This ensures we ban
    # the attacker after the VERY FIRST channel deletion, not after several.
    asyncio.create_task(_proactive_nuke_check(channel))


# Audit-log polling backoff for the fastest realistically achievable
# detection: we can't intercept the DELETE call before Discord processes it
# (no Discord bot can — the gateway/audit-log are our only signal, and both
# only exist AFTER the deletion has already happened), so a literal
# "0.0001s, before it happens" ban is not physically possible. What IS
# possible — and what this does — is react to the gateway delete event with
# zero added delay and hammer the audit log immediately and repeatedly until
# the entry appears (Discord's audit log usually lags the gateway event by a
# few hundred ms), banning the instant it's visible instead of waiting on a
# single fixed sleep like the previous 0.5s implementation did.
_NUKE_POLL_BACKOFF = (0, 0.05, 0.1, 0.15, 0.25, 0.4, 0.6, 1.0, 1.5, 2.0)


async def _proactive_nuke_check(channel: discord.abc.GuildChannel):
    """Poll the audit log starting immediately (no artificial delay) so we
    ban the nuker bot the instant Discord's audit log makes the deletion
    visible to us — the fastest detection achievable without Discord itself
    exposing a pre-deletion hook."""
    guild = channel.guild
    for delay in _NUKE_POLL_BACKOFF:
        if delay:
            await asyncio.sleep(delay)
        try:
            async for entry in guild.audit_logs(
                    limit=5, action=discord.AuditLogAction.channel_delete):
                age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                if age > 8:
                    break
                perp = entry.user
                if not perp or not perp.bot:
                    continue
                if perp.id == bot.user.id or perp.id in TRUSTED_BOT_IDS:
                    continue
                member = guild.get_member(perp.id)
                if member is None:
                    continue
                desc = f"deleted channel **#{channel.name}**"
                asyncio.create_task(_handle_channel_nuke(guild, member, channel.id, desc))
                return
        except discord.Forbidden:
            return

@bot.event
async def on_guild_role_create(role: discord.Role):
    if store: store.cache_role(role)

@bot.event
async def on_guild_role_delete(role: discord.Role):
    if store: store.mark_role_deleted(role.guild.id, role.id)
    asyncio.create_task(_proactive_role_nuke_check(role))


async def _proactive_role_nuke_check(role: discord.Role):
    """Poll the audit log starting immediately — same zero-delay, tight-retry
    strategy as _proactive_nuke_check — so role nukes are stopped the instant
    the audit log reveals them, not after a fixed sleep."""
    guild = role.guild
    for delay in _NUKE_POLL_BACKOFF:
        if delay:
            await asyncio.sleep(delay)
        try:
            async for entry in guild.audit_logs(
                    limit=5, action=discord.AuditLogAction.role_delete):
                age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                if age > 8:
                    break
                perp = entry.user
                if not perp or not perp.bot:
                    continue
                if perp.id == bot.user.id or perp.id in TRUSTED_BOT_IDS:
                    continue
                member = guild.get_member(perp.id)
                if member is None:
                    continue
                desc = f"deleted role **{role.name}**"
                asyncio.create_task(_handle_role_nuke(guild, member, role.id, desc))
                return
        except discord.Forbidden:
            return


@bot.event
async def on_guild_update(before, after: discord.Guild):
    if store:
        bucket = store._guild_bucket(after.id)
        bucket["settings"]["name"] = after.name


# ── Audit log: main security response ─────────────────────────────────────

@bot.event
async def on_audit_log_entry_create(entry: discord.AuditLogEntry):
    if entry.action not in RAID_ACTIONS: return
    perp = entry.user
    if not perp or not perp.bot or perp.id == bot.user.id: return
    # Never treat the other Jarvis security bots as threats — they perform
    # legitimate actions (channel creation, webhook creation) during recovery
    # that would otherwise trigger punishment and cause cross-bot banning.
    if perp.id in TRUSTED_BOT_IDS: return
    guild  = entry.guild
    member = guild.get_member(perp.id)
    if member is None: return
    desc = _describe_entry(entry)

    if entry.action == discord.AuditLogAction.channel_delete and entry.target:
        asyncio.create_task(_handle_channel_nuke(guild, member, entry.target.id, desc))
        return

    if entry.action == discord.AuditLogAction.role_delete and entry.target:
        asyncio.create_task(_handle_role_nuke(guild, member, entry.target.id, desc))
        return

    restore_name = None
    if entry.action == discord.AuditLogAction.guild_update and entry.changes:
        old_name = getattr(entry.changes.before, "name", None)
        if old_name: restore_name = old_name

    asyncio.create_task(_punish_bad_actor(guild, member, desc, restore_guild_name=restore_name))


async def _handle_channel_nuke(guild: discord.Guild, member: discord.Member, channel_id: int, action_desc: str):
    # Hard safety net: never punish a trusted Jarvis bot, regardless of
    # how this function was reached.
    if member.id in TRUSTED_BOT_IDS: return
    key = (guild.id, member.id)
    already = key in _punishing
    if not already: _punishing.add(key)
    # Track EVERY deleted channel in the incident immediately — even when
    # this attacker was already banned — so _close_incident's safety-net
    # restore covers all channels nuked in this attack, not just the first.
    incident = _incidents.setdefault(guild.id, {"actors": set(), "channels": set(), "timer": None})
    incident["channels"].add(channel_id)
    try:
        if not already:
            manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]

            async def _ban_retry():
                for _ in range(3):
                    try:
                        await guild.ban(member, delete_message_seconds=0, reason=f"Jarvis Backup-1 Anti-Nuke: {action_desc}")
                        return True
                    except discord.Forbidden: raise
                    except discord.HTTPException: await asyncio.sleep(0.25)
                return False

            coros = [_ban_retry()]
            if manageable:
                coros.append(member.remove_roles(*manageable, reason="Jarvis Backup-1 Anti-Nuke: immediate strip"))
            outcomes = await asyncio.gather(*coros, return_exceptions=True)
            ban_ok = outcomes[0]
            if isinstance(ban_ok, discord.Forbidden):
                result, color = "could NOT be banned (check permissions)", discord.Color.dark_red()
            elif isinstance(ban_ok, Exception):
                result, color = "could NOT be banned (error)", discord.Color.dark_red()
            else:
                result, color = "banned instantly", discord.Color.red()

            await _log(guild, "🚨 [BACKUP-1] Channel-Deletion Nuke Detected", member,
                       f"Bot **{member.name}** (`{member.id}`) was **{result}** — {action_desc}", color)
            owner = guild.owner
            if owner:
                alert = discord.Embed(title="🚨 [Backup Bot #1] Channel Deletion Blocked",
                                      description=f"A bot deleted a channel in **{guild.name}**. The bot has been **{result}**.",
                                      color=color)
                alert.add_field(name="Bot", value=f"{member.name} (`{member.id}`)", inline=False)
                alert.add_field(name="Deleted channel", value=action_desc, inline=False)
                try: await owner.send(embed=alert)
                except discord.Forbidden: pass

            # Widen incident for coordinated attack detection
            incident["actors"].add(member.id)
            trigger_id = _find_trigger_bot(guild.id, member.id)
            if trigger_id and trigger_id not in incident["actors"]:
                incident["actors"].add(trigger_id)
                asyncio.create_task(_ban_accomplice(guild, trigger_id, "suspected coordinated-nuke trigger bot"))
            if incident["timer"]: incident["timer"].cancel()
            incident["timer"] = asyncio.create_task(_close_incident(guild))
        # Structure recovery is automatic and immediate — Backup Bot #1 is
        # the ONLY bot that ever recreates channels/categories, and it does
        # so right after banning, with no admin action required. This is
        # structure-only (apply_overwrites=False); Backup Bot #2 picks up the
        # pending_permission_restore flag afterward to recreate roles and
        # reapply overwrites automatically. /recovery still exists as a
        # manual re-run/backfill for anything this misses.
        asyncio.create_task(_restore_and_report(guild, channel_id))
    finally:
        if not already: _punishing.discard(key)


async def _handle_role_nuke(guild: discord.Guild, member: discord.Member, role_id: int, action_desc: str):
    if member.id in TRUSTED_BOT_IDS: return
    key = (guild.id, member.id)
    already = key in _punishing
    if not already: _punishing.add(key)
    try:
        if not already:
            manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]

            async def _ban_retry():
                for _ in range(3):
                    try:
                        await guild.ban(member, delete_message_seconds=0, reason=f"Jarvis Backup-1 Anti-Nuke: {action_desc}")
                        return True
                    except discord.Forbidden: raise
                    except discord.HTTPException: await asyncio.sleep(0.25)
                return False

            coros = [_ban_retry()]
            if manageable:
                coros.append(member.remove_roles(*manageable, reason="Jarvis Backup-1 Anti-Nuke: immediate strip"))
            outcomes = await asyncio.gather(*coros, return_exceptions=True)
            ban_ok = outcomes[0]
            if isinstance(ban_ok, discord.Forbidden):
                result, color = "could NOT be banned (check permissions)", discord.Color.dark_red()
            elif isinstance(ban_ok, Exception):
                result, color = "could NOT be banned (error)", discord.Color.dark_red()
            else:
                result, color = "banned instantly", discord.Color.red()

            await _log(guild, "🚨 [BACKUP-1] Role-Deletion Nuke Detected", member,
                       f"Bot **{member.name}** (`{member.id}`) was **{result}** — {action_desc}", color)
            owner = guild.owner
            if owner:
                alert = discord.Embed(title="🚨 [Backup Bot #1] Role Deletion Blocked",
                                      description=f"A bot deleted a role in **{guild.name}**. The bot has been **{result}**.",
                                      color=color)
                alert.add_field(name="Bot", value=f"{member.name} (`{member.id}`)", inline=False)
                alert.add_field(name="Deleted role", value=action_desc, inline=False)
                try: await owner.send(embed=alert)
                except discord.Forbidden: pass
        # Role recreation is Backup Bot #2's exclusive job — Bot #1 never
        # recreates roles itself — but the trigger is automatic: flag this
        # guild so Bot #2's watcher picks it up and recreates the role within
        # a few seconds, with no admin action required.
        if store is not None:
            store.set_pending_permission_restore(guild.id, True)
    finally:
        if not already: _punishing.discard(key)


async def _punish_bad_actor(guild: discord.Guild, member: discord.Member, action_desc: str, restore_guild_name=None):
    # Hard safety net: never punish a trusted Jarvis bot.
    if member.id in TRUSTED_BOT_IDS: return
    key = (guild.id, member.id)
    already = key in _punishing
    if not already: _punishing.add(key)
    try:
        if not already:
            manageable = [r for r in member.roles if r != guild.default_role and r.is_assignable()]
            coros = [member.ban(delete_message_days=0, reason=f"Jarvis Backup-1 Anti-Raid: {action_desc}")]
            if manageable:
                coros.append(member.remove_roles(*manageable, reason="Jarvis Backup-1: immediate strip"))
            outcomes = await asyncio.gather(*coros, return_exceptions=True)
            ban_ok = outcomes[0]
            if isinstance(ban_ok, discord.Forbidden):
                try: await member.kick(reason=f"Jarvis Backup-1 Anti-Raid: {action_desc}"); result, color = "kicked", discord.Color.orange()
                except discord.Forbidden: result, color = "could not punish (check permissions)", discord.Color.dark_gray()
            elif isinstance(ban_ok, Exception):
                result, color = "could not punish (error)", discord.Color.dark_gray()
            else:
                result, color = "banned", discord.Color.red()
            await _log(guild, "[BACKUP-1] Anti-Raid Action", member,
                       f"Bot **{member.name}** (`{member.id}`) **{result}** — {action_desc}", color)
        if restore_guild_name:
            asyncio.create_task(_restore_guild_name(guild, restore_guild_name))
    finally:
        if not already: _punishing.discard(key)


async def _restore_guild_name(guild: discord.Guild, old_name: str):
    try:
        await guild.edit(name=old_name, reason="Jarvis Backup-1 Anti-Raid: reverting server rename")
        await _log(guild, "[BACKUP-1] Server Name Restored", guild.me,
                   f"Reverted server name to: **{old_name}**", discord.Color.green())
    except (discord.Forbidden, discord.HTTPException) as e:
        await _log(guild, "[BACKUP-1] Server Name Restore Failed", None,
                   f"Could not revert — {e}", discord.Color.red())


# ── NukeShield helpers ─────────────────────────────────────────────────────

@bot.event
async def on_message(message: discord.Message):
    # Log every regular user message for backup/restore purposes.
    # All three bots write to the SAME data/messages/ directory, so whichever
    # bot is online at any given moment will capture the message.
    if message.guild is not None and store is not None and not message.author.bot:
        store.log_message(message)

    # NukeCommandShield: symbol-prefixed nuker commands from anyone that
    # isn't a verified/trusted bot get deleted and the author is banned.
    if message.guild is not None and not _is_nuke_shield_exempt(message.author, bot.user.id):
        prefix = _matched_nuke_prefix(message.content)
        if prefix is not None:
            await _handle_nuke_prefix_command(message, prefix)
            return

    # Track recent bot messages for nuke-trigger detection (existing logic).
    if message.guild is None or not message.author.bot or message.author.id == bot.user.id: return
    _recent_bot_msgs[message.guild.id].append((message.author.id, time.time(), message.content or ""))


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    """Log every reaction so it can be restored after a nuke.
    Uses the raw event so it fires even on uncached messages."""
    if payload.guild_id is None or store is None: return
    store.log_reaction(
        payload.guild_id,
        payload.channel_id,
        payload.message_id,
        str(payload.emoji),
    )


def _find_trigger_bot(guild_id: int, executor_id: int):
    now = time.time()
    for author_id, ts, content in reversed(_recent_bot_msgs[guild_id]):
        if now - ts > TRIGGER_LOOKBACK: break
        if author_id == executor_id: continue
        if any(kw in content.lower() for kw in TRIGGER_KEYWORDS): return author_id
    return None


async def _ban_accomplice(guild: discord.Guild, member_id: int, reason: str):
    # Never ban a trusted Jarvis bot as a "coordinated attack accomplice".
    if member_id in TRUSTED_BOT_IDS: return
    if member_id in _punished_actors: return
    _punished_actors.add(member_id)
    member = guild.get_member(member_id)
    if member is None: return
    try:
        await member.ban(delete_message_seconds=0, reason=f"Jarvis Backup-1 NukeShield: {reason}")
        await _log(guild, "[BACKUP-1] 🚨 NukeShield: Accomplice Banned", member, reason, discord.Color.dark_red())
    except discord.Forbidden:
        await _log(guild, "[BACKUP-1] NukeShield: Ban Failed", member,
                   f"Could not ban suspected accomplice {member.name}", discord.Color.dark_gray())


async def _restore_and_report(guild: discord.Guild, channel_id: int):
    """Automatically recreates ONE deleted channel/category — structure only.
    This is the only place in the whole 3-bot system that recreates channels
    automatically, and it always runs immediately after Backup Bot #1 bans
    the offender; it never runs from Jarvis or Backup Bot #2. Overwrites are
    intentionally skipped here (apply_overwrites=False) and handed off to
    Backup Bot #2 via the pending_permission_restore flag, which
    restore_channels sets automatically."""
    if store is None: return
    summary = await store.restore_channels(guild, [channel_id],
        reason="Jarvis Backup-1: auto-restoring deleted channel", apply_overwrites=False)
    if summary["restored"]:
        await _log(guild, "[BACKUP-1] Channel Auto-Restored", guild.me,
                   f"Recreated {', '.join(summary['restored'])}" +
                   (f" — replayed {summary['messages']} message(s)" if summary["messages"] else "") +
                   " — roles/permissions will be reapplied automatically by Backup Bot #2.",
                   discord.Color.green())
    elif summary["failed"]:
        await _log(guild, "[BACKUP-1] Channel Auto-Restore Failed", guild.me,
                   f"Could not recreate: {', '.join(summary['failed'])}", discord.Color.red())


async def _close_incident(guild: discord.Guild):
    # Coordinated multi-channel attacks: once the incident window closes,
    # automatically sweep and restore ANY channel from this incident that
    # _restore_and_report's per-channel call might have missed (e.g. a
    # channel deleted by a second attacker banned mid-incident).
    try: await asyncio.sleep(NUKE_INCIDENT_WINDOW)
    except asyncio.CancelledError: return
    incident = _incidents.pop(guild.id, None)
    if incident is None or store is None: return
    summary = await store.restore_channels(guild, list(incident["channels"]),
        reason="Jarvis Backup-1 NukeShield: coordinated attack auto-restore", apply_overwrites=False)
    report = discord.Embed(title="🛡️ [BACKUP-1] Coordinated Nuke Attack Neutralized",
        description=(f"**Bots banned:** {len(incident['actors'])}\n"
                     f"**Channels restored:** {len(summary['restored'])}\n"
                     f"**Messages replayed:** {summary['messages']}\n\n"
                     f"Roles/permission overwrites are being reapplied automatically by Backup Bot #2."),
        color=discord.Color.green())
    await _log(guild, "[BACKUP-1] NukeShield: Incident Closed", guild.me,
               f"Banned {len(incident['actors'])} bot(s), auto-restored {len(summary['restored'])} channel(s)",
               discord.Color.green())
    owner = guild.owner
    if owner:
        try: await owner.send(embed=report)
        except discord.Forbidden: pass


# ── MassBanShield ──────────────────────────────────────────────────────────

@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    executor = await _get_ban_executor(guild, user)
    if executor is None: return
    now = time.time()
    log = _ban_log[guild.id][executor.id]
    log.append((user, now))
    _ban_log[guild.id][executor.id] = [(u,t) for u,t in log if now-t <= MASS_BAN_WINDOW]
    log = _ban_log[guild.id][executor.id]
    if len(log) >= MASS_BAN_THRESHOLD and executor.id not in _handling_mb[guild.id]:
        _handling_mb[guild.id].add(executor.id)
        asyncio.create_task(_mass_ban_response(guild, executor, [u for u,_ in log]))


async def _get_ban_executor(guild: discord.Guild, victim: discord.User):
    try:
        async for entry in guild.audit_logs(limit=10, action=discord.AuditLogAction.member_ban):
            if entry.target and entry.target.id == victim.id:
                age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                if age > MASS_BAN_WINDOW * 2: break
                actor = guild.get_member(entry.user.id) if entry.user else None
                # Exclude self AND trusted sibling bots — all three Jarvis bots
                # legitimately ban attackers; treating a sibling's bans as a
                # mass-ban attack would cause the MassBanShield to ban it.
                if actor and actor.bot and actor.id != bot.user.id and actor.id not in TRUSTED_BOT_IDS:
                    return actor
                return None
    except discord.Forbidden: pass
    return None


async def _mass_ban_response(guild: discord.Guild, attacker: discord.Member, victims: list):
    # Hard safety net: never ban a trusted Jarvis bot as a mass-banner.
    if attacker.id in TRUSTED_BOT_IDS: return
    try:
        banned = False
        try:
            await attacker.ban(delete_message_days=0, reason=f"Jarvis Backup-1 MassBanShield: mass-ban — {len(victims)} victims in {MASS_BAN_WINDOW}s")
            banned = True
        except discord.Forbidden:
            try: await attacker.kick(reason="Jarvis Backup-1 MassBanShield: mass-ban attack")
            except discord.Forbidden: pass
        result_text = "banned" if banned else "kicked (ban failed)"
        await _log(guild, "[BACKUP-1] 🚨 Mass-Ban Attack Detected", attacker,
                   f"Attacker {result_text} — {len(victims)} victim(s) queued for recovery", discord.Color.dark_red())
        invite_url = await _create_invite(guild)
        all_log = _ban_log[guild.id].get(attacker.id, [])
        seen = {u.id for u in victims}
        for u,_ in all_log:
            if u.id not in seen: victims.append(u); seen.add(u.id)
        _ban_log[guild.id].pop(attacker.id, None)
        unban_count = dm_count = 0
        for victim in victims:
            try: await guild.unban(victim, reason="Jarvis Backup-1: reverting mass-ban"); unban_count += 1
            except (discord.Forbidden, discord.NotFound, discord.HTTPException): pass
            if invite_url:
                try: await victim.send(_RECOVERY_DM.format(server=guild.name, invite=invite_url)); dm_count += 1
                except (discord.Forbidden, discord.HTTPException): pass
            await asyncio.sleep(0.5)
        await _log(guild, "[BACKUP-1] ✅ Mass-Ban Recovery Complete", guild.me,
                   f"Unbanned {unban_count}/{len(victims)} victim(s); {dm_count} DM(s) sent", discord.Color.green())
    finally:
        _handling_mb[guild.id].discard(attacker.id)


async def _create_invite(guild: discord.Guild):
    for ch in guild.text_channels:
        try:
            inv = await ch.create_invite(max_age=86400, max_uses=0, unique=True,
                                         reason="Jarvis Backup-1 MassBanShield: recovery invite")
            return inv.url
        except (discord.Forbidden, discord.HTTPException): continue
    return None


# ── Bot-join approval ──────────────────────────────────────────────────────

@bot.event
async def on_member_join(member: discord.Member):
    if not member.bot: return
    guild = member.guild; owner = guild.owner

    if member.id in TRUSTED_BOT_IDS:
        await _log(guild, "[BACKUP-1] Trusted Bot Joined", None,
                   f"**{member.name}** (`{member.id}`) is on the trusted bot list — auto-approved, no review needed.",
                   discord.Color.green())
        return

    executor = await _get_bot_add_executor(guild, member)
    analysis = _bot_risk_analysis(member, guild)

    if _is_authorized_inviter(executor) and analysis["risk"] not in ("CRITICAL", "HIGH"):
        await _log(guild, "[BACKUP-1] Bot Added by Authorized Staff", executor,
                   f"**{member.name}** (`{member.id}`) was invited by **{executor}**, who has Manage Server "
                   f"permission in this server — auto-approved, no owner review needed.",
                   discord.Color.green())
        if owner:
            try:
                await owner.send(embed=discord.Embed(title="✅ [Backup #1] Bot Added (Authorized)",
                    description=f"**{member.name}** (`{member.id}`) joined **{guild.name}**, invited by "
                                f"**{executor}** (has Manage Server permission). No action needed.",
                    color=discord.Color.green()))
            except discord.Forbidden: pass
        return

    if analysis["risk"] == "CRITICAL":
        try: await member.kick(reason="Jarvis Backup-1: Auto-kicked — impersonation"); kicked = True
        except discord.Forbidden: kicked = False
        await _log(guild, "[BACKUP-1] Bot Auto-Kicked (Impersonation)", None,
                   f"{'Kicked' if kicked else 'FAILED to kick'} **{member.name}** — {'; '.join(analysis['flags'])}",
                   discord.Color.dark_red())
        if owner:
            try: await owner.send(embed=discord.Embed(title="🚨 [Backup #1] Impersonation Attempt Blocked",
                description=f"**{member.name}** (`{member.id}`) joined **{guild.name}** using an impersonating name.\n\n" +
                            "\n".join(f"• {f}" for f in analysis["flags"]) +
                            f"\n\n{'Kicked automatically.' if kicked else '⚠️ Backup Bot #1 could not kick it!'}",
                color=discord.Color.dark_red()))
            except discord.Forbidden: pass
        return

    if analysis["risk"] == "HIGH":
        try: await member.kick(reason="Jarvis Backup-1: Auto-kicked — high-risk bot"); kicked = True
        except discord.Forbidden: kicked = False
        await _log(guild, "[BACKUP-1] 🚨 High-Risk Bot Auto-Kicked", None,
                   f"{'Kicked' if kicked else 'FAILED to kick'} **{member.name}** — {'; '.join(analysis['flags'])}",
                   discord.Color.red())
        if owner:
            try: await owner.send(embed=discord.Embed(title="🚨 [Backup #1] High-Risk Bot Blocked",
                description=f"**{member.name}** (`{member.id}`) was flagged **HIGH RISK** in **{guild.name}**.\n\n" +
                            "\n".join(f"• {f}" for f in analysis["flags"]) +
                            f"\n\n{'Kicked automatically.' if kicked else '⚠️ Backup Bot #1 could not kick it!'}",
                color=discord.Color.red()))
            except discord.Forbidden: pass
        return

    # MEDIUM / LOW: Backup Bot #2 (Member & Bot Guardian) is assigned to handle
    # approval votes for these risk levels. Backup Bot #1's primary job is
    # channel/role restoration — log the observation only.
    await _log(guild, f"[BACKUP-1] Bot Join Observed (Risk: {analysis['risk']})", None,
               f"**{member.name}** (`{member.id}`) joined. "
               f"Member Guardian (Backup Bot #2) is handling the approval vote for this risk level.",
               discord.Color.orange() if analysis["risk"] == "MEDIUM" else discord.Color.blurple())


# ── SelfDefense ────────────────────────────────────────────────────────────

@bot.event
async def on_guild_role_update(before: discord.Role, after: discord.Role):
    if store: store.cache_role(after)
    guild = after.guild
    if guild.me is None or before.id not in {r.id for r in guild.me.roles}: return
    if before.permissions.administrator and not after.permissions.administrator:
        actor = await _find_sd_actor(guild, (discord.AuditLogAction.role_update,))
        asyncio.create_task(_sd_restore_and_punish(guild, actor))

@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.id != bot.user.id: return
    if before.guild_permissions.administrator and not after.guild_permissions.administrator:
        actor = await _find_sd_actor(after.guild, (discord.AuditLogAction.member_role_update,))
        asyncio.create_task(_sd_restore_and_punish(after.guild, actor))

@tasks.loop(seconds=5)
async def _sd_check():
    for guild in bot.guilds:
        me = guild.get_member(bot.user.id)
        if me is None or me.guild_permissions.administrator: continue
        actor = await _find_sd_actor(guild, (discord.AuditLogAction.role_update, discord.AuditLogAction.member_role_update))
        asyncio.create_task(_sd_restore_and_punish(guild, actor))

@_sd_check.before_loop
async def _before_sd_check():
    await bot.wait_until_ready()


async def _find_sd_actor(guild, actions):
    try:
        async for entry in guild.audit_logs(limit=5, action=actions[0] if len(actions)==1 else None):
            if entry.action in actions and (discord.utils.utcnow()-entry.created_at).total_seconds() < 15:
                # For member_role_update the target is the member — confirm it's us.
                # For role_update the target is the role itself (not the bot user),
                # so skip the target-ID check; we already confirmed the role belongs
                # to us before calling this function.
                if entry.action == discord.AuditLogAction.member_role_update:
                    if not (entry.target and getattr(entry.target,"id",None) == guild.me.id):
                        continue
                return guild.get_member(entry.user.id) if entry.user else None
    except discord.Forbidden: return None
    return None


async def _sd_restore_and_punish(guild: discord.Guild, actor):
    if guild.id in _handling_sd: return
    _handling_sd.add(guild.id)
    try:
        if actor is not None and actor.id == guild.owner_id: return
        me = guild.me; restored = False
        for role in sorted(me.roles, key=lambda r: r.position, reverse=True):
            # Skip @everyone and integration-managed roles (e.g. the bot's own
            # auto-created role).  Do NOT use is_assignable() here — it returns
            # False for the bot's top role, which is exactly the role most likely
            # to need its Administrator permission restored.
            if role == guild.default_role or role.managed: continue
            if not role.permissions.administrator:
                try:
                    perms = role.permissions; perms.update(administrator=True)
                    await role.edit(permissions=perms, reason="Jarvis Backup-1 SelfDefense: restoring Administrator")
                    restored = True; break
                except (discord.Forbidden, discord.HTTPException): continue
        banned = False
        # Never ban a trusted sibling Jarvis bot — it may have edited a role
        # legitimately during recovery, which can appear as a permission strip.
        if actor is not None and actor.bot and actor.id != bot.user.id and actor.id not in TRUSTED_BOT_IDS:
            try: await guild.ban(actor, delete_message_days=0, reason="Jarvis Backup-1 SelfDefense: bot attempted to strip Administrator"); banned = True
            except discord.Forbidden: pass
        await _log(guild, "🚨 [BACKUP-1] Administrator Permission Attack", actor,
                   f"Administrator permission {'restored' if restored else 'FAILED to restore'}" +
                   (f"; banned offending bot {actor.name}" if banned else ""),
                   discord.Color.dark_red())
        owner = guild.owner
        if owner:
            try: await owner.send(embed=discord.Embed(title="🚨 Security Alert — Backup Bot #1",
                description=SELF_DEFENSE_OWNER_ALERT, color=discord.Color.dark_red()))
            except discord.Forbidden: pass
    finally:
        _handling_sd.discard(guild.id)


# ── Status task ────────────────────────────────────────────────────────────

@tasks.loop(minutes=5)
async def rotate_status():
    await bot.change_presence(status=discord.Status.online,
        activity=discord.Activity(type=discord.ActivityType.watching, name="🔧 Channel & Role Guardian Active"))

@rotate_status.before_loop
async def before_rotate(): await bot.wait_until_ready()


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

async def main():
    global _http_session, store

    try:
        import uvloop; asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
        logger.info("[BACKUP-1] uvloop installed.")
    except ImportError:
        logger.info("[BACKUP-1] uvloop not available — using default event loop.")

    token = os.environ.get("DISCORD_TOKEN_SUPPORT_1")
    if not token:
        logger.critical("[BACKUP-1] DISCORD_TOKEN_SUPPORT_1 is not set!")
        return

    async with aiohttp.ClientSession() as session:
        _http_session = session
        async with bot:
            store = BackupStore()
            _sd_check.start()
            rotate_status.start()
            logger.info("[BACKUP-1] Starting…")
            try:
                await bot.start(token)
            except discord.PrivilegedIntentsRequired:
                logger.critical(
                    "[BACKUP-1] Privileged intents are not enabled for this bot application. "
                    "Go to https://discord.com/developers/applications -> your app -> Bot, "
                    "and enable SERVER MEMBERS INTENT and MESSAGE CONTENT INTENT, then redeploy."
                )
                sys.exit(1)
            except discord.LoginFailure:
                logger.critical("[BACKUP-1] Login failed — DISCORD_TOKEN_SUPPORT_1 is invalid or was reset.")
                sys.exit(1)
            except Exception:
                logger.critical("[BACKUP-1] Unexpected fatal error while running the bot:", exc_info=True)
                sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
