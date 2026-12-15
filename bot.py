import asyncio
import collections
import datetime
import html
import hashlib
import io
import json
import logging
import os
import random
import re
import shutil
import signal
import sys
import tempfile
import time
import traceback
import urllib.parse

import aiohttp
import discord
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()  # reads .env if it exists (local testing only)

# ---------- SETTINGS ----------
TOKEN = os.getenv("TOKEN")  # set in .env locally, or in the host's settings
GAME_LINK = "https://www.roblox.com/games/107355682383859"
GAME_READY = "YOUR_GAME_ID" not in GAME_LINK  # link hidden until the real one is pasted above
ROBLOX_GROUP_URL = ""  # optional: e.g. "https://www.roblox.com/communities/YOUR_GROUP_ID"
WELCOME_CHANNEL = "🌟・welcome"   # name of your welcome channel
VERIFY_CHANNEL = "verify"        # name of your verify channel (for the welcome message link)
AUTO_ROLE = "Member"             # role given after verifying
STAFF_ROLE = "Staff Team 🎖️"     # role that can see tickets
TICKET_CATEGORY = "🎫 SUPPORT"   # category tickets go in
TICKET_CATEGORY_ID = 1575504595063677078  # support category ID
LOG_CHANNEL = "logs"             # where moderation and ticket logs are sent
MESSAGE_LOG_CHANNEL = "message-logs"  # edit/delete logs; falls back to #logs if this channel is missing
BOT_BACKUP_CHANNEL = "bot-backup"  # private channel for bot data backups
NO_XP_CHANNELS = ["bot-commands"]  # channels that give no XP (tickets are skipped too)
BOT_COMMANDS_CHANNEL_ID = 1575494378498302068
SUGGEST_CHANNEL_ID = 1575494378498302069
BUG_CHANNEL_ID = 1575497699539554465
MIN_XP_LENGTH = 5                # messages shorter than this give no XP
SCAM_FILTER = True               # auto-delete fake Roblox/Discord phishing links

# Optional: paste IDs here (right-click > Copy ID, needs Developer Mode on).
# With an ID set, renaming the role/channel won't break anything. 0 = use the name above.
AUTO_ROLE_ID = 1575836061626798172  # Member role ID
STAFF_ROLE_ID = 1575837257758146601  # Staff Team role ID
WELCOME_CHANNEL_ID = 1575831774221697024
VERIFY_CHANNEL_ID = 1575836219525431386
LOG_CHANNEL_ID = 1575501381702520832
BOT_BACKUP_CHANNEL_ID = 1581198199245512704

# colours used in every embed
BLUE = discord.Color.from_rgb(88, 101, 242)
GREEN = discord.Color.from_rgb(87, 242, 135)
RED = discord.Color.from_rgb(237, 66, 69)
GOLD = discord.Color.from_rgb(254, 231, 92)

# Only what the bot uses. Privileged ones (must be ON in the Developer Portal):
#   members         -> welcome messages, member lookups, leaderboards
#   message_content -> ! commands, XP message length, scam filter
intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class HeroBot(commands.Bot):
    async def setup_hook(self):
        try:  # hosts stop bots with SIGTERM; shut down cleanly so batched XP gets saved
            asyncio.get_running_loop().add_signal_handler(
                signal.SIGTERM,
                lambda: setattr(self, "_close_task", asyncio.create_task(self.close())),
            )
        except (NotImplementedError, RuntimeError):
            pass  # Windows
        await setup_hook()

    async def close(self):
        if http_session and not http_session.closed:
            await http_session.close()
        save_levels()  # chat XP saves are batched, so write the last ones
        save_json(BUG_COOLDOWN_FILE, bug_last)
        await super().close()


bot = HeroBot(command_prefix="!", intents=intents, help_command=None, max_messages=5000)  # message cache: deleted-message logs can show text


# ---------- HELPERS ----------
bot_deleted = set()  # ids of messages the bot removed itself, so the delete log skips them
data_problems = []  # file problems found at startup; posted to the log channel once the bot is online


def _read_dict(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("file doesn't contain a JSON object")
    return data


def load_json(path, create_if_missing=False):
    """Load a JSON object; recover from .bak if the main file is missing or invalid.

    For explicitly first-run files, create an empty object quietly when neither
    the main file nor a backup exists. Existing/corrupt data still triggers recovery warnings.
    """
    try:
        return _read_dict(path)
    except FileNotFoundError:
        if create_if_missing and not os.path.exists(path + ".bak"):
            if save_json(path, {}):
                return {}
        problem = path + " is missing"
        main_exists = False
    except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
        problem = path + " is unreadable (" + str(e)[:120] + ")"
        main_exists = os.path.exists(path)

    # Preserve a corrupt main file before writing the recovered copy. Doing this
    # first prevents save_json() from copying the corrupt file over the good .bak.
    if main_exists:
        broken = path + ".corrupt-" + str(int(time.time()))
        try:
            os.replace(path, broken)
            problem += ". Broken file kept as " + broken
        except OSError as e:
            problem += "; couldn't preserve the broken file: " + str(e)[:100]

    try:
        data = _read_dict(path + ".bak")
        problem += ", restored from the backup copy"
        if not save_json(path, data):
            problem += ", but couldn't recreate the main file"
    except (OSError, ValueError):
        data = {}
        problem += ", and there's no good backup, so it starts empty"

    print("WARNING:", problem)
    data_problems.append(problem)
    return data


restore_done = False  # after /backup-restore, memory is stale: block saves until restart


def save_json(path, data):
    """Save safely: temp file -> fsync -> swap in. Keeps the last good file as .bak.
    Returns True if saved, False if not (the old file is left untouched)."""
    if restore_done:
        return False
    folder = os.path.dirname(os.path.abspath(path))
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        if os.path.exists(path):
            shutil.copy2(path, path + ".bak")  # copy, not move: the real file never goes missing mid-save
        os.replace(tmp, path)
        return True
    except (OSError, TypeError, ValueError) as e:
        print("WARNING: couldn't save", path, "-", repr(e))
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return False


SAVE_FAILED = "I couldn't save that to the bot's data file, so nothing was changed. Try again, and tell an admin if it keeps happening."


def find_role(guild, role_id, name):
    """Try the ID first; if it's 0 or wrong, fall back to the name."""
    role = guild.get_role(role_id) if role_id else None
    return role or discord.utils.get(guild.roles, name=name)


def find_channel(guild, channel_id, name):
    channel = guild.get_channel(channel_id) if channel_id else None
    if not isinstance(channel, discord.TextChannel):
        channel = None
    return channel or discord.utils.get(guild.text_channels, name=name)


def staff_role(guild):
    return find_role(guild, STAFF_ROLE_ID, STAFF_ROLE)


def is_staff(member):
    if not isinstance(member, discord.Member):
        return False
    if member.guild_permissions.administrator:
        return True
    staff = staff_role(member.guild)
    return bool(staff and staff in member.roles)


async def log(guild, title, text, color=None, file=None, files=None, thumb=None, messages=False):
    """Post an entry in the mod-logs channel (if it exists). messages=True: edit/delete logs go to #message-logs."""
    channel = (messages and find_channel(guild, None, MESSAGE_LOG_CHANNEL)) or find_channel(guild, LOG_CHANNEL_ID, LOG_CHANNEL)
    if channel is None:
        return False
    try:
        extra = {"file": file} if file is not None else {"files": files} if files else {}
        embed = make_embed(title, text, color or BLUE)
        if thumb:
            embed.set_thumbnail(url=thumb)
        await channel.send(embed=embed, **extra)
        return True
    except discord.HTTPException as e:
        print("WARNING: can't post in the log channel -", repr(e))
        return False


def make_embed(title, description="", color=BLUE):
    """One place that builds every embed, so they all look the same."""
    embed = discord.Embed(title=title, description=description, color=color, timestamp=discord.utils.utcnow())
    if bot.user:
        embed.set_footer(text=bot.user.name, icon_url=bot.user.display_avatar.url)
    return embed


async def reply(ctx, embed, private=False):
    """Send an embed. 'private' = only the user sees it (works for / commands)."""
    if ctx.interaction and private:
        await ctx.send(embed=embed, ephemeral=True)
    else:
        await ctx.send(embed=embed)


def format_duration(minutes):
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(str(days) + "d")
    if hours:
        parts.append(str(hours) + "h")
    if mins or not parts:
        parts.append(str(mins) + "m")
    return " ".join(parts)


async def tell(interaction, text):
    """Private error message that works whether or not the interaction was already answered."""
    embed = make_embed("❌ Error", text, RED)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    except discord.HTTPException:
        pass  # interaction expired (15 min) or Discord is down: nothing more we can do


def log_component_error(kind, interaction, error):
    where = getattr(interaction.channel, "name", "?")
    print("ERROR in", kind, "| user", interaction.user.id, "| channel", where)
    traceback.print_exception(type(error), error, error.__traceback__)


class SafeView(discord.ui.View):
    """A View whose button/menu errors are logged and answered, instead of 'This interaction failed'."""

    async def on_error(self, interaction, error, item):
        log_component_error(type(self).__name__ + " / " + type(item).__name__, interaction, error)
        await tell(interaction, "Something went wrong. Try again in a moment.")


class SafeModal(discord.ui.Modal):
    async def on_error(self, interaction, error):
        log_component_error(type(self).__name__, interaction, error)
        await tell(interaction, "Something went wrong. Try again in a moment.")


# ---------- SLASH COMMAND SYNC ----------
slash_commands = []  # saved copy of the / commands, so new servers get them too
synced_guilds = set()
ticket_audited_guilds = set()


async def sync_guild(guild):
    for cmd in slash_commands:
        bot.tree.add_command(cmd, guild=guild, override=True)
    cmds = await bot.tree.sync(guild=guild)
    print("Synced", len(cmds), "slash commands to", guild.name)


@bot.event
async def on_ready():
    print("Bot is online as", bot.user)
    await bot.change_presence(activity=discord.Game(name="/help"))
    while data_problems:
        problem = data_problems.pop(0)
        for guild in bot.guilds:
            await log(guild, "⚠️ Data file problem", problem, RED)
    for guild in bot.guilds:
        if guild.id not in ticket_audited_guilds:
            try:
                await audit_ticket_channels(guild)
                ticket_audited_guilds.add(guild.id)
            except Exception as e:
                print("WARNING: ticket startup audit failed for", guild.name, "-", repr(e))
        if guild.id not in synced_guilds:
            try:
                await sync_guild(guild)
                synced_guilds.add(guild.id)
            except discord.HTTPException as e:
                print("WARNING: couldn't sync commands to", guild.name, "-", repr(e))


@bot.event
async def on_guild_join(guild):
    try:
        await sync_guild(guild)
        synced_guilds.add(guild.id)
    except discord.HTTPException as e:
        print("WARNING: couldn't sync commands to", guild.name, "-", repr(e))


# ---------- WELCOME ----------
@bot.event
async def on_member_join(member):
    channel = find_channel(member.guild, WELCOME_CHANNEL_ID, WELCOME_CHANNEL)
    if channel is None:
        print("WARNING: welcome channel not found in", member.guild.name)
        return
    verify = find_channel(member.guild, VERIFY_CHANNEL_ID, VERIFY_CHANNEL)
    if verify is None:
        print("WARNING: verify channel not found in", member.guild.name)
    verify_text = verify.mention if verify else "#" + VERIFY_CHANNEL
    embed = make_embed(
        "👋 Welcome to " + member.guild.name + "!",
        "Hey " + member.mention + ", glad you're here!\n\n"
        "✅ **Step 1:** Verify in " + verify_text
        + ("\n🎮 **Step 2:** [Play the game](" + GAME_LINK + ")" if GAME_READY else ""),
        GREEN,
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Member", value="#" + str(member.guild.member_count))
    try:
        await channel.send(content=member.mention, embed=embed)
    except discord.HTTPException:
        print("WARNING: can't post in the welcome channel")


# ---------- HELP ----------
HELP = {
    "🎮 Members": [
        ("game", "Link to our Roblox game"),
        ("suggest", "Suggest an idea"),
        ("bugreport", "Report a game bug"),
        ("rank", "Your level and XP"),
        ("leaderboard", "Top 10 members"),
        ("trivia", "Endless trivia, pick any topic"),
        ("triviatop", "Best trivia streaks"),
        ("guess", "Guess the number 1-50"),
    ],
    "🛡️ Moderators": [
        ("warn", "Warn a member"),
        ("warnings", "See someone's warnings"),
        ("delwarn", "Delete one warning by number"),
        ("clearwarns", "Remove all of someone's warnings"),
        ("userinfo", "Info card for a member"),
        ("timeout", "Timeout a member"),
        ("untimeout", "Remove a member's timeout"),
        ("kick", "Kick a member"),
        ("ban", "Ban a member"),
        ("unban", "Unban a user by Discord ID"),
        ("clear", "Delete messages"),
        ("lock", "Lock this channel"),
        ("unlock", "Unlock this channel"),
        ("case", "Look up a moderation case by ID"),
        ("cases", "See a member's recent moderation history"),
        ("caseuser", "Search a user's full history by Discord ID"),
        ("case-mod", "Filter cases by moderator"),
        ("case-note", "Add an internal note to a case"),
    ],
    "🎫 Staff": [
        ("add", "Add a member to this ticket"),
        ("priority", "Set a ticket's priority (staff)"),
        ("tickets", "Count open tickets by priority"),
        ("remove", "Remove a member from this ticket"),
    ],
    "⚙️ Admin": [
        ("ping", "Check the bot is online"),
        ("verifypanel", "Post the verify button"),
        ("rolespanel", "Post the ping-role buttons"),
        ("ticketpanel", "Post the ticket button"),
        ("rules", "Post the server rules"),
        ("gamepanel", "Post the game info panel"),
        ("giveaway", "Start a giveaway"),
        ("endgiveaway", "End a giveaway early"),
    ],
}

# Match each moderation command to the same Discord permission used by its decorator.
HELP_COMMAND_PERMISSIONS = {
    "warn": "kick_members",
    "warnings": "kick_members",
    "delwarn": "kick_members",
    "clearwarns": "kick_members",
    "userinfo": "kick_members",
    "kick": "kick_members",
    "ban": "ban_members",
    "unban": "ban_members",
    "timeout": "moderate_members",
    "untimeout": "moderate_members",
    "clear": "manage_messages",
    "lock": "manage_channels",
    "unlock": "manage_channels",
    "case": "kick_members",
    "cases": "kick_members",
    "caseuser": "kick_members",
    "case-mod": "kick_members",
    "case-note": "kick_members",
}


@bot.hybrid_command(description="Show commands available to you")
async def help(ctx):
    perms = ctx.author.guild_permissions if ctx.guild else None
    is_admin = bool(perms and perms.administrator)
    embed = make_embed(
        "📖 Commands",
        "These are the commands available to your permissions. "
        "Type `/` to use a command, or use `!` before it.",
        BLUE,
    )

    # Everyone sees the public commands.
    member_commands = [
        "`/" + name + "` — " + description
        for name, description in HELP["🎮 Members"]
    ]
    if member_commands:
        embed.add_field(name="🎮 Members", value="\n".join(member_commands), inline=False)

    # Show only moderation commands the person can actually run.
    moderation_commands = []
    for name, description in HELP["🛡️ Moderators"]:
        required_permission = HELP_COMMAND_PERMISSIONS[name]
        if is_admin or (perms and getattr(perms, required_permission, False)):
            moderation_commands.append("`/" + name + "` — " + description)
    if moderation_commands:
        embed.add_field(
            name="🛡️ Moderators",
            value="\n".join(moderation_commands),
            inline=False,
        )

    # Ticket add/remove are checked against the configured Staff role in the command itself.
    if ctx.guild and is_staff(ctx.author):
        staff_commands = [
            "`/" + name + "` — " + description
            for name, description in HELP["🎫 Staff"]
        ]
        if staff_commands:
            embed.add_field(name="🎫 Staff", value="\n".join(staff_commands), inline=False)

    # Admin commands are shown only to administrators.
    if is_admin:
        admin_commands = [
            "`/" + name + "` — " + description
            for name, description in HELP["⚙️ Admin"]
        ]
        if admin_commands:
            embed.add_field(name="⚙️ Admin", value="\n".join(admin_commands), inline=False)

    if bot.user:
        embed.set_thumbnail(url=bot.user.display_avatar.url)
    await reply(ctx, embed, private=True)


# ---------- FUN / INFO ----------
@bot.hybrid_command(description="Check the bot is online (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def ping(ctx):
    ms = round(bot.latency * 1000)
    await reply(ctx, make_embed("🟢 Online", "Bot is running. Latency: **" + str(ms) + " ms**", GREEN), private=True)


@bot.hybrid_command(description="Get the link to our Roblox game")
async def game(ctx):
    if not GAME_READY:
        await ctx.send(embed=make_embed("🎮 Coming soon", "The game isn't out yet. Stay tuned for the launch!", GOLD))
        return
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Play now", emoji="🎮", url=GAME_LINK))
    await ctx.send(embed=make_embed("🎮 Play the game", "Click the button to jump in!", GREEN), view=view)


# ---------- SAFETY / SCAM FILTER ----------
URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
SAFE_DOMAINS = (
    "roblox.com", "rbxcdn.com", "robloxlabs.com",
    "discord.com", "discord.gg", "discordapp.com", "discordapp.net", "discord.media", "discordstatus.com", "discord.new",
    "youtube.com", "youtu.be", "twitch.tv", "twitter.com", "x.com", "reddit.com",
    "fandom.com", "wikipedia.org", "github.com", "tiktok.com", "imgur.com", "tenor.com", "giphy.com",
)
SCAM_HOST_TOKENS = (
    "robiox", "robl0x", "r0blox", "roblex", "roblux", "robox",
    "freerobux", "free-robux", "getrobux", "robuxfree", "robux-free",
    "dlscord", "discorcl", "discrod", "disc0rd", "discord-nitro", "discordnitro",
    "freenitro", "free-nitro", "nitro-free", "nitrofree",
    "steancommunity", "stearncommunity", "steamcommunity-",
)
SCAM_PHRASES = (
    "free robux", "claim robux", "free nitro", "claim your nitro", "airdrop nitro", "discord nitro gift",
)


def is_safe_domain(host):
    return any(host == d or host.endswith("." + d) for d in SAFE_DOMAINS)


BARE_HOST_RE = re.compile(r"(?<![\w@.-])((?:[a-z0-9-]+\.)+[a-z]{2,})(?![\w-])", re.IGNORECASE)

MASKED_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")


def scam_reason(content):
    """Returns a short reason string if the message looks like a scam/phishing link, else None."""
    # links typed without https:// (e.g. "robiox.com/login") - only the known scam spellings, to avoid false alarms
    for host in BARE_HOST_RE.findall(content):
        host = host.lower()
        if not is_safe_domain(host) and any(tok in host for tok in SCAM_HOST_TOKENS):
            return "suspicious scam domain (`" + host.replace(".", "[.]") + "`)"
    # masked links: [roblox.com/login](https://evil.site)
    for label, target in MASKED_LINK_RE.findall(content):
        host = (urllib.parse.urlparse(target).hostname or "").lower().rstrip(".")
        if any(k in label.lower() for k in ("roblox", "discord")) and not is_safe_domain(host):
            return "masked fake link"
    urls = URL_RE.findall(content)
    if not urls:
        return None
    lower = content.lower()
    has_unsafe_link = False
    for raw_url in urls:
        parsed = urllib.parse.urlparse(raw_url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            continue
        if "@" in parsed.netloc and any(k in parsed.netloc.lower() for k in ("roblox", "discord")):
            return "spoofed login link"
        if is_safe_domain(host):
            continue
        has_unsafe_link = True
        if any(tok in host for tok in SCAM_HOST_TOKENS):
            return "suspicious scam domain (`" + host.replace(".", "[.]") + "`)"
        if "roblox" in host or "discord" in host:
            return "fake Roblox/Discord domain (`" + host.replace(".", "[.]") + "`)"
    if has_unsafe_link and any(p in lower for p in SCAM_PHRASES):
        return "scam phrase with external link"
    return None


def defang(text):
    return URL_RE.sub(lambda m: m.group(0).replace(".", "[.]"), text)[:500]


# ---------- MODERATION CASE HISTORY ----------
CASE_FILE = "mod_cases.json"
mod_cases = load_json(CASE_FILE, create_if_missing=True)  # {guild_id: {"next_id": int, "cases": [...]}}


def add_mod_case(guild, moderator, action, target=None, reason="No reason", duration=None, details=None):
    """Persist a case after a moderation action succeeds. Returns its ID, or None on save failure."""
    guild_key = str(guild.id)
    bucket = mod_cases.get(guild_key)
    if not isinstance(bucket, dict):
        bucket = {"next_id": 1, "cases": []}
        mod_cases[guild_key] = bucket
    records = bucket.get("cases")
    if not isinstance(records, list):
        records = bucket["cases"] = []
    valid_ids = [
        item.get("id") for item in records
        if isinstance(item, dict) and isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
    ]
    saved_next = bucket.get("next_id", 1)
    if not isinstance(saved_next, int) or isinstance(saved_next, bool) or saved_next < 1:
        saved_next = 1
    case_id = max([saved_next - 1] + valid_ids) + 1
    record = {
        "id": case_id,
        "action": str(action)[:40],
        "target_id": target.id if target else None,
        "target_name": str(target)[:100] if target else None,
        "moderator_id": moderator.id,
        "moderator_name": str(moderator)[:100],
        "reason": str(reason or "No reason")[:500],
        "duration": str(duration)[:100] if duration else None,
        "details": str(details)[:500] if details else None,
        "time": int(time.time()),
    }
    records.append(record)
    bucket["next_id"] = case_id + 1
    if not save_json(CASE_FILE, mod_cases):
        # keep the record in memory so the next successful save persists it and its ID is never reused
        return None
    return case_id


def get_guild_cases(guild_id):
    bucket = mod_cases.get(str(guild_id), {})
    records = bucket.get("cases", []) if isinstance(bucket, dict) else []
    return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []


def case_description(record):
    target_id = record.get("target_id")
    target_name = record.get("target_name")
    if target_id:
        target = (str(target_name) + " · " if target_name else "") + "<@" + str(target_id) + "> (`" + str(target_id) + "`)"
    else:
        target = str(record.get("details") or "No target")
    lines = [
        "**Action:** " + str(record.get("action", "Unknown")),
        "**Target:** " + target,
        "**Moderator:** <@" + str(record.get("moderator_id", "unknown")) + ">",
        "**Reason:** " + str(record.get("reason", "No reason"))[:700],
    ]
    if record.get("duration"):
        lines.append("**Duration:** " + str(record["duration"]))
    if record.get("details") and record.get("target_id"):
        lines.append("**Details:** " + str(record["details"])[:500])
    if record.get("time"):
        lines.append("**When:** <t:" + str(int(record["time"])) + ":F> (<t:" + str(int(record["time"])) + ":R>)")
    notes = record.get("notes", [])
    if isinstance(notes, list) and notes:
        lines.append("\n**Staff notes (latest 5):**")
        for note in notes[-5:]:
            if not isinstance(note, dict):
                continue
            note_time = note.get("time")
            when = " · <t:" + str(int(note_time)) + ":R>" if isinstance(note_time, (int, float)) else ""
            lines.append("• <@" + str(note.get("by", "unknown")) + ">" + when + "\n  " + str(note.get("text", ""))[:350])
    return "\n".join(lines)[:4000]


def case_list_embed(title, records, page, page_size=10):
    total_pages = max(1, (len(records) + page_size - 1) // page_size)
    start = (page - 1) * page_size
    selected = records[start:start + page_size]
    lines = []
    for record in selected:
        when = " · <t:" + str(int(record["time"])) + ":R>" if isinstance(record.get("time"), (int, float)) else ""
        reason = str(record.get("reason", "No reason")).replace("\n", " ")[:120]
        target_id = record.get("target_id")
        target = "<@" + str(target_id) + ">" if target_id else str(record.get("details") or "Server action")
        lines.append("**#" + str(record.get("id")) + "** · **" + str(record.get("action", "Unknown")) + "** · " + target + when + "\n> " + reason)
    description = "\n\n".join(lines) if lines else "No matching cases."
    embed = make_embed(title, description, BLUE)
    embed.set_footer(text="Page " + str(page) + "/" + str(total_pages) + " · " + str(len(records)) + " total case(s)")
    return embed


@bot.hybrid_command(name="case", description="Look up a moderation case by ID")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def case_lookup(ctx, case_id: int):
    if case_id < 1:
        await reply(ctx, make_embed("❌ Invalid case", "Case IDs start at 1.", RED), private=True)
        return
    record = next((item for item in get_guild_cases(ctx.guild.id) if item.get("id") == case_id), None)
    if record is None:
        await reply(ctx, make_embed("❌ Case not found", "There is no case **#" + str(case_id) + "** in this server.", RED), private=True)
        return
    await reply(ctx, make_embed("📁 Case #" + str(case_id), case_description(record), BLUE), private=True)


@bot.hybrid_command(name="cases", description="See a member's recent moderation history")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def cases(ctx, member: discord.Member):
    records = [item for item in get_guild_cases(ctx.guild.id) if item.get("target_id") == member.id]
    records = sorted(records, key=lambda item: item.get("id", 0), reverse=True)
    if not records:
        await reply(ctx, make_embed("📁 No cases", member.mention + " has no recorded moderation cases.", GREEN), private=True)
        return
    await reply(ctx, case_list_embed("📁 Moderation history: " + member.display_name, records, 1), private=True)


@bot.hybrid_command(name="caseuser", description="Search all cases for a user by their Discord ID")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def caseuser(ctx, user_id: str, page: int = 1):
    if not user_id.isdigit() or len(user_id) < 17 or len(user_id) > 20:
        await reply(ctx, make_embed("❌ Invalid user ID", "Enter the user's numeric Discord ID (17–20 digits).", RED), private=True)
        return
    if page < 1:
        await reply(ctx, make_embed("❌ Invalid page", "Page must be 1 or higher.", RED), private=True)
        return
    uid = int(user_id)
    records = [item for item in get_guild_cases(ctx.guild.id) if item.get("target_id") == uid]
    records.sort(key=lambda item: item.get("id", 0), reverse=True)
    if not records:
        await reply(ctx, make_embed("📁 No cases", "No moderation cases were found for user ID `" + user_id + "`.", GREEN), private=True)
        return
    total_pages = max(1, (len(records) + 9) // 10)
    if page > total_pages:
        await reply(ctx, make_embed("❌ Invalid page", "That user has " + str(total_pages) + " page(s) of cases.", RED), private=True)
        return
    await reply(ctx, case_list_embed("📁 Cases for user " + user_id, records, page), private=True)


@bot.hybrid_command(name="case-mod", description="Filter moderation cases by the staff member who performed them")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def case_mod(ctx, moderator: discord.Member, page: int = 1):
    if page < 1:
        await reply(ctx, make_embed("❌ Invalid page", "Page must be 1 or higher.", RED), private=True)
        return
    records = [item for item in get_guild_cases(ctx.guild.id) if item.get("moderator_id") == moderator.id]
    records.sort(key=lambda item: item.get("id", 0), reverse=True)
    if not records:
        await reply(ctx, make_embed("📁 No cases", "No moderation actions were recorded for " + moderator.mention + ".", GREEN), private=True)
        return
    total_pages = max(1, (len(records) + 9) // 10)
    if page > total_pages:
        await reply(ctx, make_embed("❌ Invalid page", "That moderator has " + str(total_pages) + " page(s) of cases.", RED), private=True)
        return
    await reply(ctx, case_list_embed("📁 Cases by " + moderator.display_name, records, page), private=True)


@bot.hybrid_command(name="case-note", description="Add an internal staff note to a moderation case")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def case_note(ctx, case_id: int, *, note: str):
    note = note.strip()
    if case_id < 1 or not note or len(note) > 500:
        await reply(ctx, make_embed("❌ Invalid note", "Use a case ID above 0 and a note containing 1–500 characters.", RED), private=True)
        return
    bucket = mod_cases.get(str(ctx.guild.id))
    records = bucket.get("cases", []) if isinstance(bucket, dict) else []
    record = next((item for item in records if isinstance(item, dict) and item.get("id") == case_id), None)
    if record is None:
        await reply(ctx, make_embed("❌ Case not found", "There is no case **#" + str(case_id) + "** in this server.", RED), private=True)
        return
    notes = record.get("notes")
    if not isinstance(notes, list):
        notes = record["notes"] = []
    entry = {"by": ctx.author.id, "moderator_name": str(ctx.author)[:100], "text": note, "time": int(time.time())}
    notes.append(entry)
    if not save_json(CASE_FILE, mod_cases):
        notes.pop()
        if not notes:
            record.pop("notes", None)
        await reply(ctx, make_embed("❌ Note not saved", SAVE_FAILED, RED), private=True)
        return
    await reply(ctx, make_embed("📝 Note added", "Added an internal note to case **#" + str(case_id) + "**. The original action, target and reason were not changed.", GREEN), private=True)
    await log(ctx.guild, "📝 Case note added", "Case: #" + str(case_id) + "\nBy: " + ctx.author.mention + "\nNote: " + note, BLUE)


# ---------- MODERATION ----------
def can_punish(ctx, member):
    """Returns an error message, or None if it's allowed."""
    if member == ctx.author:
        return "You can't do that to yourself."
    if member == ctx.guild.owner:
        return "You can't do that to the server owner."
    if member.top_role >= ctx.author.top_role and ctx.author != ctx.guild.owner:
        return "That person's role is the same as or higher than yours."
    if member.top_role >= ctx.guild.me.top_role:
        return "My role is below theirs. Move my role higher in Server Settings → Roles."
    return None


@bot.hybrid_command(description="Kick a member")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason"):
    reason = reason[:400]  # Discord limit is 512
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't kick", problem, RED), private=True)
        return
    try:
        await member.kick(reason=str(ctx.author) + ": " + reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to kick members.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord didn't accept that kick. Try again in a moment.", RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Kick", member, reason)
    embed = make_embed("👢 Member kicked", member.mention + " was kicked.", RED)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    await log(ctx.guild, "👢 Kick", "Case: #" + str(case_id or "not saved") + "\n" + str(member) + " (" + str(member.id) + ")\nBy: " + ctx.author.mention + "\nReason: " + reason, RED)


@bot.hybrid_command(description="Ban a member")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
@discord.app_commands.default_permissions(ban_members=True)
async def ban(ctx, member: discord.User, *, reason: str = "No reason"):
    """Also bans people who already left: pick them or paste their user ID."""
    reason = reason[:400]  # Discord limit is 512
    member = ctx.guild.get_member(member.id) or member
    problem = can_punish(ctx, member) if isinstance(member, discord.Member) else ("You can't do that to yourself." if member.id == ctx.author.id else None)
    if problem:
        await reply(ctx, make_embed("❌ Can't ban", problem, RED), private=True)
        return
    try:
        await ctx.guild.ban(member, reason=str(ctx.author) + ": " + reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to ban members.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord didn't accept that ban. Try again in a moment.", RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Ban", member, reason)
    embed = make_embed("🔨 Member banned", member.mention + " was banned.", RED)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    await log(ctx.guild, "🔨 Ban", "Case: #" + str(case_id or "not saved") + "\n" + str(member) + " (" + str(member.id) + ")\nBy: " + ctx.author.mention + "\nReason: " + reason, RED)


@bot.hybrid_command(name="unban", description="Unban a user by their Discord ID")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
@discord.app_commands.default_permissions(ban_members=True)
async def unban(ctx, user_id: str, *, reason: str = "No reason"):
    reason = reason[:400]
    if not user_id.isdigit() or len(user_id) < 17 or len(user_id) > 20:
        await reply(ctx, make_embed("❌ Invalid user ID", "Enter the user's numeric Discord ID (17–20 digits).", RED), private=True)
        return
    try:
        ban_entry = await ctx.guild.fetch_ban(discord.Object(id=int(user_id)))
    except discord.NotFound:
        await reply(ctx, make_embed("❌ User not banned", "I couldn't find an active ban for that user ID.", RED), private=True)
        return
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I need permission to view the server's ban list and unban members.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord couldn't check the ban list. Try again in a moment.", RED), private=True)
        return
    try:
        await ctx.guild.unban(ban_entry.user, reason=str(ctx.author) + ": " + reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to unban members.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord didn't accept that unban. Try again in a moment.", RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Unban", ban_entry.user, reason)
    embed = make_embed("✅ Member unbanned", str(ban_entry.user) + " (`" + str(ban_entry.user.id) + "`) was unbanned.", GREEN)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    await log(ctx.guild, "✅ Member unbanned", "Case: #" + str(case_id or "not saved") + "\n" + str(ban_entry.user) + " (" + str(ban_entry.user.id) + ")\nBy: " + ctx.author.mention + "\nReason: " + reason, GREEN)


@bot.hybrid_command(description="Timeout a member so they can't talk (in minutes)")
@commands.guild_only()
@commands.has_permissions(moderate_members=True)
@discord.app_commands.default_permissions(moderate_members=True)
async def timeout(ctx, member: discord.Member, minutes: int, *, reason: str = "No reason"):
    reason = reason[:400]
    if minutes < 1 or minutes > 40320:
        await reply(ctx, make_embed("❌ Invalid duration", "Pick a duration from 1 to 40,320 minutes (28 days).", RED), private=True)
        return
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't timeout", problem, RED), private=True)
        return
    if member.guild_permissions.administrator:
        await reply(ctx, make_embed("❌ Can't timeout", "Discord doesn't allow timing out administrators.", RED), private=True)
        return
    try:
        await member.timeout(datetime.timedelta(minutes=minutes), reason=str(ctx.author) + ": " + reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to timeout members.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord didn't accept that timeout. Try again in a moment.", RED), private=True)
        return
    dur = format_duration(minutes)
    case_id = add_mod_case(ctx.guild, ctx.author, "Timeout", member, reason, duration=dur)
    embed = make_embed("⏳ Member timed out", member.mention + " was timed out for **" + dur + "**.", GOLD)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    try:
        await member.send(embed=make_embed("⏳ You were timed out in " + ctx.guild.name, "Duration: **" + dur + "**\nReason: " + reason, GOLD))
    except discord.HTTPException:
        pass
    await log(ctx.guild, "⏳ Timeout", "Case: #" + str(case_id or "not saved") + "\n" + str(member) + " (" + str(member.id) + ")\nDuration: " + dur + "\nBy: " + ctx.author.mention + "\nReason: " + reason, GOLD)


@bot.hybrid_command(description="Remove a timeout from a member")
@commands.guild_only()
@commands.has_permissions(moderate_members=True)
@discord.app_commands.default_permissions(moderate_members=True)
async def untimeout(ctx, member: discord.Member, *, reason: str = "No reason"):
    reason = reason[:400]
    if not member.is_timed_out():
        await reply(ctx, make_embed("❌ Not timed out", member.mention + " isn't currently timed out.", RED), private=True)
        return
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't remove timeout", problem, RED), private=True)
        return
    try:
        await member.timeout(None, reason=str(ctx.author) + ": " + reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to remove timeouts.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord didn't accept that change. Try again in a moment.", RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Untimeout", member, reason)
    embed = make_embed("✅ Timeout removed", member.mention + " can talk again.", GREEN)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    await log(ctx.guild, "✅ Untimeout", "Case: #" + str(case_id or "not saved") + "\n" + str(member) + " (" + str(member.id) + ")\nBy: " + ctx.author.mention + "\nReason: " + reason, GREEN)


@bot.hybrid_command(description="Delete messages (1-100)")
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
@discord.app_commands.default_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    if amount < 1 or amount > 100:
        await reply(ctx, make_embed("❌ Invalid amount", "Pick a number from 1 to 100.", RED), private=True)
        return
    me_perms = ctx.channel.permissions_for(ctx.guild.me)
    if not (me_perms.manage_messages and me_perms.read_message_history):
        await reply(ctx, make_embed("❌ Missing permission", "I need **Manage Messages** and **Read Message History** in this channel.", RED), private=True)
        return
    try:
        if ctx.interaction:  # used as /clear
            await ctx.defer(ephemeral=True)
            deleted = await ctx.channel.purge(limit=amount)
            count = len(deleted)
            await ctx.send(embed=make_embed("🧹 Cleared", "Deleted " + str(count) + " messages.", GREEN), ephemeral=True)
        else:  # used as !clear (+1 also deletes the !clear message)
            deleted = await ctx.channel.purge(limit=amount + 1)
            count = max(0, len(deleted) - 1)
            await ctx.send(embed=make_embed("🧹 Cleared", "Deleted " + str(count) + " messages.", GREEN), delete_after=3)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't delete messages in this channel.", RED), private=True)
        return
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "Discord couldn't delete those messages. Try a smaller amount.", RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Clear messages", None, "Bulk message deletion", details=ctx.channel.mention + " · " + str(count) + " message(s) deleted")
    await log(ctx.guild, "🧹 Clear", "Case: #" + str(case_id or "not saved") + "\n" + ctx.author.mention + " cleared **" + str(count) + "** message(s) in " + ctx.channel.mention)


LOCK_FILE = "locks.json"
locks = load_json(LOCK_FILE, create_if_missing=True)  # {channel_id: {"send": ..., "threads": ..., "create_threads": ..., "staff_added": bool}}


@bot.hybrid_command(description="Lock this channel so members can't talk")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@discord.app_commands.default_permissions(manage_channels=True)
async def lock(ctx, *, reason: str = "No reason"):
    await set_lock(ctx, True, reason[:400])


@bot.hybrid_command(description="Unlock this channel")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@discord.app_commands.default_permissions(manage_channels=True)
async def unlock(ctx):
    await set_lock(ctx, False, "")


LOCK_FIELDS = ("send_messages", "send_messages_in_threads", "create_public_threads")


def lock_state(everyone_perms, staff_perms):
    """What the channel looked like before locking (only the fields the lock changes)."""
    return {
        "send": everyone_perms.send_messages,
        "threads": everyone_perms.send_messages_in_threads,
        "create_threads": everyone_perms.create_public_threads,
        "staff_added": staff_perms is not None and staff_perms.send_messages is None,
    }


def apply_unlock(everyone_perms, saved):
    """Put the 3 lock fields back to exactly what they were. Other permissions are untouched."""
    everyone_perms.send_messages = saved.get("send")
    everyone_perms.send_messages_in_threads = saved.get("threads")
    everyone_perms.create_public_threads = saved.get("create_threads")
    return everyone_perms


async def set_lock(ctx, locked, reason):
    if not isinstance(ctx.channel, discord.TextChannel):
        await reply(ctx, make_embed("❌ Not supported", "You can only lock or unlock regular text channels.", RED), private=True)
        return
    if not ctx.channel.permissions_for(ctx.guild.me).manage_roles:
        await reply(ctx, make_embed("❌ Missing permission", "I need **Manage Permissions** in this channel (or **Manage Roles**).", RED), private=True)
        return

    everyone = ctx.guild.default_role
    original_everyone = ctx.channel.overwrites_for(everyone)  # untouched copy, for rollback
    perms = ctx.channel.overwrites_for(everyone)
    cid = str(ctx.channel.id)
    saved = locks.get(cid) if isinstance(locks.get(cid), dict) else None
    staff = staff_role(ctx.guild)
    who = str(ctx.author) + ": "

    if locked:
        if perms.send_messages is False:
            await reply(ctx, make_embed("ℹ️ Already locked", "This channel is already locked (or read-only).", GOLD), private=True)
            return
        staff_perms = ctx.channel.overwrites_for(staff) if staff else None
        state = lock_state(perms, staff_perms)
        # 1) save the original state FIRST, so it can't be lost
        locks[cid] = state
        if not save_json(LOCK_FILE, locks):
            locks.pop(cid, None)
            await reply(ctx, make_embed("❌ Not locked", SAVE_FAILED, RED), private=True)
            return
        # 2) change permissions; if anything fails, undo
        for field in LOCK_FIELDS:
            setattr(perms, field, False)
        step = "everyone"
        try:
            await ctx.channel.set_permissions(everyone, overwrite=perms, reason=who + reason)
            step = "staff"
            if state["staff_added"]:  # staff can still talk, unless an admin blocked them here on purpose
                staff_perms.send_messages = True
                await ctx.channel.set_permissions(staff, overwrite=staff_perms, reason=who + "lock (staff can still talk)")
        except discord.HTTPException as e:
            rolled_back = True
            if step == "staff":
                try:
                    await ctx.channel.set_permissions(everyone, overwrite=None if original_everyone.is_empty() else original_everyone, reason="lock failed, undoing")
                except discord.HTTPException:
                    rolled_back = False
            if rolled_back:
                locks.pop(cid, None)
                save_json(LOCK_FILE, locks)
                text = "I couldn't change this channel's permissions, so nothing was changed."
            else:
                text = "Locking failed halfway and I couldn't undo it. Run `/unlock` to restore the original permissions."
            if isinstance(e, discord.Forbidden):
                text += " My role may be too low."
            await reply(ctx, make_embed("❌ Lock failed", text, RED), private=True)
            return
        embed = make_embed("🔒 Channel locked", "Only staff can talk here for now.\nReason: " + reason, RED)
    else:
        if saved is None:
            if perms.send_messages is not False:
                await reply(ctx, make_embed("ℹ️ Not locked", "This channel isn't locked.", GOLD), private=True)
            else:
                await reply(ctx, make_embed(
                    "❌ Can't unlock safely",
                    "This channel is read-only, but I have no saved record of locking it (it was made read-only by hand, "
                    "or the record was lost). I won't guess the old permissions. Change them in **Edit Channel → Permissions**.",
                    RED), private=True)
            return
        apply_unlock(perms, saved)
        try:
            await ctx.channel.set_permissions(everyone, overwrite=None if perms.is_empty() else perms, reason=who + "unlock")
            if saved.get("staff_added") and staff:
                staff_perms = ctx.channel.overwrites_for(staff)
                if staff_perms.send_messages is True:
                    staff_perms.send_messages = None
                    await ctx.channel.set_permissions(staff, overwrite=None if staff_perms.is_empty() else staff_perms, reason=who + "unlock")
        except discord.HTTPException as e:
            text = "I couldn't restore this channel's permissions. The saved copy is kept, so try `/unlock` again."
            if isinstance(e, discord.Forbidden):
                text += " My role may be too low."
            await reply(ctx, make_embed("❌ Unlock failed", text, RED), private=True)
            return
        locks.pop(cid, None)
        embed = make_embed("🔓 Channel unlocked", "Everyone can talk again.", GREEN)
        if not save_json(LOCK_FILE, locks):
            embed.description += "\n⚠️ The channel is unlocked, but I couldn't update my saved lock list."

    case_id = add_mod_case(
        ctx.guild, ctx.author, "Channel lock" if locked else "Channel unlock", None,
        reason if locked else "Channel unlocked",
        details=ctx.channel.mention,
    )
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    await log(ctx.guild, embed.title, "Case: #" + str(case_id or "not saved") + "\n" + ctx.channel.mention + " by " + ctx.author.mention + ("\nReason: " + reason if locked else ""))


# ---------- WARNINGS ----------
WARN_FILE = "warns.json"
warns = load_json(WARN_FILE, create_if_missing=True)  # {guild_id: {user_id: [{"by":..., "reason":..., "time":...}]}}


def user_warn_list(guild_id, user_id, create=False):
    """Get a member's warning list, fixing broken data instead of crashing."""
    g = warns.get(str(guild_id))
    if not isinstance(g, dict):
        if not create:
            return []
        g = warns[str(guild_id)] = {}
    lst = g.get(str(user_id))
    if not isinstance(lst, list):
        if not create:
            return []
        lst = g[str(user_id)] = []
    return lst


def warn_line(i, w):
    reason = str(w.get("reason", "No reason"))[:350]
    by = w.get("by")
    when = w.get("time")
    text = "**" + str(i) + ".** " + reason
    if isinstance(by, int) and not isinstance(by, bool) or (isinstance(by, str) and by.isascii() and by.isdigit()):
        text += " — <@" + str(by) + ">"
    if isinstance(when, (int, float)) and not isinstance(when, bool):
        text += " <t:" + str(int(when)) + ":R>"
    return text


@bot.hybrid_command(description="Warn a member")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def warn(ctx, member: discord.Member, *, reason: str = "No reason"):
    reason = reason[:400]
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't warn", problem, RED), private=True)
        return
    user_warns = user_warn_list(ctx.guild.id, member.id, create=True)
    user_warns.append({"by": ctx.author.id, "reason": reason, "time": int(time.time())})
    if not save_json(WARN_FILE, warns):
        user_warns.pop()
        await reply(ctx, make_embed("❌ Warning not saved", SAVE_FAILED, RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Warn", member, reason)
    embed = make_embed("⚠️ Member warned", member.mention + " now has **" + str(len(user_warns)) + "** warning(s).", GOLD)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    embed.add_field(name="Case", value="#" + str(case_id) if case_id else "Not saved ⚠️")
    await reply(ctx, embed)
    try:
        await member.send(embed=make_embed("⚠️ You were warned in " + ctx.guild.name, "Reason: " + reason, GOLD))
    except discord.HTTPException:
        pass  # their DMs are closed
    await log(ctx.guild, "⚠️ Warn", "Case: #" + str(case_id or "not saved") + "\n" + member.mention + " (warning #" + str(len(user_warns)) + ")\nBy: " + ctx.author.mention + "\nReason: " + reason, GOLD)


@bot.hybrid_command(description="See a member's warnings")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def warnings(ctx, member: discord.Member):
    good = [w for w in user_warn_list(ctx.guild.id, member.id) if isinstance(w, dict)]
    total = len(good)
    start = max(0, total - 10)
    header = "*Showing last 10 of " + str(total) + " warnings*\n\n" if total > 10 else ""
    lines = []
    used = len(header)
    for i, w in enumerate(good[start:]):
        line = warn_line(start + i + 1, w)
        if used + len(line) + 1 > 4000:
            lines.append("*(truncated — too long to display all)*")
            break
        lines.append(line)
        used += len(line) + 1
    desc = (header + "\n".join(lines)) if lines else "No warnings. 🎉"
    embed = make_embed("⚠️ Warnings for " + member.display_name, desc, GOLD)
    await reply(ctx, embed, private=True)


@bot.hybrid_command(description="Delete one warning by its number")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def delwarn(ctx, member: discord.Member, number: int):
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't do that", problem, RED), private=True)
        return
    user_warns = user_warn_list(ctx.guild.id, member.id)
    good_indices = [idx for idx, w in enumerate(user_warns) if isinstance(w, dict)]
    if number < 1 or number > len(good_indices):
        await reply(ctx, make_embed("❌ Invalid warning number", member.mention + " has **" + str(len(good_indices)) + "** warning(s). Use `/warnings` to see the numbers.", RED), private=True)
        return
    idx = good_indices[number - 1]
    removed = user_warns.pop(idx)
    if not save_json(WARN_FILE, warns):
        user_warns.insert(idx, removed)
        await reply(ctx, make_embed("❌ Not removed", SAVE_FAILED, RED), private=True)
        return
    reason = str(removed.get("reason", "No reason"))[:200]
    case_id = add_mod_case(ctx.guild, ctx.author, "Delete warning", member, "Removed warning #" + str(number) + ": " + reason)
    await reply(ctx, make_embed("✅ Warning removed", "Removed warning **#" + str(number) + "** from " + member.mention + ":\n> " + reason + "\nCase: **#" + str(case_id or "not saved") + "**", GREEN), private=True)
    await log(ctx.guild, "✅ Warning deleted", "Case: #" + str(case_id or "not saved") + "\n" + member.mention + " (warning #" + str(number) + ")\nBy: " + ctx.author.mention + "\nOriginal reason: " + reason, GREEN)


@bot.hybrid_command(description="Remove all of a member's warnings")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def clearwarns(ctx, member: discord.Member):
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't do that", problem, RED), private=True)
        return
    g = warns.get(str(ctx.guild.id))
    old = g.pop(str(member.id), None) if isinstance(g, dict) else None
    if not save_json(WARN_FILE, warns):
        if old is not None:
            g[str(member.id)] = old
        await reply(ctx, make_embed("❌ Not cleared", SAVE_FAILED, RED), private=True)
        return
    case_id = add_mod_case(ctx.guild, ctx.author, "Clear warnings", member, "All warnings removed")
    await reply(ctx, make_embed("✅ Warnings cleared", member.mention + " has a clean record.\nCase: **#" + str(case_id or "not saved") + "**", GREEN), private=True)
    await log(ctx.guild, "✅ Warnings cleared", "Case: #" + str(case_id or "not saved") + "\n" + member.mention + "\nBy: " + ctx.author.mention, GREEN)


async def remove_old_panel(channel, title):
    """Delete the bot's previous panel with this title in the channel, so there's only one."""
    try:
        async for msg in channel.history(limit=200):
            if msg.author == bot.user and msg.embeds and msg.embeds[0].title == title:
                try:
                    bot_deleted.add(msg.id)
                    await msg.delete()
                except discord.HTTPException:
                    pass  # skip this one, keep checking the rest
    except discord.HTTPException:
        pass  # can't read history here


# ---------- VERIFICATION ----------
class VerifyView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify", emoji="✅", style=discord.ButtonStyle.green, custom_id="verify")
    async def verify(self, interaction, button):
        # Old panels: Bloxlink gives Member now, so send people there instead of granting it here.
        await interaction.response.send_message(embed=make_embed("✅ Verify", "Link your Roblox account here: https://blox.link/verify/" + str(interaction.guild.id), GREEN), ephemeral=True)


@bot.hybrid_command(description="Post the verify button (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def verifypanel(ctx):
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    embed = make_embed(
        "✅ Verification",
        "Welcome to **" + ctx.guild.name + "**!\n\nClick **Verify** below and link your Roblox account to unlock the server.",
        GREEN,
    )
    if ctx.guild.icon:
        embed.set_thumbnail(url=ctx.guild.icon.url)
    # Bloxlink gives the Member role; a link button needs no add_view.
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="Verify", emoji="✅", url="https://blox.link/verify/" + str(ctx.guild.id)))
    await remove_old_panel(ctx.channel, embed.title)
    try:
        await ctx.channel.send(embed=embed, view=view)
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't post the panel in this channel.", RED), private=True)
        return
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)


# ---------- PING ROLES ----------
PING_ROLES = {
    "pingrole:ann": "Announcements 📢",
    "pingrole:upd": "Updates 🛠️",
    "pingrole:evt": "Events 🎉",
    "pingrole:gaw": "Giveaways 🎉",
}


class LeaveRoleView(SafeView):
    def __init__(self, role):
        super().__init__(timeout=30)
        self.role = role
        self.interaction = None

    async def on_timeout(self):
        if self.interaction:
            try:
                await self.interaction.edit_original_response(
                    embed=make_embed(
                        "⏰ Timed out",
                        "You still have the **" + self.role.name + "** role.",
                        GOLD
                    ),
                    view=None
                )
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Yes, remove", emoji="🗑️", style=discord.ButtonStyle.red)
    async def leave(self, interaction, button):
        self.stop()

        if self.role not in interaction.user.roles:
            await interaction.response.edit_message(
                embed=make_embed("ℹ️ Already removed", "You no longer have this role.", GOLD),
                view=None
            )
            return

        try:
            await interaction.user.remove_roles(
                self.role,
                reason="Ping role opt-out"
            )
        except discord.Forbidden:
            await interaction.response.edit_message(
                embed=make_embed("❌ Error", "I can't remove this role. Tell an admin.", RED),
                view=None
            )
            return
        except discord.HTTPException:
            await interaction.response.edit_message(
                embed=make_embed("❌ Error", "Discord couldn't remove the role. Try again.", RED),
                view=None
            )
            return

        await interaction.response.edit_message(
            embed=make_embed(
                "🔔 Ping roles",
                "You've removed **" + self.role.name + "**.",
                GREEN
            ),
            view=None
        )

    @discord.ui.button(label="Stay", emoji="✅", style=discord.ButtonStyle.grey)
    async def stay(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(
            embed=make_embed(
                "🔔 Ping roles",
                "You're keeping **" + self.role.name + "**. Good choice!",
                GREEN
            ),
            view=None
        )


class PingRolesView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        for cid, name in PING_ROLES.items():
            button = discord.ui.Button(
                label=name,
                style=discord.ButtonStyle.blurple,
                custom_id=cid
            )
            button.callback = self.toggle
            self.add_item(button)

    async def toggle(self, interaction):
        name = PING_ROLES[interaction.data["custom_id"]]
        role = discord.utils.get(interaction.guild.roles, name=name)

        if role is None:
            await tell(interaction, "The " + name + " role doesn't exist. Tell an admin.")
            return

        has = role in interaction.user.roles

        if has:
            view = LeaveRoleView(role)
            await interaction.response.send_message(
                embed=make_embed(
                    "⚠️ Remove this role?",
                    "Are you sure you want to remove **" + name + "**?\n\n"
                    "You will no longer receive notifications for this role.",
                    GOLD
                ),
                view=view,
                ephemeral=True
            )
            view.interaction = interaction
            return

        try:
            await interaction.user.add_roles(role, reason="Ping role button")
        except discord.Forbidden:
            await tell(interaction, "My role is below " + name + ". Tell an admin to move my role higher.")
            return
        except discord.HTTPException:
            await tell(interaction, "Discord couldn't give you this role. Try again.")
            return

        await interaction.response.send_message(
            embed=make_embed("🔔 Ping roles", "Added " + name + "!", GREEN),
            ephemeral=True
        )


@bot.hybrid_command(description="Post the ping-role buttons (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def rolespanel(ctx):
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    embed = make_embed(
        "🔔 Ping roles",
        "Click a button to get or remove pings.\n\n"
        "📢 **Announcements** — big news\n"
        "🛠️ **Updates** — game updates\n"
        "🎉 **Events** — events and event announcements\n"
        "🎁 **Giveaways** — giveaway announcements",
        BLUE,
    )
    await remove_old_panel(ctx.channel, embed.title)
    try:
        await ctx.channel.send(embed=embed, view=PingRolesView())
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't post the panel in this channel.", RED), private=True)
        return
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)


# ---------- TICKETS ----------
opening_tickets = set()  # (guild_id, user_id) whose ticket is being made right now (stops double clicks)
closing_tickets = set()  # channel IDs currently being closed
TICKET_DELIVERIES_FILE = "ticket_transcript_deliveries.json"
ticket_transcript_deliveries = load_json(TICKET_DELIVERIES_FILE, create_if_missing=True)  # channel IDs whose transcript was already posted

TICKET_TYPES = {
    "bug": ("🐛 Bug Report", "Report a bug or glitch"),
    "report": ("🚨 Player Report", "Report a rule-breaker or exploiter"),
    "appeal": ("⚖️ Ban Appeal", "Appeal a punishment"),
    "help": ("❓ General Support", "Questions or anything else"),
}


TICKET_PRIORITY = {"high": "🔴", "medium": "🟡", "low": "🟢"}  # shown at the front of the ticket channel name
TICKET_DEFAULT_PRIORITY = {"report": "high", "bug": "medium", "appeal": "medium", "help": "low"}
CATEGORY_CHANNEL_LIMIT = 50  # Discord's max channels per category


def ticket_base_name(name):
    """'🔴ticket-123' -> 'ticket-123'."""
    for emoji in TICKET_PRIORITY.values():
        if name.startswith(emoji):
            return name[len(emoji):]
    return name


def is_ticket_category(guild, category):
    """The support category, or its overflow '<name> 2' copy."""
    main = ticket_category(guild)
    return category is not None and main is not None and category.id in (main.id, getattr(overflow_category(guild, main), "id", None))


def overflow_category(guild, main):
    return discord.utils.get(guild.categories, name=main.name + " 2")


def _digits(text):
    text = text.strip()
    return int(text) if text.isascii() and text.isdigit() else None


def ticket_category(guild):
    """Return the support category, preferring a stable ID over its display name.

    If the name was changed and no ID is configured, infer the category only when
    all recognisable existing tickets point to the same category. Otherwise fail
    safely instead of creating a replacement category.
    """
    if TICKET_CATEGORY_ID:
        return discord.utils.get(guild.categories, id=TICKET_CATEGORY_ID)
    category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
    if category is not None:
        return category
    existing_categories = {
        channel.category_id for channel in guild.text_channels
        if ticket_owner(channel) is not None and channel.category_id is not None
    }
    if len(existing_categories) == 1:
        return discord.utils.get(guild.categories, id=next(iter(existing_categories)))
    return None


def ticket_owner(channel):
    """Return the creator ID for a recognisable bot ticket, independent of category name.

    Tickets are identified by their ticket-<ID> channel name and matching ID in the
    topic. This means renaming or moving the support category does not make existing
    tickets invisible to duplicate prevention, /add, /remove, or XP exclusion.
    """
    name = ticket_base_name(channel.name) if isinstance(channel, discord.TextChannel) else ""
    if not name.startswith("ticket-"):
        return None
    name_id = _digits(name[7:])
    if name_id is None:
        return None
    topic = channel.topic or ""
    match = re.search(r"(?:^|\|\s)ID:\s*(\d+)(?:$|\s)", topic)
    if not match:
        # topic edited by staff: still a ticket if it sits in the ticket category
        cat = channel.category  # no ticket_category() here: it calls ticket_owner (recursion)
        main = TICKET_CATEGORY_ID if TICKET_CATEGORY_ID else None
        in_cat = cat is not None and (cat.id == main if main else cat.name == TICKET_CATEGORY or cat.name == TICKET_CATEGORY + " 2")
        if cat is not None and main and not in_cat:
            parent = channel.guild.get_channel(main)
            in_cat = parent is not None and cat.name == parent.name + " 2"
        return name_id if in_cat else None
    topic_id = _digits(match.group(1))
    return name_id if topic_id == name_id else None


async def audit_ticket_channels(guild):
    """Report ticket-like channels needing staff attention; never edits/deletes them."""
    category = ticket_category(guild)
    problems = []
    if category is None:
        configured = ("ID " + str(TICKET_CATEGORY_ID)) if TICKET_CATEGORY_ID else repr(TICKET_CATEGORY)
        problems.append("Configured support category was not found (" + configured + "). New tickets will be disabled until it is fixed.")
    for channel in guild.text_channels:
        looks_like_ticket = ticket_base_name(channel.name).startswith("ticket-")
        owner_id = ticket_owner(channel)
        if looks_like_ticket and owner_id is None:
            problems.append(channel.mention + " looks like a ticket but its name/topic owner IDs are missing or inconsistent.")
        elif owner_id is not None and category is not None and not is_ticket_category(guild, channel.category):
            problems.append(channel.mention + " is a valid ticket for <@" + str(owner_id) + "> but is outside the configured support category.")
    if problems:
        summary = "Startup ticket audit found " + str(len(problems)) + " item(s):\n" + "\n".join("• " + item for item in problems[:15])
        if len(problems) > 15:
            summary += "\n• ...and " + str(len(problems) - 15) + " more."
        print("TICKET AUDIT |", guild.name, "|", summary)
        await log(guild, "⚠️ Ticket startup audit", summary, GOLD)


def find_existing_ticket(guild, user_id):
    return discord.utils.find(lambda c: ticket_owner(c) == user_id, guild.text_channels)


def can_close(interaction):
    """Ticket creator, Staff or admins can close."""
    if is_staff(interaction.user):
        return True
    return ticket_owner(interaction.channel) == interaction.user.id


NO_CLOSE = "Only the ticket creator, Staff or an admin can close this."


TRANSCRIPT_DIR = "transcripts"  # local backup copy of every transcript
TRANSCRIPT_DAYS = 30  # local copies older than this are deleted (the log channel keeps the real one)


MAX_TRANSCRIPT_BYTES = 8_500_000  # conservative upload ceiling, below Discord's usual 10 MB base limit


async def build_transcript(channel, closed_by):
    """Build a bounded transcript, retaining the newest messages if it must be trimmed.
    Returns (bytes, history_complete, was_truncated)."""
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    header_lines = [
        "Ticket Transcript: #" + channel.name,
        "Topic: " + (channel.topic or "None"),
        "Closed by: " + str(closed_by) + " (" + str(closed_by.id) + ")",
        "Closed at: " + now,
        "-" * 50,
    ]
    header = "\n".join(header_lines) + "\n"
    footer_reserve = 1500  # room for trim/history warnings and the final message count
    body_limit = max(1024, MAX_TRANSCRIPT_BYTES - len(header.encode("utf-8")) - footer_reserve)
    entries = collections.deque()
    body_bytes = 0
    complete = True
    truncated = False
    count = 0

    try:
        async for msg in channel.history(limit=None, oldest_first=True):
            count += 1
            ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            message_text = msg.content or ""
            if msg.embeds and not message_text:
                titles = [e.title for e in msg.embeds if e.title]
                if titles:
                    message_text = "[Embed: " + ", ".join(titles) + "]"
            if msg.attachments:
                attachment_text = ", ".join(a.url for a in msg.attachments)
                message_text = (message_text + " " if message_text else "") + "[Attachments: " + attachment_text + "]"

            entry = "[" + ts + "] " + str(msg.author) + " (" + str(msg.author.id) + "): " + (message_text or "[empty]")
            entry_bytes = (entry + "\n").encode("utf-8")
            if len(entry_bytes) > body_limit:
                marker = " …[message text shortened to fit transcript]..."
                allowance = max(0, body_limit - len((marker + "\n").encode("utf-8")))
                shortened = entry_bytes[:allowance].decode("utf-8", errors="ignore")
                entry = shortened + marker
                entry_bytes = (entry + "\n").encode("utf-8")
                truncated = True

            while entries and body_bytes + len(entry_bytes) > body_limit:
                removed = entries.popleft()
                body_bytes -= len((removed + "\n").encode("utf-8"))
                truncated = True

            if body_bytes + len(entry_bytes) <= body_limit:
                entries.append(entry)
                body_bytes += len(entry_bytes)
            else:
                truncated = True

    except discord.HTTPException as e:
        complete = False
        warning = "[WARNING: INCOMPLETE TRANSCRIPT. Reading history failed after " + str(count) + " messages: " + repr(e) + "]"
    else:
        warning = None

    footer_lines = []
    if truncated:
        footer_lines.append("[NOTE: Transcript exceeded the upload size limit. Older messages and/or oversized message text were shortened.]")
    if warning:
        footer_lines.append(warning)
    footer_lines.extend(["-" * 50, str(count) + " message(s)" + ("" if complete else " (INCOMPLETE)") + (" (TRIMMED)" if truncated else "")])

    data = (header + ("\n".join(footer_lines[:1]) + "\n" if footer_lines and truncated else "")
            + "\n".join(entries) + ("\n" if entries else "")
            + ("\n".join(footer_lines[1:] if truncated else footer_lines) + "\n"))
    encoded = data.encode("utf-8")
    # Final guard for unusual long metadata/warnings; preserve the header and newest tail.
    if len(encoded) > MAX_TRANSCRIPT_BYTES:
        truncated = True
        prefix = header.encode("utf-8") + b"[Transcript shortened to remain within upload limit.]\n"
        room = max(0, MAX_TRANSCRIPT_BYTES - len(prefix))
        suffix = encoded[-room:].decode("utf-8", errors="ignore").encode("utf-8") if room else b""
        encoded = prefix + suffix
    return encoded, complete, truncated


def backup_transcript(name, data):
    """Save a copy on the host's disk. Returns the path, or None if it failed."""
    try:
        os.makedirs(TRANSCRIPT_DIR, exist_ok=True)
        path = os.path.join(TRANSCRIPT_DIR, name + "-" + str(int(time.time())) + ".txt")
        with open(path, "wb") as f:
            f.write(data)
    except OSError as e:
        print("WARNING: couldn't back up transcript -", repr(e))
        return None
    cutoff = time.time() - TRANSCRIPT_DAYS * 86400
    for old in os.listdir(TRANSCRIPT_DIR):
        old = os.path.join(TRANSCRIPT_DIR, old)
        try:
            if old.endswith(".txt") and os.path.getmtime(old) < cutoff:
                os.remove(old)
        except OSError:
            pass  # e.g. two tickets closing at once both deleting the same file
    return path


class ConfirmCloseView(SafeView):
    def __init__(self):
        super().__init__(timeout=30)
        self.interaction = None  # the one that showed this prompt, so it can be tidied when it expires

    async def on_timeout(self):
        if self.interaction:
            try:
                await self.interaction.edit_original_response(embed=make_embed("⏰ Timed out", "The ticket stays open. Click **Close Ticket** again if you still want to close it."), view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Yes, close it", emoji="🔒", style=discord.ButtonStyle.red)
    async def confirm(self, interaction, button):
        if not can_close(interaction):
            await interaction.response.edit_message(embed=make_embed("❌ Not allowed", NO_CLOSE, RED), view=None)
            return
        cid = interaction.channel.id
        self.stop()  # stops the timeout from overwriting the result
        if cid in closing_tickets:
            await interaction.response.edit_message(embed=make_embed("🔒 Closing ticket...", "This ticket is already being closed.", RED), view=None)
            return
        closing_tickets.add(cid)
        try:
            await interaction.response.edit_message(embed=make_embed("🔒 Closing ticket...", "Saving transcript and deleting channel...", RED), view=None)
            name = interaction.channel.name

            async def keep_open(title, text):
                try:
                    await interaction.followup.send(embed=make_embed(title, text, RED), ephemeral=True)
                except discord.HTTPException:
                    pass

            # 1) build the transcript and keep a local copy
            data, complete, truncated = await build_transcript(interaction.channel, interaction.user)
            if not complete:
                await keep_open("❌ Ticket kept open", "I couldn't read the full message history, so I didn't delete anything. "
                                "Check I have **Read Message History** here, then try closing again.")
                return
            backup_transcript(name, data)
            # 2) deliver the bounded transcript; only delete the ticket if the log upload worked
            marker = "Ticket ID: " + str(interaction.channel.id)
            note = "#" + name + " closed by " + interaction.user.mention + "\n" + marker
            if truncated:
                note += "\n⚠️ Transcript was trimmed to fit the upload limit; the newest messages were retained."
            # If transcript upload succeeded but channel deletion failed last time,
            # don't upload the same transcript again on the next close attempt.
            log_channel = find_channel(interaction.guild, LOG_CHANNEL_ID, LOG_CHANNEL)
            channel_key = str(interaction.channel.id)
            redo = ticket_transcript_deliveries.get(channel_key) == "redo"
            already_delivered = channel_key in ticket_transcript_deliveries and not redo
            if not already_delivered and not redo and log_channel is not None:
                # Fallback if the process stopped between Discord upload and local state save.
                try:
                    async for previous in log_channel.history(limit=200):
                        if previous.author == bot.user and any(
                            embed.title == "🔒 Ticket closed" and marker in (embed.description or "")
                            for embed in previous.embeds
                        ):
                            already_delivered = True
                            ticket_transcript_deliveries[channel_key] = int(time.time())
                            save_json(TICKET_DELIVERIES_FILE, ticket_transcript_deliveries)
                            break
                except discord.HTTPException:
                    pass
            if already_delivered:
                delivered = True
            else:
                file = discord.File(io.BytesIO(data), filename="transcript-" + name + ".txt")
                delivered = await log(interaction.guild, "🔒 Ticket closed", note, file=file)
                if delivered:
                    ticket_transcript_deliveries[channel_key] = int(time.time())
                    if not save_json(TICKET_DELIVERIES_FILE, ticket_transcript_deliveries):
                        print("WARNING: transcript delivery succeeded but its local deduplication marker could not be saved for", channel_key)
            if not delivered:
                await keep_open("❌ Ticket kept open", "I couldn't post the transcript in the log channel (it's missing, or I can't send "
                                "files there), so I didn't delete this ticket. Ask an admin to fix the log channel, then close again.")
                return
            # 3) now it's safe to delete
            try:
                await interaction.channel.delete(reason="Ticket closed by " + str(interaction.user))
            except discord.NotFound:
                return  # already deleted
            except discord.Forbidden:
                ticket_transcript_deliveries[channel_key] = "redo"  # re-upload next close: chat may continue
                save_json(TICKET_DELIVERIES_FILE, ticket_transcript_deliveries)
                try:
                    await interaction.followup.send(embed=make_embed("❌ Missing permission", "I can't delete this channel. Give me **Manage Channels**, then click **Close Ticket** again.", RED), ephemeral=True)
                except discord.HTTPException:
                    pass
                return
            except discord.HTTPException:
                ticket_transcript_deliveries[channel_key] = "redo"  # re-upload next close: chat may continue
                save_json(TICKET_DELIVERIES_FILE, ticket_transcript_deliveries)
                try:
                    await interaction.followup.send(embed=make_embed("❌ Couldn't close", "Discord had a problem. Click **Close Ticket** again to retry.", RED), ephemeral=True)
                except discord.HTTPException:
                    pass
                return
        finally:
            closing_tickets.discard(cid)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(embed=make_embed("Cancelled", "The ticket stays open."), view=None)


class CloseView(SafeView):
    def __init__(self, claimed=False):
        super().__init__(timeout=None)
        if claimed:
            self.claim.label = "Claimed"
            self.claim.style = discord.ButtonStyle.green
            self.claim.disabled = True

    @discord.ui.button(label="Claim Ticket", emoji="✋", style=discord.ButtonStyle.blurple, custom_id="claim_ticket")
    async def claim(self, interaction, button):
        if not is_staff(interaction.user):
            await interaction.response.send_message(embed=make_embed("❌ Not allowed", "Only Staff or admins can claim tickets.", RED), ephemeral=True)
            return
        msg = interaction.message
        embed = msg.embeds[0].copy() if msg and msg.embeds else make_embed("🎫 Ticket opened")
        if any(f.name == "Claimed by" for f in embed.fields):
            await interaction.response.send_message(embed=make_embed("Already claimed", "This ticket has already been claimed.", GOLD), ephemeral=True)
            return
        embed.add_field(name="Claimed by", value=interaction.user.mention, inline=True)
        await interaction.response.edit_message(embed=embed, view=CloseView(claimed=True))
        try:
            await interaction.channel.send(embed=make_embed("✋ Ticket claimed", interaction.user.mention + " is now handling this ticket.", GREEN))
        except discord.HTTPException:
            pass
        await log(interaction.guild, "✋ Ticket claimed", interaction.channel.mention + " claimed by " + interaction.user.mention)

    @discord.ui.button(label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.red, custom_id="close_ticket")
    async def close(self, interaction, button):
        if not can_close(interaction):
            await interaction.response.send_message(embed=make_embed("❌ Not allowed", NO_CLOSE, RED), ephemeral=True)
            return
        view = ConfirmCloseView()
        await interaction.response.send_message(
            embed=make_embed("Close this ticket?", "A transcript will be saved to logs and this channel will be deleted.", RED),
            view=view,
            ephemeral=True,
        )
        view.interaction = interaction


async def create_ticket(interaction, guild, user, category_key, roblox_user, details):
    def fail(title, text):
        return interaction.followup.send(embed=make_embed(title, text, RED), ephemeral=True)

    existing = find_existing_ticket(guild, user.id)
    if existing:
        await fail("You already have a ticket", "Go to " + existing.mention)
        return

    staff = staff_role(guild)
    if staff is None:
        await fail("❌ Tickets not set up", "The **" + STAFF_ROLE + "** role doesn't exist. Tell an admin.")
        return
    if not guild.me.guild_permissions.manage_channels:
        await fail("❌ Missing permission", "I need **Manage Channels** to make tickets. Tell an admin.")
        return

    label = TICKET_TYPES.get(category_key, ("🎫 Support", ""))[0]
    priority = TICKET_DEFAULT_PRIORITY.get(category_key, "low")
    name = TICKET_PRIORITY[priority] + "ticket-" + str(user.id)

    # only the user, staff, and the bot can see the channel
    perms = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True, create_public_threads=False, create_private_threads=False),  # threads aren't in transcripts
        staff: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
    }
    try:
        category = ticket_category(guild)
        if category is None:
            configured = ("ID " + str(TICKET_CATEGORY_ID)) if TICKET_CATEGORY_ID else "**" + TICKET_CATEGORY + "**"
            await fail("❌ Support category not found", "I couldn't find the configured support category " + configured + ". I did not create a new category. Ask an admin to restore the category or update TICKET_CATEGORY_ID.")
            return
        if len(category.channels) >= CATEGORY_CHANNEL_LIMIT:  # full: use '<name> 2', made on first need
            extra = overflow_category(guild, category)
            if extra is None:
                extra = await guild.create_category(category.name + " 2", overwrites=category.overwrites, position=category.position + 1, reason="Support category full")
            if len(extra.channels) >= CATEGORY_CHANNEL_LIMIT:
                await fail("❌ Tickets full", "All " + str(CATEGORY_CHANNEL_LIMIT * 2) + " ticket slots are in use. Try again soon.")
                return
            category = extra
        topic = (label + " | Ticket for " + str(user) + " | ID: " + str(user.id))[:1024]
        channel = await guild.create_text_channel(name, category=category, overwrites=perms, topic=topic)
    except discord.Forbidden:
        await fail("❌ Missing permission", "I couldn't make the ticket channel. Tell an admin to check my permissions.")
        return
    except discord.HTTPException:
        await fail("❌ Couldn't create ticket", "Discord couldn't create the ticket channel (the support category may be full). Tell an admin.")
        return

    embed = make_embed(
        label,
        "Hi " + user.mention + "! Staff will reply soon.\nClick **Close Ticket** when you're done.",
    )
    embed.add_field(name="Opened by", value=user.mention, inline=True)
    embed.add_field(name="Priority", value=TICKET_PRIORITY[priority] + " " + priority.title(), inline=True)
    if roblox_user:
        embed.add_field(name="Roblox Username", value=roblox_user, inline=True)
    embed.add_field(name="Details", value=details[:1024], inline=False)
    try:
        await channel.send(content=user.mention + " " + staff.mention, embed=embed, view=CloseView())
    except discord.HTTPException:
        try:
            await channel.delete(reason="Ticket setup failed")
        except discord.HTTPException:
            await fail("❌ Ticket setup failed", "I made " + channel.mention + " but couldn't post in it. Ask Staff to delete it.")
            return
        await fail("❌ Ticket setup failed", "I couldn't post in the ticket channel, so I removed it. Try again or tell an admin.")
        return

    await interaction.followup.send(embed=make_embed("✅ Ticket created", channel.mention, GREEN), ephemeral=True)
    await log(guild, "🎫 Ticket opened", user.mention + " opened " + channel.mention + "\nCategory: " + label, GOLD)


class TicketModal(SafeModal):
    roblox_user = discord.ui.TextInput(label="Roblox username (optional)", required=False, max_length=50, placeholder="e.g. Builderman")
    details = discord.ui.TextInput(label="How can we help?", style=discord.TextStyle.paragraph, max_length=1000, placeholder="Describe your issue in as much detail as you can...")

    def __init__(self, category_key):
        label = TICKET_TYPES.get(category_key, ("Open Ticket", ""))[0]
        super().__init__(title=label[:45])
        self.category_key = category_key

    async def on_submit(self, interaction):
        guild = interaction.guild
        user = interaction.user
        key = (guild.id, user.id)
        if key in opening_tickets:
            await interaction.response.send_message(embed=make_embed("⏳ Hold on", "Your ticket is already being made.", GOLD), ephemeral=True)
            return
        opening_tickets.add(key)
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await create_ticket(interaction, guild, user, self.category_key, self.roblox_user.value.strip(), self.details.value.strip())
        finally:
            opening_tickets.discard(key)


class TicketCategorySelect(discord.ui.Select):
    def __init__(self):
        options = [discord.SelectOption(label=label, value=key, description=desc) for key, (label, desc) in TICKET_TYPES.items()]
        super().__init__(placeholder="Choose a ticket category...", options=options)

    async def callback(self, interaction):
        if self.view:
            self.view.stop()  # menu used: no "timed out" edit later
        await interaction.response.send_modal(TicketModal(self.values[0]))


class TicketCategoryView(SafeView):
    def __init__(self):
        super().__init__(timeout=60)
        self.interaction = None
        self.add_item(TicketCategorySelect())

    async def on_timeout(self):
        if self.interaction:
            try:
                await self.interaction.edit_original_response(embed=make_embed("⏰ Timed out", "Click **Open Ticket** again to start over.", GOLD), view=None)
            except discord.HTTPException:
                pass


class TicketView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.blurple, custom_id="open_ticket")
    async def open_ticket(self, interaction, button):
        guild = interaction.guild
        user = interaction.user
        if (guild.id, user.id) in opening_tickets:
            await interaction.response.send_message(embed=make_embed("⏳ Hold on", "Your ticket is already being made.", GOLD), ephemeral=True)
            return
        existing = find_existing_ticket(guild, user.id)
        if existing:
            await interaction.response.send_message(embed=make_embed("You already have a ticket", "Go to " + existing.mention, RED), ephemeral=True)
            return
        if staff_role(guild) is None:
            await interaction.response.send_message(embed=make_embed("❌ Tickets not set up", "The **" + STAFF_ROLE + "** role doesn't exist. Tell an admin.", RED), ephemeral=True)
            return
        if not guild.me.guild_permissions.manage_channels:
            await interaction.response.send_message(embed=make_embed("❌ Missing permission", "I need **Manage Channels** to make tickets. Tell an admin.", RED), ephemeral=True)
            return
        view = TicketCategoryView()
        await interaction.response.send_message(
            embed=make_embed("🎫 Open a Ticket", "Select the category that best fits your issue:", GOLD),
            view=view,
            ephemeral=True,
        )
        view.interaction = interaction


@bot.hybrid_command(name="tickets", description="Count open tickets by priority (staff)")
@commands.guild_only()
async def tickets(ctx):
    if not is_staff(ctx.author):
        await reply(ctx, make_embed("❌ Not allowed", "Only Staff or admins can see the ticket list.", RED), private=True)
        return
    groups = {level: [] for level in TICKET_PRIORITY}
    groups["none"] = []  # tickets opened before priorities existed
    for channel in ctx.guild.text_channels:
        if ticket_owner(channel) is not None:
            level = next((k for k, e in TICKET_PRIORITY.items() if channel.name.startswith(e)), "none")
            groups[level].append(channel.mention)
    total = sum(len(v) for v in groups.values())
    embed = make_embed("🎫 Open tickets: " + str(total), "" if total else "No open tickets. 🎉", BLUE)
    for level, chans in groups.items():
        if chans:
            name = (TICKET_PRIORITY[level] + " " + level.title()) if level in TICKET_PRIORITY else "⚪ No priority"
            text = " ".join(chans)
            embed.add_field(name=name + " (" + str(len(chans)) + ")", value=text if len(text) <= 1024 else text[:1000].rsplit(" ", 1)[0] + " …", inline=False)
    await reply(ctx, embed, private=True)


priority_renames = {}  # channel id -> recent rename times


@bot.hybrid_command(description="Set this ticket's priority (staff)")
@commands.guild_only()
@discord.app_commands.choices(level=[discord.app_commands.Choice(name=k.title(), value=k) for k in TICKET_PRIORITY])
async def priority(ctx, level: str):
    level = level.lower()
    if ticket_owner(ctx.channel) is None:
        await reply(ctx, make_embed("❌ Not a ticket", "Use this command inside a ticket channel.", RED), private=True)
        return
    if not is_staff(ctx.author):
        await reply(ctx, make_embed("❌ Not allowed", "Only Staff or admins can set ticket priority.", RED), private=True)
        return
    if level not in TICKET_PRIORITY:
        await reply(ctx, make_embed("❌ Unknown priority", "Use high, medium or low.", RED), private=True)
        return
    # Discord allows 2 renames per channel per 10 min; past that discord.py silently waits, so check first
    now = time.time()
    recent = [t for t in priority_renames.get(ctx.channel.id, []) if now - t < 600]
    if len(recent) >= 2:
        wait = int(600 - (now - recent[0])) // 60 + 1
        await reply(ctx, make_embed("⏳ Try later", "Discord only lets me rename a channel 2 times per 10 minutes. Try again in about " + str(wait) + " min.", GOLD), private=True)
        return
    priority_renames[ctx.channel.id] = recent + [now]
    try:
        await ctx.channel.edit(name=TICKET_PRIORITY[level] + ticket_base_name(ctx.channel.name))
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Couldn't rename", "Discord didn't accept the rename. Try again in a few minutes.", RED), private=True)
        return
    await reply(ctx, make_embed("Priority set", TICKET_PRIORITY[level] + " **" + level.title() + "** by " + ctx.author.mention, BLUE))
    await log(ctx.guild, "🎫 Ticket priority", ctx.channel.mention + " → " + level.title() + " by " + ctx.author.mention, BLUE)


@bot.hybrid_command(description="Add a member to this ticket (staff)")
@commands.guild_only()
async def add(ctx, member: discord.Member):
    if ticket_owner(ctx.channel) is None:
        await reply(ctx, make_embed("❌ Not a ticket", "Use this command inside a ticket channel.", RED), private=True)
        return
    if not is_staff(ctx.author):
        await reply(ctx, make_embed("❌ Not allowed", "Only Staff or admins can add members to a ticket.", RED), private=True)
        return
    try:
        await ctx.channel.set_permissions(member, view_channel=True, send_messages=True, attach_files=True, read_message_history=True)
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "I couldn't update permissions in this ticket.", RED), private=True)
        return
    await reply(ctx, make_embed("✅ Member added", member.mention + " was added to this ticket.", GREEN))
    await log(ctx.guild, "🎫 Member added to ticket", member.mention + " added to " + ctx.channel.mention + " by " + ctx.author.mention)


@bot.hybrid_command(description="Remove a member from this ticket (staff)")
@commands.guild_only()
async def remove(ctx, member: discord.Member):
    owner_id = ticket_owner(ctx.channel)
    if owner_id is None:
        await reply(ctx, make_embed("❌ Not a ticket", "Use this command inside a ticket channel.", RED), private=True)
        return
    if not is_staff(ctx.author):
        await reply(ctx, make_embed("❌ Not allowed", "Only Staff or admins can remove members from a ticket.", RED), private=True)
        return
    if member.id == owner_id or member == ctx.guild.me or is_staff(member):
        await reply(ctx, make_embed("❌ Can't remove", "You can't remove the ticket creator, Staff, or the bot.", RED), private=True)
        return
    try:
        await ctx.channel.set_permissions(member, overwrite=None)
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Error", "I couldn't update permissions in this ticket.", RED), private=True)
        return
    await reply(ctx, make_embed("✅ Member removed", member.mention + " was removed from this ticket.", GOLD))
    await log(ctx.guild, "🎫 Member removed from ticket", member.mention + " removed from " + ctx.channel.mention + " by " + ctx.author.mention)


@bot.hybrid_command(description="Post the ticket button (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def ticketpanel(ctx):
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    embed = make_embed(
        "🎫 Support",
        "Need help, found a bug or want to report someone?\n\nClick **Open Ticket** and pick a category to open a private channel with Staff.",
        GOLD,
    )
    await remove_old_panel(ctx.channel, embed.title)
    try:
        await ctx.channel.send(embed=embed, view=TicketView())
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't post the panel in this channel.", RED), private=True)
        return
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)


# ---------- RULES ----------
LINE = "━━━━━━━━━━━━━━━━━━━━"
RULES_PAGES = [
    ("📜 SERVER RULES",
     LINE + "\n**WELCOME TO OUR COMMUNITY!**\n"
     "Please read and follow the rules below to ensure a safe and enjoyable environment for everyone.\n\n"
     "**01 ・ 🤝 RESPECT EVERYONE**\n"
     "- Treat all members respectfully.\n"
     "- No harassment, bullying, discrimination or personal attacks.\n"
     "- Avoid unnecessary arguments and drama.\n\n"
     "**02 ・ 🚫 NO SPAM**\n"
     "- No message flooding, excessive mentions or emoji spam.\n"
     "- No unsolicited advertisements or self-promotion.\n"
     "- Keep voice channels free of disruption.\n\n"
     "**03 ・ 🔞 APPROPRIATE CONTENT**\n"
     "- No NSFW, explicit or disturbing content.\n"
     "- Keep usernames, avatars and statuses appropriate.\n\n"
     "*Please read the remaining rules below.*"),
    ("🔐 COMMUNITY GUIDELINES",
     LINE + "\n**04 ・ 🔒 PRIVACY & SECURITY**\n"
     "- Never share personal information without consent.\n"
     "- No doxxing, phishing, scams or malicious links.\n"
     "- Do not share private staff or development discussions.\n\n"
     "**05 ・ 📢 CHANNEL ETIQUETTE**\n"
     "- Use channels for their intended purposes.\n"
     "- Read channel descriptions before posting.\n"
     "- Keep discussions relevant.\n\n"
     "**06 ・ 🎮 GAME INTEGRITY**\n"
     "- No promoting cheats, exploits or malicious scripts.\n"
     "- Report bugs and exploits to the development team.\n"
     "- Do not abuse glitches or spread fake development information.\n\n"
     "*Staff guidelines and enforcement follow below.*"),
    ("🛡️ STAFF & ENFORCEMENT",
     LINE + "\n**07 ・ 🛡️ RESPECT STAFF**\n"
     "- Follow reasonable instructions from staff.\n"
     "- No impersonating staff or team members.\n"
     "- Disputes regarding moderation should be handled respectfully.\n\n"
     "**08 ・ ⚠️ NO MALICIOUS ACTIVITY**\n"
     "- No raid attempts or attempts to disrupt the server.\n"
     "- No exploiting bots or Discord vulnerabilities.\n\n"
     "**09 ・ 📌 DISCORD GUIDELINES**\n"
     "- Follow Discord's Terms of Service and Community Guidelines.\n\n"
     "**10 ・ ⚖️ RULE ENFORCEMENT**\n"
     "- Violations may result in warnings, mutes, kicks or bans.\n"
     "- Punishment evasion may result in further action.\n"
     "- Staff reserve the right to handle situations not explicitly covered above.\n\n"
     "**Thank you for being part of our community! ❤️**\n"
     "By participating in this server, you agree to follow these rules."),
]


def rules_embeds():
    out = []
    for title, text in RULES_PAGES:
        e = discord.Embed(title=title, description=text, color=BLUE, timestamp=discord.utils.utcnow())
        e.set_footer(text="Hero Rush · Rules")
        out.append(e)
    return out


@bot.hybrid_command(description="Post the server rules (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def rules(ctx):
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    await remove_old_panel(ctx.channel, RULES_PAGES[0][0])
    try:
        await ctx.channel.send(embeds=rules_embeds())
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Couldn't post", "I need **Send Messages** and **Embed Links** in this channel.", RED), private=True)
        return
    if ctx.interaction:
        await ctx.send("Rules posted.", ephemeral=True)


# ---------- SERVER & GAME INFO PANELS ----------
class GameInfoView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)
        if GAME_READY:
            self.add_item(discord.ui.Button(label="Play Game", emoji="🎮", url=GAME_LINK))
        if ROBLOX_GROUP_URL.startswith(("https://", "http://")):
            self.add_item(discord.ui.Button(label="Roblox Group", emoji="👥", url=ROBLOX_GROUP_URL))


GAME_PANEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gamepanel")
GAME_PANEL_TITLE = "⚡ HERO RUSH | GAMEPLAY GUIDE"
GAME_PANEL = [  # (title, text, image file in gamepanel/) — copied from the dev's webhook guide, keep spacing as is
    (GAME_PANEL_TITLE,
     "Welcome to HERO RUSH!\n\nEnter the battlefield, choose your favorite superhero, and compete against other players in fast-paced PvP combat. "
     "Every character has a unique set of abilities, so learn your moves, master your combos, and defeat the opposing team.\n\n"
     "### ⚔️ GAME MODES\n• 1v1 — Face off against another player.\n• 2v2 — Team up with a partner.\n• 3v3 — Fight alongside your team.",
     "guide.png"),
    ("🦸 CHOOSE YOUR HERO",
     "Before entering the battlefield, select your superhero!\n\nEvery character has a unique set of abilities, attacks, and fighting styles.\n\n"
     "Choose your fighter and get ready for battle!",
     "heroes.png"),
    ("⚔️ COMBAT CONTROLS",
     "Learn the controls and unleash your hero's abilities in battle!\n\n"
     "### 🥊 BASIC ATTACK\nLEFT CLICK — Punch opponents with your primary close-range attack.\nExample: Black Panther's slash. (Image 1)\n"
     "### ⚡ HERO ABILITIES\n[1] — Repulsor Blast\n[2] — Micro-Missiles\n[3] — Unibeam (Image 2 - Iron Man example)\n"
     "[E] — Character specific ability.\nFor example: AI Lock is available for Iron Man. Helps his missiles lock onto and home in on enemies.\n\n"
     "Other heroes may have different special abilities or no equivalent ability.\n\n"
     "Every hero has a unique set of attacks and abilities. Learn your character's moveset and master your fighting style!\n\n"
     "[Left Click] Black Panther Slash example:",
     "combat.png"),
    (None, "[3] Iron Man Unibeam example:", "unibeam.webp"),
    ("💨 MOBILITY GUIDE",
     "Movement is essential for dodging attacks, chasing opponents, and navigating the battlefield.\n\n"
     "### 🏃 DODGE\n[C] — Perform a quick dash in your direction of movement to evade attacks or close the distance between you and your opponent.\n\n"
     "### ✈️ FLIGHT\nCertain characters have special abilities such as flight.\nExample: Iron Man — [DOUBLE SPACE] Double-jump to take flight and move through the air.\n\n"
     "Master your movement to avoid enemy attacks and gain the advantage in battle!",
     "mobility.png"),
    ("🌩️ THE STORM",
     "The storm begins closing in after 3 minutes of gameplay!\n\nPlayers must stay within the safe zone as the storm approaches.\n\n"
     "### ⚠️ WATCH YOUR POSITION\nAvoid getting caught outside the safe zone and keep track of the storm as the match progresses.\n\n"
     "Stay inside the safe area to avoid the storm and keep fighting!",
     "storm.webp"),
]


def build_game_panel():
    """Returns (embeds, files). Files are re-opened each call because discord.File can only be sent once."""
    embeds, files = [], []
    for title, text, image in GAME_PANEL:
        embed = discord.Embed(title=title, description=text, color=discord.Color.from_rgb(0, 229, 255))  # cyan, no footer: matches the dev's guide
        embed.set_image(url="attachment://" + image)
        embeds.append(embed)
        files.append(discord.File(os.path.join(GAME_PANEL_DIR, image), filename=image))
    return embeds, files


@bot.hybrid_command(description="Post the game info panel (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def gamepanel(ctx):
    if ctx.interaction:
        await ctx.defer(ephemeral=True)
    try:
        embeds, files = build_game_panel()
    except OSError as e:
        await reply(ctx, make_embed("❌ Panel images missing", "Couldn't open a file in gamepanel/: " + str(e)[:200], RED), private=True)
        return
    await remove_old_panel(ctx.channel, "🎮 Game Info")  # the old one-embed panel
    await remove_old_panel(ctx.channel, GAME_PANEL_TITLE)
    try:
        await ctx.channel.send(embeds=embeds, files=files, view=GameInfoView())
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't post the panel here. I need **Embed Links** and **Attach Files**.", RED), private=True)
        return
    finally:
        for f in files:
            f.close()
    if ctx.interaction:
        await ctx.send("Game info panel posted.", ephemeral=True)


# ---------- LEVELS / XP ----------
XP_FILE = "levels.json"
XP_COOLDOWN = 60  # seconds between XP gains per user (stops spam farming)


def clean_levels(raw):
    """Keep only valid data shaped like {guild_id: {user_id: {"xp": int, "level": int}}}."""
    good = {}
    if not isinstance(raw, dict):
        return good
    for gid, users in raw.items():
        if not (str(gid).isascii() and str(gid).isdigit() and isinstance(users, dict)):
            continue  # also drops the old global format (user IDs at the top)
        for uid, d in users.items():
            if not (str(uid).isascii() and str(uid).isdigit()) or not isinstance(d, dict):
                continue
            xp, lvl = d.get("xp"), d.get("level")
            row = {"xp": xp, "level": lvl}
            for k in ("last", "game_start", "game_xp"):  # cooldown / game-limit timers
                v = d.get(k, 0)
                row[k] = max(0, v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0
            if (
                isinstance(xp, int) and not isinstance(xp, bool)
                and isinstance(lvl, int) and not isinstance(lvl, bool)
                and xp >= 0 and lvl >= 0
            ):
                good.setdefault(str(gid), {})[str(uid)] = row
    return good


def load_levels():
    return clean_levels(load_json(XP_FILE, create_if_missing=True))  # bad/missing file = start fresh, never crash


levels = load_levels()


def save_levels():
    # XP still counts in memory if this fails; the next successful save writes it
    return save_json(XP_FILE, levels)


def xp_needed(level):
    return (level + 1) * 100  # level 0->1 = 100 XP, 1->2 = 200 XP, ...


XP_SAVE_EVERY = 30  # seconds; chat XP is saved at most this often (game XP saves at once)
last_xp_save = 0


def xp_row(guild, member):
    return levels.setdefault(str(guild.id), {}).setdefault(str(member.id), {"xp": 0, "level": 0, "last": 0})


def add_xp(guild, member, amount, chat=False):
    """Give XP. Returns the new level if they levelled up, else None."""
    global last_xp_save
    data = xp_row(guild, member)
    data["xp"] += amount
    if chat:
        data["last"] = time.time()  # saved to file, so the cooldown survives restarts
    up = None
    while data["xp"] >= xp_needed(data["level"]):
        data["xp"] -= xp_needed(data["level"])
        data["level"] += 1
        up = data["level"]
    # shortcut: a crash or kill -9 (not a normal restart/stop) can lose up to XP_SAVE_EVERY seconds of chat XP
    if not chat or up or time.time() - last_xp_save >= XP_SAVE_EVERY:
        if save_levels():
            last_xp_save = time.time()
    return up


GAME_XP_LIMIT = 150   # max XP from games per player...
GAME_XP_WINDOW = 3600  # ...per hour (stops farming)


def game_xp(guild, member, amount):
    """Give game XP, capped per hour. Returns (xp actually given, new level or None)."""
    data = xp_row(guild, member)
    now = time.time()
    if now - data.get("game_start", 0) >= GAME_XP_WINDOW:
        data["game_start"], data["game_xp"] = now, 0
    given = max(0, min(amount, GAME_XP_LIMIT - data.get("game_xp", 0)))
    if given == 0:
        return 0, None
    data["game_xp"] = data.get("game_xp", 0) + given
    return given, add_xp(guild, member, given)


async def announce_level(channel, member, new_level):
    if not new_level:
        return
    embed = make_embed("🎉 Level up!", member.mention + " reached **level " + str(new_level) + "**!", GOLD)
    embed.set_thumbnail(url=member.display_avatar.url)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass
    asyncio.create_task(give_level_role(member, new_level))  # don't slow button replies


# level -> role name (must match the Discord role names exactly)
LEVEL_ROLES = {5: "Rookie 🌱", 10: "Sidekick 🦸", 25: "Hero ⚡", 50: "Legend 🔥", 75: "Mythic 👑", 100: "Immortal 🌌"}
level_role_locks = {}  # serialize role updates when a member levels up more than once quickly


def level_role_lock(member):
    key = (member.guild.id, member.id)
    lock = level_role_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        level_role_locks[key] = lock
    return lock


def level_role_name(level):
    reached = [lvl for lvl in LEVEL_ROLES if lvl <= level]
    return LEVEL_ROLES[max(reached)] if reached else None


async def give_level_role(member, level):
    """Give the highest level role reached and remove lower ones, without overlapping updates."""
    async with level_role_lock(member):
        current = levels.get(str(member.guild.id), {}).get(str(member.id), {})
        current_level = current.get("level", 0) if isinstance(current, dict) else 0
        effective_level = max(level, current_level) if isinstance(current_level, int) and not isinstance(current_level, bool) else level
        name = level_role_name(effective_level)
        role = name and discord.utils.get(member.guild.roles, name=name)
        if not role:
            return
        old = [r for r in member.roles if r.name in LEVEL_ROLES.values() and r != role]
        try:
            if role not in member.roles:
                await member.add_roles(role, reason="Level " + str(effective_level))
            if old:
                await member.remove_roles(*old, reason="New level role")
        except discord.HTTPException:
            print("WARNING: can't give level role", name, "- move my role above the level roles")


def xp_text(given, wanted):
    return "+" + str(given) + " XP" + (" (hourly game XP limit reached)" if given < wanted else "")


def guild_ranking(guild):
    """Leaderboard for this server only, current members only."""
    users = levels.get(str(guild.id), {})
    rows = [(uid, d) for uid, d in users.items() if guild.get_member(int(uid))]
    return sorted(rows, key=lambda x: (x[1]["level"], x[1]["xp"]), reverse=True)


def progress_bar(xp, needed, size=16):
    """Smooth bar using partial blocks, e.g. ██████▌░░░░ 42%"""
    parts = " ▏▎▍▌▋▊▉"
    frac = max(0.0, min(1.0, xp / needed))
    eighths = int(frac * size * 8)
    full, rest = divmod(eighths, 8)
    bar = "█" * full
    if full < size:
        bar += (parts[rest] if rest else "") + "░" * (size - full - (1 if rest else 0))
    return "`" + bar + "` " + str(int(frac * 100)) + "%"


async def scam_check(message):
    """Scam / phishing link filter (Staff and Admins are skipped). Returns True if the message was removed."""
    if not SCAM_FILTER or message.guild is None or message.author.bot or is_staff(message.author):
        return False
    reason = scam_reason(message.content)
    if not reason:
        return False
    bot_deleted.add(message.id)
    try:
        await message.delete()
    except discord.HTTPException:
        bot_deleted.discard(message.id)
        await log(message.guild, "⚠️ Scam link NOT removed", message.author.mention + " in " + message.channel.mention
                  + " · [jump](" + message.jump_url + ")\nReason: " + reason + "\nI couldn't delete it (missing Manage Messages?). Remove it by hand.", RED)
        return False
    try:
        await message.channel.send(
            embed=make_embed("🛡️ Link removed", message.author.mention + ", suspicious/scam links aren't allowed here.", RED),
            delete_after=8,
        )
    except discord.HTTPException:
        pass
    await log(
        message.guild,
        "🛡️ Scam link blocked",
        message.author.mention + " (" + str(message.author.id) + ") in " + message.channel.mention
        + "\nReason: " + reason
        + "\nMessage: ```" + defang(message.content).replace("```", "` ` `") + "```",
        RED,
    )
    return True


@bot.event
async def on_message_edit(before, after):
    if before.content != after.content:  # stops "post a clean message, then edit a scam link in"
        if not await scam_check(after):
            await log_edit(before, after)


@bot.event
async def on_message(message):
    if message.author.bot:
        return
    if message.guild is None:  # DMs: no XP, but ! commands still work
        await bot.process_commands(message)
        return

    if await scam_check(message):
        return
    parent_name = message.channel.parent.name if isinstance(message.channel, discord.Thread) and message.channel.parent else ""
    in_ticket = ticket_owner(message.channel) is not None or (
        isinstance(message.channel, discord.Thread) and ticket_owner(message.channel.parent) is not None)
    in_no_xp = (
        message.channel.name in NO_XP_CHANNELS or parent_name in NO_XP_CHANNELS
        or message.channel.id == BOT_COMMANDS_CHANNEL_ID
        or (isinstance(message.channel, discord.Thread) and message.channel.parent
            and message.channel.parent.id == BOT_COMMANDS_CHANNEL_ID)
    )

    data = levels.get(str(message.guild.id), {}).get(str(message.author.id), {})
    now = time.time()
    earns_xp = (
        len(message.content) >= MIN_XP_LENGTH
        and not message.content.startswith(bot.command_prefix)
        and not in_ticket
        and not in_no_xp
        and now - data.get("last", 0) >= XP_COOLDOWN
    )
    if earns_xp:
        new_level = add_xp(message.guild, message.author, random.randint(15, 25), chat=True)
        await announce_level(message.channel, message.author, new_level)

    await bot.process_commands(message)  # keeps ! commands working


def rank_card(avatar_png, name, level, xp, needed, position):
    """934x282 rank card PNG (BytesIO) with round avatar and XP bar."""
    from PIL import Image, ImageDraw, ImageFont
    W, H = 934, 282
    img = Image.new("RGB", (W, H), (35, 39, 42))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((12, 12, W - 12, H - 12), 24, fill=(47, 49, 54))
    av = Image.open(io.BytesIO(avatar_png)).convert("RGBA").resize((180, 180))
    mask = Image.new("L", (180, 180), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, 180, 180), fill=255)
    img.paste(av, (50, 51), mask)

    def font(size):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:  # Pillow < 10.1.0 fallback
            return ImageFont.load_default()

    d.text((270, 60), name[:20], font=font(44), fill="white")
    d.text((W - 50, 60), "#" + str(position) + "   LVL " + str(level), font=font(36), fill=(254, 231, 92), anchor="ra")
    d.text((W - 50, 150), str(xp) + " / " + str(needed) + " XP", font=font(26), fill=(185, 187, 190), anchor="ra")
    bar = (270, 190, W - 50, 230)
    d.rounded_rectangle(bar, 20, fill=(72, 75, 78))
    frac = max(0.0, min(1.0, xp / needed))
    if frac > 0:
        d.rounded_rectangle((bar[0], bar[1], max(bar[0] + 40, bar[0] + int((bar[2] - bar[0]) * frac)), bar[3]), 20, fill=(88, 101, 242))
    out = io.BytesIO()
    img.save(out, "PNG")
    out.seek(0)
    return out


@bot.hybrid_command(description="See your level (or someone else's)")
@commands.guild_only()
async def rank(ctx, member: discord.Member = None):
    member = member or ctx.author
    await ctx.defer()  # the card can take over Discord's 3 second limit
    data = levels.get(str(ctx.guild.id), {}).get(str(member.id), {"xp": 0, "level": 0})
    needed = xp_needed(data["level"])
    ids = [uid for uid, _ in guild_ranking(ctx.guild)]
    position = ids.index(str(member.id)) + 1 if str(member.id) in ids else "-"

    embed = make_embed("📊 " + member.display_name + "'s rank", color=GOLD)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Level", value=str(data["level"]))
    embed.add_field(name="XP", value=str(data["xp"]) + " / " + str(needed))
    embed.add_field(name="Rank", value="#" + str(position))
    embed.add_field(name="Progress", value=progress_bar(data["xp"], needed), inline=False)
    try:
        avatar = await member.display_avatar.replace(size=128, format="png").read()
        card = await asyncio.to_thread(rank_card, avatar, member.display_name, data["level"], data["xp"], needed, position)
        await ctx.send(file=discord.File(card, filename="rank.png"))
    except Exception:  # card is a bonus: fall back to the plain embed
        logging.exception("rank card failed")
        await reply(ctx, embed)


@bot.hybrid_command(description="Top 10 most active members")
@commands.guild_only()
async def leaderboard(ctx):
    top = guild_ranking(ctx.guild)[:10]
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, (uid, data) in enumerate(top):
        badge = medals[i] if i < 3 else "**" + str(i + 1) + ".**"
        lines.append(badge + " <@" + uid + "> — Level " + str(data["level"]) + " (" + str(data["xp"]) + " XP)")
    embed = make_embed("🏆 Leaderboard", "\n".join(lines) or "No one has XP yet. Start chatting!", GOLD)
    first = top and ctx.guild.get_member(int(top[0][0]))
    if first:
        embed.set_thumbnail(url=first.display_avatar.url)
    await reply(ctx, embed)


# ---------- GAMES ----------
# Backup questions, used if the trivia website is down.
TRIVIA = [
    ("What is Roblox's in-game currency called?", ["Robux", "Bloxcoins", "Tix", "Gems"], 0),
    ("What sound did Roblox characters famously make when they died?", ["Boom", "Oof", "Ouch", "Bonk"], 1),
    ("What do you call a game made of jumping obstacles?", ["Tycoon", "Simulator", "Obby", "RPG"], 2),
    ("Which block in Minecraft is needed to make a Nether portal?", ["Obsidian", "Bedrock", "Netherrack", "Stone"], 0),
    ("What is the best-selling video game of all time?", ["GTA V", "Tetris", "Minecraft", "Wii Sports"], 2),
    ("Who is Mario's brother?", ["Wario", "Luigi", "Toad", "Yoshi"], 1),
    ("In Among Us, what are the bad guys called?", ["Traitors", "Imposters", "Hunters", "Spies"], 1),
    ("What colour is Sonic the Hedgehog?", ["Red", "Green", "Blue", "Yellow"], 2),
    ("In Fortnite, what is the shrinking safe area called?", ["The Circle", "The Storm", "The Zone", "The Wall"], 1),
    ("Which company makes the PlayStation?", ["Microsoft", "Nintendo", "Sony", "Sega"], 2),
    ("What is the name of the hero in The Legend of Zelda?", ["Zelda", "Link", "Ganon", "Epona"], 1),
    ("How many players start a classic Battle Royale in Fortnite?", ["50", "64", "100", "150"], 2),
    ("What does 'GG' stand for?", ["Get Going", "Good Game", "Great Gamer", "Go Go"], 1),
    ("In Pokémon, what type is Pikachu?", ["Fire", "Water", "Electric", "Normal"], 2),
]
TRIVIA_XP = 10  # per correct answer
TRIVIA_FILE = "trivia.json"
TOPICS = {  # name -> Open Trivia DB category (None = any topic)
    "Anything": None, "General Knowledge": 9, "Video Games": 15, "Science": 17, "Computers": 18,
    "Maths": 19, "History": 23, "Geography": 22, "Sports": 21, "Movies": 11, "Music": 12,
    "Anime": 31, "Animals": 27,
}
trivia_best = load_json(TRIVIA_FILE, create_if_missing=True)  # {guild_id: {user_id: best_streak}}
BACKUP_TOPICS = ("Anything", "Video Games")  # the backup list is all gaming questions

http_session = None
trivia_lock = asyncio.Lock()
last_trivia_fetch = 0.0


async def get_http():
    global http_session
    if http_session is None or http_session.closed:
        http_session = aiohttp.ClientSession()
    return http_session


def valid_score(s):
    return isinstance(s, int) and not isinstance(s, bool) and s >= 0


async def fetch_questions(topic):
    """Get 10 questions from opentdb.com. Falls back to the backup list."""
    global last_trivia_fetch
    url = "https://opentdb.com/api.php?amount=10&type=multiple"
    if TOPICS.get(topic):
        url += "&category=" + str(TOPICS[topic])
    try:
        async with trivia_lock:
            # Open Trivia DB limits requests to 1 per 5 seconds per IP
            wait = 5.1 - (time.monotonic() - last_trivia_fetch)
            if wait > 0:
                await asyncio.sleep(wait)
            session = await get_http()
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=5)) as r:
                data = await r.json()
            last_trivia_fetch = time.monotonic()
        out = []
        for q in data.get("results", []):
            answers = [html.unescape(a) for a in q["incorrect_answers"]]
            correct = random.randint(0, 3)
            answers.insert(correct, html.unescape(q["correct_answer"]))
            out.append((html.unescape(q["question"]), answers, correct, q.get("difficulty", "")))
        if out:
            return out
    except Exception as e:
        print("Trivia API failed:", repr(e))
    if topic not in BACKUP_TOPICS:
        return []  # no backup questions for this topic
    return [(q, a, c, "") for q, a, c in random.sample(TRIVIA, len(TRIVIA))]


class TriviaGame(SafeView):
    def __init__(self, player, topic):
        super().__init__(timeout=20)
        self.player = player
        self.topic = topic
        self.streak = 0
        self.queue = []
        self.message = None
        self.xp = 0
        self.wanted = 0
        self.ended = False  # discord marks the view finished before on_timeout runs

    async def next_question(self):
        """Returns the question embed, or None if no questions could be loaded."""
        if not self.queue:
            self.queue = await fetch_questions(self.topic)
        if not self.queue:
            return None
        self.question, answers, self.correct, diff = self.queue.pop(0)
        self.qnum = getattr(self, "qnum", 0) + 1  # stops a double-click counting twice
        self.clear_items()
        for i, text in enumerate(answers):
            button = discord.ui.Button(label=text[:80], style=discord.ButtonStyle.blurple)
            button.callback = self.make_callback(i)
            self.add_item(button)
        info = "📚 " + self.topic + ("  ·  " + diff.title() if diff else "") + "  ·  🔥 Streak: **" + str(self.streak) + "**"
        return make_embed("🧠 Trivia", info + "\n\n**" + self.question + "**\n\n*20 seconds — one wrong answer ends it!*", GOLD)

    def make_callback(self, choice):
        q = self.qnum

        async def callback(interaction):
            if interaction.user != self.player:
                await interaction.response.send_message("Not your game! Use `/trivia`.", ephemeral=True)
                return
            if q != self.qnum or self.is_finished():  # old button / double-click
                await interaction.response.defer()
                return
            self.qnum += 1  # lock this question
            if choice == self.correct:
                self.streak += 1
                given, up = game_xp(interaction.guild, self.player, TRIVIA_XP)
                self.xp += given
                self.wanted += TRIVIA_XP
                await interaction.response.defer()
                await announce_level(interaction.channel, self.player, up)
                embed = await self.next_question()
                if self.ended or self.is_finished():  # timed out while fetching; on_timeout shows the end
                    return
                if embed is None:  # trivia site down mid-game
                    for b in self.children:
                        b.disabled = True
                    embed = self.end_embed("📭 Out of questions")
                try:
                    await interaction.edit_original_response(embed=embed, view=self)
                except discord.HTTPException:
                    pass
                return
            for i, b in enumerate(self.children):
                b.disabled = True
                b.style = discord.ButtonStyle.green if i == self.correct else (discord.ButtonStyle.red if i == choice else discord.ButtonStyle.grey)
            await interaction.response.edit_message(embed=self.end_embed("❌ Wrong!"), view=self)
        return callback

    def end_embed(self, title):
        self.ended = True
        self.stop()
        g = trivia_best.get(str(self.player.guild.id))
        if not isinstance(g, dict):
            g = trivia_best[str(self.player.guild.id)] = {}
        old = g.get(str(self.player.id), 0)
        if not valid_score(old):
            old = 0
        text = "Final streak: **" + str(self.streak) + "** (" + xp_text(self.xp, self.wanted) + ")"
        if self.streak > old:
            g[str(self.player.id)] = self.streak
            text += "\n🏅 **New personal best!**"
            if not save_json(TRIVIA_FILE, trivia_best):
                text += "\n⚠️ I couldn't save it to the leaderboard file, so it may be lost on restart."
        else:
            text += "\nYour best: **" + str(old) + "**"
        return make_embed(title, text, RED)

    async def on_timeout(self):
        if self.ended:
            return
        for b in self.children:
            b.disabled = True
        if self.message:
            try:
                await self.message.edit(embed=self.end_embed("⏰ Time's up!"), view=self)
            except discord.HTTPException:
                pass


@bot.hybrid_command(description="Endless trivia: keep going until you get one wrong")
@commands.guild_only()
@discord.app_commands.choices(topic=[discord.app_commands.Choice(name=t, value=t) for t in TOPICS])
async def trivia(ctx, *, topic: str = "Anything"):
    if topic not in TOPICS:
        topic = "Anything"
    await ctx.defer()
    questions = await fetch_questions(topic)  # load BEFORE the 20s game timer exists
    game = TriviaGame(ctx.author, topic)
    game.queue = questions
    embed = await game.next_question() if questions else None
    if game.is_finished():  # safety net: never send an already-expired game
        await ctx.send(embed=make_embed("❌ Trivia timed out", "Loading questions took too long. Try `/trivia` again.", RED))
        return
    if embed is None:
        await ctx.send(embed=make_embed("❌ Trivia unavailable", "I couldn't load **" + topic + "** questions right now. "
                                        "Try again soon, or pick **Video Games**.", RED))
        return
    game.message = await ctx.send(embed=embed, view=game)


@bot.hybrid_command(description="Best trivia streaks in this server")
@commands.guild_only()
async def triviatop(ctx):
    scores = trivia_best.get(str(ctx.guild.id))
    if not isinstance(scores, dict):
        scores = {}
    rows = [(u, s) for u, s in scores.items() if str(u).isascii() and str(u).isdigit() and valid_score(s) and ctx.guild.get_member(int(u))]
    top = sorted(rows, key=lambda x: x[1], reverse=True)[:10]
    medals = ["🥇", "🥈", "🥉"]
    lines = [(medals[i] if i < 3 else "**" + str(i + 1) + ".**") + " <@" + u + "> — 🔥 " + str(s) for i, (u, s) in enumerate(top)]
    await reply(ctx, make_embed("🧠 Trivia Leaderboard", "\n".join(lines) or "No streaks yet. Try `/trivia`!", GOLD))


async def disable_on_timeout(view, title, text):
    for b in view.children:
        b.disabled = True
    if view.message:
        try:
            await view.message.edit(embed=make_embed(title, text, BLUE), view=view)
        except discord.HTTPException:
            pass


class GuessModal(SafeModal, title="Guess the number"):
    number = discord.ui.TextInput(label="Your guess (1-50)", max_length=2)

    def __init__(self, game):
        super().__init__(timeout=60)
        self.game = game

    async def on_submit(self, interaction):
        if interaction.user.id != self.game.player.id:
            await interaction.response.send_message("Not your game! Use `/guess`.", ephemeral=True)
            return
        await self.game.check(interaction, self.number.value)


class GuessView(SafeView):
    TRIES = 6

    def __init__(self, player):
        super().__init__(timeout=120)
        self.player = player
        self.secret = random.randint(1, 50)
        self.tries = 0
        self.history = []
        self.done = False
        self.message = None

    @discord.ui.button(label="Guess", emoji="🔢", style=discord.ButtonStyle.blurple)
    async def guess(self, interaction, button):
        if interaction.user != self.player:
            await interaction.response.send_message("Not your game! Use `/guess`.", ephemeral=True)
            return
        if self.done:
            await interaction.response.send_message("This game is over. Use `/guess` to play again.", ephemeral=True)
            return
        await interaction.response.send_modal(GuessModal(self))

    async def check(self, interaction, value):
        if self.done or self.tries >= self.TRIES:
            await interaction.response.send_message("This game is over. Use `/guess` to play again.", ephemeral=True)
            return
        raw = value.strip()
        if not raw.isascii():
            await interaction.response.send_message("Type a number from 1 to 50.", ephemeral=True)
            return
        try:
            n = int(raw)
        except ValueError:
            await interaction.response.send_message("Type a number from 1 to 50.", ephemeral=True)
            return
        if not 1 <= n <= 50:
            await interaction.response.send_message("Type a number from 1 to 50.", ephemeral=True)
            return
        self.tries += 1
        if n == self.secret:
            reward = 10 * (self.TRIES - self.tries + 1)
            self.finish()  # sets done first, so XP can only be given once
            given, up = game_xp(interaction.guild, self.player, reward)
            embed = make_embed("🎯 Got it!", "It was **" + str(n) + "** — " + str(self.tries) + " tries. " + xp_text(given, reward), GREEN)
            await interaction.response.edit_message(embed=embed, view=self)
            await announce_level(interaction.channel, self.player, up)
            return
        elif self.tries >= self.TRIES:
            self.finish()
            embed = make_embed("💀 Out of tries", "The number was **" + str(self.secret) + "**.", RED)
        else:
            self.history.append(str(n) + (" ⬆️ higher" if n < self.secret else " ⬇️ lower"))
            embed = make_embed("🔢 Guess the number", "\n".join(self.history) + "\n\nTries left: **" + str(self.TRIES - self.tries) + "**", BLUE)
        await interaction.response.edit_message(embed=embed, view=self)

    def finish(self):
        self.done = True
        for b in self.children:
            b.disabled = True
        self.stop()

    async def on_timeout(self):
        self.done = True
        await disable_on_timeout(self, "🔢 Guess the number", "⏰ Time's up! The number was **" + str(self.secret) + "**.")


@bot.hybrid_command(description="Guess a number from 1 to 50 in 6 tries")
@commands.guild_only()
async def guess(ctx):
    embed = make_embed("🔢 Guess the number", "I picked a number from **1 to 50**. You get **6 tries**.\nFewer tries = more XP!", BLUE)
    view = GuessView(ctx.author)
    view.message = await ctx.send(embed=embed, view=view)


# ---------- MESSAGE LOGS ----------
def quote(text, limit=1500):
    """Exact message text for the log, links defanged so they can't be clicked."""
    text = URL_RE.sub(lambda m: m.group(0).replace(".", "[.]"), text or "").replace("```", "` ` `")
    if len(text) > limit:
        text = text[:limit] + "… (cut, too long)"
    return "```" + (text or "(no text)") + "```"


def embed_text(e):
    """Embeds (all bot log messages) as plain text for the .txt dump."""
    parts = [e.title, e.description] + [f.name + ": " + f.value for f in e.fields] + [e.footer.text if e.footer else None]
    return "\n    [embed] " + "\n    ".join(p for p in parts if p)


@bot.event
async def on_raw_message_delete(payload):
    if payload.message_id in bot_deleted:
        bot_deleted.discard(payload.message_id)
        return
    guild = payload.guild_id and bot.get_guild(payload.guild_id)
    if not guild:
        return
    if payload.channel_id in quiet_channel_ids(guild):
        return
    where = "<#" + str(payload.channel_id) + ">"
    msg = payload.cached_message
    if msg is None or msg.author.bot:  # no text for messages sent before the last restart, so nothing useful to log
        return
    text = "By " + msg.author.mention + " (" + str(msg.author.id) + ") in " + where + "\n" + quote(msg.content)
    if msg.attachments:
        text += "\nAttachments: " + ", ".join(a.filename for a in msg.attachments)[:500]
    await log(guild, "🗑️ Message deleted", text, RED, thumb=msg.author.display_avatar.url, messages=True)


@bot.event
async def on_raw_bulk_message_delete(payload):
    """/clear and other bulk deletes: every remembered message goes to the log as a .txt file."""
    guild = payload.guild_id and bot.get_guild(payload.guild_id)
    if not guild or payload.channel_id in quiet_channel_ids(guild):
        return
    msgs = sorted(payload.cached_messages, key=lambda m: m.created_at)
    lines = [m.created_at.strftime("%Y-%m-%d %H:%M UTC") + " | " + str(m.author) + " (" + str(m.author.id) + "): " + m.content
             + "".join(embed_text(e) for e in m.embeds)
             + (" [files: " + ", ".join(a.filename for a in m.attachments) + "]" if m.attachments else "") for m in msgs]
    # re-upload deleted files (e.g. old backups/logs) from Discord's cache; up to 9 so the .txt still fits in one message
    txt = "\n".join(lines).encode("utf-8")
    saved, skipped, budget = [], 0, 9_500_000 - len(txt)  # stay under Discord's 10 MB upload limit per message
    for a in [a for m in msgs for a in m.attachments]:
        if len(saved) == 9 or a.size > budget:
            skipped += 1
            continue
        try:
            saved.append(await a.to_file(use_cached=True))
            budget -= a.size
        except Exception:  # expired cache link or network error: just skip that file
            skipped += 1
    missing = len(payload.message_ids) - len(msgs)
    text = str(len(payload.message_ids)) + " messages deleted in <#" + str(payload.channel_id) + ">"
    if missing:
        text += "\n" + str(missing) + " were sent before my last restart, so I don't have their text."
    if skipped:
        text += "\n" + str(skipped) + " file(s) too big or already gone, not re-uploaded."
    files = [discord.File(io.BytesIO(txt), filename="deleted-messages.txt")] if lines else []
    if not await log(guild, "🗑️ Messages bulk-deleted", text, RED, files=(files + saved) or None, messages=True) and saved:
        await log(guild, "🗑️ Messages bulk-deleted", text + "\nCouldn't re-upload the deleted files.", RED,
                  file=discord.File(io.BytesIO(txt), filename="deleted-messages.txt") if lines else None, messages=True)  # first File is closed after send


def quiet_channel_ids(guild):
    """Log and backup channels: deletes there are never re-posted (backups hold private data)."""
    return {c.id for c in (find_channel(guild, LOG_CHANNEL_ID, LOG_CHANNEL), find_channel(guild, None, MESSAGE_LOG_CHANNEL),
                           find_channel(guild, BOT_BACKUP_CHANNEL_ID, BOT_BACKUP_CHANNEL)) if c}


async def log_edit(before, after):
    if after.guild is None or after.author.bot:
        return
    await log(after.guild, "✏️ Message edited",
              "By " + after.author.mention + " in " + after.channel.mention + " · [jump](" + after.jump_url + ")"
              + "\n**Before**" + quote(before.content, 1000) + "\n**After**" + quote(after.content, 1000), BLUE, messages=True)


# ---------- MEMBER LEAVE / COUNT ----------
MEMBER_COUNT_PREFIX = "📈・Members: "


@bot.event
async def on_member_remove(member):
    roles = " ".join(r.mention for r in member.roles if not r.is_default()) or "none"
    joined = "<t:" + str(int(member.joined_at.timestamp())) + ":R>" if member.joined_at else "unknown"
    await log(member.guild, "📤 Member left (or was kicked/banned)",
              member.mention + " (" + str(member) + ", " + str(member.id) + ")\nJoined: " + joined
              + "\nRoles: " + roles[:1000] + "\nMembers now: " + str(member.guild.member_count), GOLD, thumb=member.display_avatar.url, messages=True)  # busy log: keep #logs for mod actions


@tasks.loop(minutes=10)  # Discord only allows 2 channel renames per 10 minutes
async def update_member_count():
    # finds the voice channel by name, so no channel ID needed
    try:
        for guild in bot.guilds:
            channel = next((c for c in guild.voice_channels if c.name.startswith(MEMBER_COUNT_PREFIX)), None)
            name = MEMBER_COUNT_PREFIX + str(guild.member_count)
            if channel and channel.name != name:
                try:
                    await channel.edit(name=name, reason="Member count")
                except discord.HTTPException as e:
                    print("WARNING: couldn't rename the member count channel -", repr(e))
        players = await roblox_playing()
        if players is not None:
            for guild in bot.guilds:
                channel = next((c for c in guild.voice_channels if c.name.startswith(PLAYING_PREFIX)), None)
                name = PLAYING_PREFIX + str(players)
                if channel and channel.name != name:
                    try:
                        await channel.edit(name=name, reason="Roblox player count")
                    except discord.HTTPException as e:
                        print("WARNING: couldn't rename the playing channel -", repr(e))
    except Exception:  # an error would stop tasks.loop for good
        logging.exception("update_member_count failed")


PLAYING_PREFIX = "🎮・Playing: "
roblox_universe = None


async def roblox_playing():
    """Players in the game right now, from Roblox's public API. None if unknown."""
    global roblox_universe
    m = re.search(r"/games/(\d+)", GAME_LINK)
    if not m:
        return None  # GAME_LINK not set yet
    try:
        session = await get_http()
        timeout = aiohttp.ClientTimeout(total=10)
        if roblox_universe is None:  # the link has the place ID; the player API wants the universe ID
            async with session.get("https://apis.roblox.com/universes/v1/places/" + m.group(1) + "/universe", timeout=timeout) as r:
                roblox_universe = (await r.json())["universeId"]
        async with session.get("https://games.roblox.com/v1/games?universeIds=" + str(roblox_universe), timeout=timeout) as r:
            return (await r.json())["data"][0]["playing"]
    except Exception as e:
        print("WARNING: couldn't get Roblox player count -", repr(e))
        return None

# ---------- DAILY BACKUP / RESTORE ----------
BACKUP_FILES = (XP_FILE, WARN_FILE, CASE_FILE, LOCK_FILE, TRIVIA_FILE, "giveaways.json", "bug_cooldowns.json", TICKET_DELIVERIES_FILE)
BACKUP_MANIFEST = "backup_manifest.json"


def backup_channel_for_bot():
    # Use the configured backup channel, not a guild-count assumption. This bot is
    # intended for one server, but an accidental second guild must not disable backups.
    for guild in bot.guilds:
        channel = find_channel(guild, BOT_BACKUP_CHANNEL_ID, BOT_BACKUP_CHANNEL)
        if channel is not None:
            return channel
    return None


async def create_backup(channel, *, manual=False):
    payloads = []
    entries = []
    warnings = []
    if not save_levels():
        warnings.append("levels.json could not be flushed from memory before backup")
    if not save_json(BUG_COOLDOWN_FILE, bug_last):
        warnings.append("bug_cooldowns.json could not be flushed from memory before backup")
    for name in BACKUP_FILES:
        try:
            with open(name, "rb") as f:
                data = f.read()
            # Validate JSON before calling it a restorable backup.
            parsed = json.loads(data.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("not a JSON object")
            status = "included"
        except FileNotFoundError:
            data = b"{}"
            status = "created_empty_default"
            warnings.append(name + " was missing; an empty default was backed up")
        except (OSError, UnicodeError, ValueError) as e:
            warnings.append(name + " could not be backed up: " + str(e)[:120])
            continue
        entries.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "status": status})
        payloads.append(discord.File(io.BytesIO(data), filename=name))

    manifest_data = {
        "format": 1,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "server_id": str(channel.guild.id),
        "manual": bool(manual),
        "files": entries,
        "warnings": warnings,
    }
    manifest_bytes = json.dumps(manifest_data, ensure_ascii=False, indent=2).encode("utf-8")
    payloads.append(discord.File(io.BytesIO(manifest_bytes), filename=BACKUP_MANIFEST))
    if not entries:
        print("WARNING: backup contained no usable data files")
        return False
    description = (
        "Created <t:" + str(int(time.time())) + ":f>. "
        + str(len(entries)) + "/" + str(len(BACKUP_FILES)) + " data files included. "
        + ("Warnings: " + str(len(warnings)) + ". See manifest." if warnings else "All expected files verified.")
        + " Keep this message; `/backup-restore` can restore it."
    )
    try:
        await channel.send(embed=make_embed("💾 " + ("Manual backup" if manual else "Daily backup"), description, BLUE), files=payloads)
        print("Backup uploaded:", len(entries), "of", len(BACKUP_FILES), "files; warnings:", warnings)
        return not warnings
    except (discord.HTTPException, OSError) as e:
        print("WARNING: backup upload failed -", repr(e))
        await log(channel.guild, "⚠️ Backup failed", "Upload failed: " + str(e)[:300] + "\n(If it says too large, the data files outgrew Discord's upload limit.)", RED)
        return False


@tasks.loop(time=datetime.time(hour=0, tzinfo=datetime.timezone.utc))
async def daily_backup():
    channel = None
    try:
        channel = backup_channel_for_bot()
        if channel is None:
            print("WARNING: daily backup channel not found in the configured server")
            return
        if not await create_backup(channel):
            await log(channel.guild, "⚠️ Daily backup had problems", "Check the latest message in " + channel.mention + " and its manifest.", GOLD)
    except Exception as e:
        logging.exception("daily_backup failed")
        if channel is not None:
            await log(channel.guild, "⚠️ Daily backup crashed", repr(e)[:300], RED)


@bot.hybrid_command(name="backup", description="Create an immediate backup of bot data (bot owner only)")
@commands.guild_only()
@commands.is_owner()
async def backup_command(ctx):
    channel = backup_channel_for_bot()
    if channel is None:
        await reply(ctx, make_embed("❌ Backup channel missing", "The configured bot-backup channel could not be found.", RED), private=True)
        return
    ok = await create_backup(channel, manual=True)
    msg = "Backup uploaded and verified." if ok else "Backup uploaded with warnings, or the upload failed. Check the bot logs and manifest."
    await reply(ctx, make_embed("💾 Backup result", msg, GREEN if ok else GOLD), private=True)


@bot.hybrid_command(name="backup-restore", description="Restore bot data from the latest valid backup (bot owner only)")
@commands.guild_only()
@commands.is_owner()
async def backup_restore(ctx, confirm: bool = False):
    if not confirm:
        await reply(ctx, make_embed(
            "⚠️ Confirm data restore",
            "This replaces the bot's local JSON data with the latest complete backup. "
            "It first preserves current files as `.pre-restore-*`. Run `/backup-restore confirm:true` only if you intend to proceed. "
            "Restart the bot immediately after a successful restore so in-memory data reloads.", GOLD), private=True)
        return
    channel = backup_channel_for_bot()
    if channel is None:
        await reply(ctx, make_embed("❌ Backup channel missing", "The configured backup channel could not be found.", RED), private=True)
        return

    selected = None
    async for message in channel.history(limit=100):
        if message.author != bot.user:
            continue
        manifest_attachment = next((a for a in message.attachments if a.filename == BACKUP_MANIFEST), None)
        if manifest_attachment:
            try:
                manifest = json.loads((await manifest_attachment.read()).decode("utf-8"))
                names = {item.get("name") for item in manifest.get("files", []) if isinstance(item, dict)}
                if (manifest.get("format") == 1 and str(manifest.get("server_id")) == str(channel.guild.id)
                        and names == set(BACKUP_FILES)):
                    selected = (message, manifest)
                    break
            except (ValueError, UnicodeError, discord.HTTPException):
                continue
    if selected is None:
        await reply(ctx, make_embed("❌ No usable backup", "I couldn't find a valid backup manifest in the backup channel's latest 100 messages.", RED), private=True)
        return

    message, manifest = selected
    attachments = {a.filename: a for a in message.attachments}
    staged = {}
    expected = {item.get("name"): item for item in manifest.get("files", []) if isinstance(item, dict)}
    if set(expected) != set(BACKUP_FILES):
        await reply(ctx, make_embed("❌ Incomplete backup", "The selected backup does not contain the complete expected file set. Nothing was changed.", RED), private=True)
        return
    try:
        for name, item in expected.items():
            attachment = attachments.get(name)
            if attachment is None:
                raise ValueError("Missing attachment: " + name)
            data = await attachment.read()
            if len(data) != item.get("size") or hashlib.sha256(data).hexdigest() != item.get("sha256"):
                raise ValueError("Verification failed for " + name)
            parsed = json.loads(data.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError(name + " is not a JSON object")
            staged[name] = data
    except (ValueError, UnicodeError, discord.HTTPException) as e:
        await reply(ctx, make_embed("❌ Backup verification failed", str(e)[:500] + ". Nothing was changed.", RED), private=True)
        return

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    written = []
    existed_before = {name: os.path.exists(name) for name in BACKUP_FILES}
    staged_paths = {}
    try:
        # Stage every restored file first, then preserve current data before swapping.
        for name, data in staged.items():
            folder = os.path.dirname(os.path.abspath(name))
            fd, temp_path = tempfile.mkstemp(prefix=name + ".restore-", suffix=".tmp", dir=folder)
            staged_paths[name] = temp_path
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        for name in BACKUP_FILES:
            if existed_before[name]:
                shutil.copy2(name, name + ".pre-restore-" + stamp)
        for name in BACKUP_FILES:
            os.replace(staged_paths[name], name)
            written.append(name)
    except OSError as e:
        logging.exception("backup restore failed; rolling back files already replaced")
        for name in reversed(written):
            try:
                previous = name + ".pre-restore-" + stamp
                if existed_before[name] and os.path.exists(previous):
                    shutil.copy2(previous, name)
                elif not existed_before[name] and os.path.exists(name):
                    os.remove(name)
            except OSError:
                logging.exception("could not roll back restored file %s", name)
        for temp_path in staged_paths.values():
            try:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
            except OSError:
                pass
        await reply(ctx, make_embed("❌ Restore failed", "A file write failed: " + str(e)[:300] + ". I attempted to roll back any files already replaced; check the bot host before restarting.", RED), private=True)
        return

    global restore_done
    restore_done = True
    await reply(ctx, make_embed(
        "✅ Restore completed",
        "Restored " + str(len(written)) + " data files from backup <t:" + str(int(message.created_at.timestamp())) + ":R>. "
        "Current files were preserved as `.pre-restore-" + stamp + "`. Restarting myself now to load it.", GREEN), private=True)
    print("Restore done - restarting the bot process")
    os.execv(sys.executable, [sys.executable] + sys.argv)  # same process restarts in place; host doesn't need to do anything



@update_member_count.before_loop
@daily_backup.before_loop
async def wait_ready():
    await bot.wait_until_ready()


# ---------- SUGGESTIONS ----------
SUGGEST_CHANNEL = "💡・suggestions"


@bot.hybrid_command(description="Suggest an idea for the game or server")
@commands.guild_only()
@commands.cooldown(1, 300, commands.BucketType.user)
async def suggest(ctx, *, idea: str):
    channel = find_channel(ctx.guild, SUGGEST_CHANNEL_ID, SUGGEST_CHANNEL)
    if channel is None:
        ctx.command.reset_cooldown(ctx)
        await reply(ctx, make_embed("❌ No suggestions channel", "Ask an admin to make a #" + SUGGEST_CHANNEL + " channel.", RED), private=True)
        return
    embed = make_embed("💡 Suggestion", idea[:1500], BLUE)
    embed.set_author(name=ctx.author.display_name, icon_url=ctx.author.display_avatar.url)
    try:
        msg = await channel.send(embed=embed)
        await msg.add_reaction("👍")
        await msg.add_reaction("👎")
    except discord.HTTPException:
        ctx.command.reset_cooldown(ctx)
        await reply(ctx, make_embed("❌ Couldn't post", "I can't post or react in " + channel.mention + ". Tell an admin.", RED), private=True)
        return
    await reply(ctx, make_embed("✅ Suggestion posted", "Thanks! People can vote on it in " + channel.mention + ".", GREEN), private=True)


# ---------- BUG REPORTS ----------
BUG_CHANNEL = "🐛・bug-reports"
BUG_COOLDOWN = 300  # seconds between reports per user
BUG_COOLDOWN_FILE = "bug_cooldowns.json"


def load_bug_cooldowns():
    raw = load_json(BUG_COOLDOWN_FILE, create_if_missing=True)
    now = time.time()
    cleaned = {}
    for uid, stamp in raw.items():
        if (str(uid).isascii() and str(uid).isdigit()
                and isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                and 0 <= now - stamp < BUG_COOLDOWN):
            cleaned[str(uid)] = float(stamp)
    return cleaned


bug_last = load_bug_cooldowns()  # cooldowns survive normal restarts
HAS_MODAL_UPLOAD = hasattr(discord.ui, "Label") and hasattr(discord.ui, "FileUpload")


class BugModal(SafeModal, title="🐛 Report a bug"):
    what = discord.ui.TextInput(label="What happened?", style=discord.TextStyle.paragraph, min_length=10, max_length=1000, placeholder="e.g. My hero fell through the map")
    steps = discord.ui.TextInput(label="How do we make it happen again?", style=discord.TextStyle.paragraph, required=False, max_length=800, placeholder="1. Join  2. Pick Speedster  3. Dash into the wall")
    proof = discord.ui.TextInput(label="Screenshot/video link (optional)", required=False, max_length=300)
    if HAS_MODAL_UPLOAD:
        upload = discord.ui.Label(text="Or upload screenshots/videos (optional)", component=discord.ui.FileUpload(required=False, max_values=3))

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)  # posting can be slow; Discord wants an answer in 3s
        uid_key = str(interaction.user.id)
        if time.time() - bug_last.get(uid_key, 0) < BUG_COOLDOWN:  # re-check: several forms may be open at once
            await tell(interaction, "You just reported a bug. Wait a few minutes before the next one.")
            return
        if not self.what.value.strip():
            await tell(interaction, "Describe what happened.")
            return
        channel = find_channel(interaction.guild, BUG_CHANNEL_ID, BUG_CHANNEL)
        if channel is None:
            await tell(interaction, "There's no #" + BUG_CHANNEL + " channel. Tell an admin.")
            return
        previous_stamp = bug_last.get(uid_key)
        bug_last[uid_key] = time.time()  # stamp before the first await so two open forms cannot both post
        if not save_json(BUG_COOLDOWN_FILE, bug_last):
            if previous_stamp is None:
                bug_last.pop(uid_key, None)
            else:
                bug_last[uid_key] = previous_stamp
            await tell(interaction, SAVE_FAILED)
            return
        embed = make_embed("🐛 Bug report", self.what.value.strip(), RED)
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        if self.steps.value.strip():
            embed.add_field(name="Steps", value=self.steps.value.strip()[:1024], inline=False)
        if self.proof.value.strip():
            embed.add_field(name="Proof", value=self.proof.value.strip()[:1024], inline=False)
        # shortcut: bots may not get the boosted upload limit, so stay under the base 10MB
        files, skipped, room = [], [], min(interaction.guild.filesize_limit, 10_000_000) - 100_000
        uploaded_atts = self.upload.component.values if HAS_MODAL_UPLOAD else ()
        for att in uploaded_atts:
            if att.size > room:
                skipped.append(att.filename)
                continue
            try:
                files.append(await att.to_file())
                room -= att.size
            except Exception:  # network errors too: skip the file, keep the report
                skipped.append(att.filename)
        if skipped:
            embed.add_field(name="Skipped files (too big or failed)", value=", ".join(skipped)[:1024], inline=False)
        try:
            try:
                await channel.send(embed=embed, files=files)
            except discord.HTTPException as e:
                if not files or isinstance(e, discord.Forbidden):
                    raise
                embed.add_field(name="Files", value="Upload failed, so they were left out.", inline=False)
                await channel.send(embed=embed)
        except discord.HTTPException as e:
            if previous_stamp is None:
                bug_last.pop(uid_key, None)
            else:
                bug_last[uid_key] = previous_stamp
            save_json(BUG_COOLDOWN_FILE, bug_last)
            why = "I'm not allowed to post in " if isinstance(e, discord.Forbidden) else "Discord wouldn't let me post in "
            await tell(interaction, why + channel.mention + ". Tell an admin.")
            return
        await interaction.followup.send(embed=make_embed("✅ Bug reported", "Thanks! The devs can see it in " + channel.mention + ".", GREEN), ephemeral=True)


@bot.hybrid_command(description="Report a bug in the game")
@commands.guild_only()
async def bugreport(ctx):
    if ctx.interaction is None:
        await reply(ctx, make_embed("ℹ️ Use the slash command", "Type **/bugreport** to open the form.", GOLD))
        return
    wait = int(bug_last.get(str(ctx.author.id), 0) + BUG_COOLDOWN - time.time())
    if wait > 0:
        await reply(ctx, make_embed("⏳ Slow down", "You can report another bug in " + str(wait // 60 + 1) + " min.", GOLD), private=True)
        return
    await ctx.interaction.response.send_modal(BugModal())


# ---------- USER INFO ----------
@bot.hybrid_command(description="See info about a member (staff)")
@commands.guild_only()
@commands.has_permissions(kick_members=True)
@discord.app_commands.default_permissions(kick_members=True)
async def userinfo(ctx, member: discord.Member = None):
    member = member or ctx.author
    data = levels.get(str(ctx.guild.id), {}).get(str(member.id), {"xp": 0, "level": 0})
    warn_count = len([w for w in user_warn_list(ctx.guild.id, member.id) if isinstance(w, dict)])
    roles = " ".join(r.mention for r in reversed(member.roles) if not r.is_default()) or "none"
    embed = make_embed("👤 " + member.display_name, member.mention + " (" + str(member.id) + ")", BLUE)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Account made", value="<t:" + str(int(member.created_at.timestamp())) + ":R>")
    embed.add_field(name="Joined", value="<t:" + str(int(member.joined_at.timestamp())) + ":R>" if member.joined_at else "unknown")
    embed.add_field(name="Level", value=str(data["level"]))
    embed.add_field(name="Warnings", value=str(warn_count))
    if member.is_timed_out():
        embed.add_field(name="Timed out until", value="<t:" + str(int(member.timed_out_until.timestamp())) + ":f>")
    embed.add_field(name="Roles", value=roles[:1000], inline=False)
    await reply(ctx, embed, private=True)


# ---------- GIVEAWAYS ----------
GIVEAWAY_FILE = "giveaways.json"


def clean_giveaway_entry(raw):
    """Validate persisted giveaway data and normalize entrant IDs before timers use it."""
    if not isinstance(raw, dict):
        return None
    for key in ("guild", "channel", "winners", "end"):
        value = raw.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            return None
    prize = raw.get("prize")
    entrants = raw.get("entrants")
    if not isinstance(prize, str) or not prize.strip() or not isinstance(entrants, list):
        return None
    if not 1 <= raw["winners"] <= 20:
        return None

    clean_ids = []
    seen = set()
    for value in entrants:
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            uid = value
        elif isinstance(value, str) and value.isascii() and value.isdigit() and int(value) > 0:
            uid = int(value)
        else:
            continue
        if uid not in seen:
            clean_ids.append(uid)
            seen.add(uid)

    cleaned = dict(raw)
    cleaned["entrants"] = clean_ids
    if "host" in cleaned and (not isinstance(cleaned["host"], int) or isinstance(cleaned["host"], bool) or cleaned["host"] <= 0):
        cleaned.pop("host")
    return cleaned


_raw_giveaways = load_json(GIVEAWAY_FILE, create_if_missing=True)
giveaways = {}
for _mid, _entry in _raw_giveaways.items():
    if str(_mid).isascii() and str(_mid).isdigit() and int(_mid) > 0:
        _cleaned = clean_giveaway_entry(_entry)
        if _cleaned is not None:
            giveaways[str(_mid)] = _cleaned
giveaway_tasks = {}  # message_id -> task that ends it (kept so it isn't garbage-collected)
giveaway_stop = {}  # message_id -> Event; /endgiveaway sets it to wake the timer early (no task cancelling)
giveaway_edits = {}  # message_id -> pending Entries-count edit, so many clicks = one edit every 30s


async def flush_giveaway_count(message):
    try:
        await asyncio.sleep(30)  # Entries count refreshes at most every 30s
        g = giveaways.get(str(message.id))
        ev = giveaway_stop.get(str(message.id))
        if g is not None and not (ev and ev.is_set()):
            await message.edit(embed=giveaway_embed(g))
    except discord.HTTPException:
        pass
    finally:
        giveaway_edits.pop(str(message.id), None)


class GiveawayView(SafeView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Enter", emoji="🎉", style=discord.ButtonStyle.green, custom_id="giveaway:enter")
    async def enter(self, interaction, button):
        g = giveaways.get(str(interaction.message.id))
        if g is None or time.time() >= g["end"]:
            await tell(interaction, "This giveaway has ended.")
            return
        uid = interaction.user.id
        if uid in g["entrants"]:
            view = LeaveGiveawayView(interaction.message)
            await interaction.response.send_message(embed=make_embed("🎉 Leave the giveaway?", "You're already entered. Leave it?", GOLD), view=view, ephemeral=True)
            view.interaction = interaction
            return
        g["entrants"].append(uid)
        if not save_json(GIVEAWAY_FILE, giveaways):
            g["entrants"].remove(uid)
            await tell(interaction, SAVE_FAILED)
            return
        await interaction.response.send_message(embed=make_embed("🎉 Giveaway", "You're in! Good luck. (Click again to leave.)", GREEN), ephemeral=True)
        schedule_count_edit(interaction.message)


def schedule_count_edit(message):
    mid = str(message.id)
    if mid not in giveaway_edits:
        giveaway_edits[mid] = asyncio.create_task(flush_giveaway_count(message))


class LeaveGiveawayView(SafeView):
    def __init__(self, giveaway_message):
        super().__init__(timeout=30)
        self.giveaway_message = giveaway_message
        self.interaction = None

    async def on_timeout(self):
        if self.interaction:
            try:
                await self.interaction.edit_original_response(embed=make_embed("⏰ Timed out", "You're still in the giveaway.", GOLD), view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="Yes, leave", style=discord.ButtonStyle.red)
    async def leave(self, interaction, button):
        self.stop()
        g = giveaways.get(str(self.giveaway_message.id))
        uid = interaction.user.id
        if g is None or time.time() >= g["end"]:
            await interaction.response.edit_message(embed=make_embed("🎉 Giveaway", "This giveaway has ended.", GOLD), view=None)
            return
        if uid not in g["entrants"]:
            await interaction.response.edit_message(embed=make_embed("🎉 Giveaway", "You already left.", GOLD), view=None)
            return
        g["entrants"].remove(uid)
        if not save_json(GIVEAWAY_FILE, giveaways):
            g["entrants"].append(uid)
            await interaction.response.edit_message(embed=make_embed("❌ Error", SAVE_FAILED, RED), view=None)
            return
        await interaction.response.edit_message(embed=make_embed("🎉 Giveaway", "You left the giveaway.", GREEN), view=None)
        schedule_count_edit(self.giveaway_message)

    @discord.ui.button(label="Stay", style=discord.ButtonStyle.grey)
    async def stay(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(embed=make_embed("🎉 Giveaway", "You're still in. Good luck!", GREEN), view=None)


def giveaway_embed(g, ended=False, result=""):
    embed = make_embed("🎉 GIVEAWAY ENDED" if ended else "🎉 GIVEAWAY", "**" + g["prize"] + "**"
                       + ("\n" + result if ended else "\nClick **Enter** to join!"), GOLD)
    embed.add_field(name="Winners", value=str(g["winners"]))
    embed.add_field(name="Entries", value=str(len(g["entrants"])))
    embed.add_field(name="Ended" if ended else "Ends", value="<t:" + str(g["end"]) + ":R>")
    if g.get("host"):
        embed.add_field(name="Hosted by", value="<@" + str(g["host"]) + ">")
    return embed


async def end_giveaway(mid):
    try:
        await bot.wait_until_ready()
        g = giveaways.get(mid)
        if g is None:
            return
        try:
            await asyncio.wait_for(giveaway_stop.setdefault(mid, asyncio.Event()).wait(), max(0, g["end"] - time.time()))
        except TimeoutError:
            pass
        # Persist removal before drawing so a restart cannot draw the same giveaway twice.
        removed = giveaways.pop(mid, None)
        if removed is None:
            return
        if not save_json(GIVEAWAY_FILE, giveaways):
            giveaways[mid] = removed
            print("WARNING: couldn't persist giveaway completion for", mid, "- retrying in 30 seconds")
            await asyncio.sleep(30)
            giveaway_tasks[mid] = asyncio.create_task(end_giveaway(mid))
            return
        pending = giveaway_edits.pop(mid, None)
        if pending:
            pending.cancel()  # a late Entries edit must not overwrite the ENDED embed
            try:
                await pending  # let an in-flight edit finish before the final edit
            except (asyncio.CancelledError, Exception):
                pass
        guild = bot.get_guild(g["guild"])
        channel = guild and guild.get_channel_or_thread(g["channel"])
        if not channel:
            print("WARNING: giveaway", mid, "ended but its server/channel is gone")
            if guild:
                await log(guild, "⚠️ Giveaway lost", "Giveaway for **" + g["prize"] + "** ended but its channel was deleted, so no winner was drawn.", GOLD)
            return
        people = [m for m in (guild.get_member(uid) for uid in g["entrants"]) if m]  # only people still in the server
        winners = random.SystemRandom().sample(people, min(g["winners"], len(people)))
        result = ("Winner(s): " + ", ".join(m.mention for m in winners)) if winners else "Nobody entered, so there's no winner."
        try:
            msg = await channel.fetch_message(int(mid))
            await msg.edit(embed=giveaway_embed(g, True, result), view=None)
        except discord.HTTPException:
            pass  # message deleted; still announce
        try:
            if winners:
                await channel.send("🎉 Congrats " + ", ".join(m.mention for m in winners) + "! You won **" + g["prize"] + "**",
                                   allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            else:
                await channel.send(embed=make_embed("🎉 Giveaway ended", result, GOLD))
        except discord.HTTPException:
            print("WARNING: couldn't announce giveaway winner in", channel)
    except Exception:
        logging.exception("Giveaway " + mid + " failed to end")
    finally:
        current = asyncio.current_task()
        if giveaway_tasks.get(mid) is current:
            giveaway_tasks.pop(mid, None)
            giveaway_stop.pop(mid, None)


@bot.hybrid_command(description="Start a giveaway (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def giveaway(ctx, minutes: int, winners: int, *, prize: str):
    if not 1 <= minutes <= 40320 or not 1 <= winners <= 20:
        await reply(ctx, make_embed("❌ Invalid", "Minutes must be 1-40320 (28 days) and winners 1-20.", RED), private=True)
        return
    prize = discord.utils.escape_markdown(prize[:200])
    end = int(time.time()) + minutes * 60
    g = {"guild": ctx.guild.id, "channel": ctx.channel.id, "prize": prize, "winners": winners, "end": end, "host": ctx.author.id, "entrants": []}
    giveaway_role = discord.utils.get(ctx.guild.roles, name="Giveaways 🎉")
    ping_content = giveaway_role.mention if giveaway_role else None
    try:
        msg = await ctx.channel.send(
            content=ping_content,
            embed=giveaway_embed(g),
            view=GiveawayView(),
            allowed_mentions=discord.AllowedMentions(roles=True, users=False, everyone=False),
        )
    except discord.HTTPException:
        await reply(ctx, make_embed("❌ Missing permission", "I couldn't post in this channel.", RED), private=True)
        return
    mid = str(msg.id)
    giveaways[mid] = g
    if not save_json(GIVEAWAY_FILE, giveaways):
        giveaways.pop(mid)
        bot_deleted.add(msg.id)
        try:
            await msg.delete()
        except discord.HTTPException:
            pass
        await reply(ctx, make_embed("❌ Giveaway not saved", SAVE_FAILED, RED), private=True)
        return
    giveaway_tasks[mid] = asyncio.create_task(end_giveaway(mid))
    if ctx.interaction:
        await ctx.send("Giveaway started.", ephemeral=True)
    await log(ctx.guild, "🎉 Giveaway started", prize + " · " + str(winners) + " winner(s) · ends <t:" + str(end) + ":R>\nBy: " + ctx.author.mention)


@bot.hybrid_command(description="End a giveaway now and pick winners (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
@discord.app_commands.default_permissions(administrator=True)
async def endgiveaway(ctx, message_id: str = None):
    """No id = the newest running giveaway in this channel."""
    mine = [mid for mid, g in giveaways.items() if g["guild"] == ctx.guild.id]
    if message_id is None:
        mine = [mid for mid in mine if giveaways[mid]["channel"] == ctx.channel.id]
        mid = max(mine, key=int) if mine else None
    else:
        mid = message_id.strip() if message_id.strip() in mine else None
    if mid is None:
        await reply(ctx, make_embed("❌ Not found", "No running giveaway found. Use it in the giveaway's channel, or give the message ID.", RED), private=True)
        return
    ev = giveaway_stop.setdefault(mid, asyncio.Event())
    if ev.is_set():
        await reply(ctx, make_embed("ℹ️ Already ending", "That giveaway is already being ended.", GOLD), private=True)
        return
    previous_end = giveaways[mid]["end"]
    giveaways[mid]["end"] = int(time.time())  # so the ended embed shows the real end time
    if not save_json(GIVEAWAY_FILE, giveaways):
        giveaways[mid]["end"] = previous_end
        await reply(ctx, make_embed("❌ Couldn't end giveaway", SAVE_FAILED, RED), private=True)
        return
    prize = giveaways[mid]["prize"]
    ev.set()  # wakes the timer task, which draws winners as normal
    await reply(ctx, make_embed("🎉 Ending giveaway", "Picking winners now.", GREEN), private=True)
    await log(ctx.guild, "🎉 Giveaway ended early", prize + "\nBy: " + ctx.author.mention)


# ---------- ROBLOX SALES SUMMARY ----------
SALES_CHANNEL = "sales"  # the Roblox script's webhook posts each sale here
DEV_LEAD_ROLE = "development lead"
SALE_RE = re.compile(r"^(.+) bought \*\*(.+)\*\* for (\d+|\?) Robux$")


def parse_sale(text):
    """'name bought **item** for 50 Robux' -> (name, item, 50). Price None if unknown."""
    m = SALE_RE.match(text or "")
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3)) if m.group(3).isdigit() else None


def sales_summary(sales, days):
    robux = sum(p for _, _, p in sales if p)
    items = collections.Counter(i for _, i, _ in sales).most_common(5)
    buyers = collections.Counter(b for b, _, _ in sales).most_common(5)
    unknown = sum(1 for _, _, p in sales if p is None)
    text = ("**" + str(len(sales)) + "** sales in the last **" + str(days) + "** day(s)\n"
            "💰 **" + str(robux) + "** Robux spent (you get about **" + str(int(robux * 0.7)) + "** after Roblox's 30% cut)")
    if unknown:
        text += "\n⚠️ " + str(unknown) + " sale(s) had an unknown price and aren't in the total"
    if items:
        text += "\n\n**Top items**\n" + "\n".join(n + " × " + str(c) for n, c in items)
        text += "\n\n**Top buyers**\n" + "\n".join(n + " × " + str(c) for n, c in buyers)
    return text


@bot.hybrid_command(description="Summarise Roblox sales from #sales (admin / Development lead)")
@commands.guild_only()
async def sales(ctx, days: commands.Range[int, 1, 90] = 7):
    if not ctx.interaction:  # prefix replies can't be private, and this shows revenue
        await reply(ctx, make_embed("ℹ️ Use /sales", "This only works as a slash command, so the result stays private.", GOLD))
        return
    if not (ctx.author.guild_permissions.administrator
            or any(r.name.lower() == DEV_LEAD_ROLE for r in ctx.author.roles)):
        await reply(ctx, make_embed("❌ No permission", "Only admins and the Development lead can use this.", RED), private=True)
        return
    channel = find_channel(ctx.guild, None, SALES_CHANNEL)
    if channel is None:
        await reply(ctx, make_embed("❌ No #" + SALES_CHANNEL, "I can't find a text channel called #" + SALES_CHANNEL + ".", RED), private=True)
        return
    await ctx.defer(ephemeral=True)  # reading history can take a few seconds
    since = discord.utils.utcnow() - datetime.timedelta(days=days)
    found = []
    try:
        async for m in channel.history(after=since, limit=None):
            if m.webhook_id and m.embeds and m.embeds[0].title == "💰 New purchase":  # webhook posts only, so typed messages can't fake sales
                sale = parse_sale(m.embeds[0].description)
                if sale:
                    found.append(sale)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Can't read #" + SALES_CHANNEL, "Give me View Channel and Read Message History there.", RED), private=True)
        return
    await reply(ctx, make_embed("📊 Roblox sales", sales_summary(found, days), GOLD), private=True)


async def setup_hook():
    bot.add_view(VerifyView())
    bot.add_view(TicketView())
    bot.add_view(CloseView())
    bot.add_view(PingRolesView())
    bot.add_view(GameInfoView())
    bot.add_view(GiveawayView())
    for mid in list(giveaways):  # giveaways that were running before a restart
        giveaway_tasks[mid] = asyncio.create_task(end_giveaway(mid))
    update_member_count.start()
    daily_backup.start()
    if not slash_commands:
        slash_commands.extend(bot.tree.get_commands())
        # remove old global copies so commands don't show twice
        bot.tree.clear_commands(guild=None)
        try:
            await bot.tree.sync()
        except discord.HTTPException as e:
            print("WARNING: couldn't clear global slash commands:", repr(e))


# ---------- ERRORS ----------
@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return  # ignore typos like !helo
    if isinstance(error, commands.MissingPermissions):
        text = "You don't have permission for that."
    elif isinstance(error, commands.MissingRequiredArgument):
        text = "You missed something. Type `/help` to see how to use commands."
    elif isinstance(error, (commands.MemberNotFound, commands.BadArgument)):
        text = "I couldn't understand that. Check the user or number you typed."
    elif isinstance(error, commands.BotMissingPermissions):
        text = "I'm missing permissions for that. Tell an admin."
    elif isinstance(error, commands.NoPrivateMessage):
        text = "That command only works in the server, not in DMs."
    elif isinstance(error, commands.CommandOnCooldown):
        text = "Slow down! Try again in " + str(int(error.retry_after) + 1) + " seconds."
    else:
        print("Command error in", ctx.command, ":", repr(error))
        text = "Something went wrong. Try again in a moment."
    try:
        await reply(ctx, make_embed("❌ Error", text, RED), private=True)
    except discord.HTTPException:
        pass


@bot.tree.error
async def on_app_command_error(interaction, error):
    from discord import app_commands
    if isinstance(error, app_commands.MissingPermissions):
        text = "You don't have permission for that."
    elif isinstance(error, app_commands.BotMissingPermissions):
        text = "I'm missing permissions for that. Tell an admin."
    elif isinstance(error, app_commands.NoPrivateMessage):
        text = "That command only works in the server, not in DMs."
    else:
        print("Slash command error:", repr(error))
        text = "Something went wrong. Try again in a moment."
    embed = make_embed("❌ Error", text, RED)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    except discord.HTTPException:
        pass


@bot.event
async def on_error(event, *args, **kwargs):
    logging.exception("Error in event " + event)  # print it, keep running


# ---------- START ----------
if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("ERROR: TOKEN is not set. Put TOKEN=... in .env (local) or in the host's environment variables.")
    bot.run(TOKEN)  # bot.run also sets up logging so errors show in the console
