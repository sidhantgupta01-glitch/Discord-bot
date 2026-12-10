import asyncio
import datetime
import html
import io
import json
import logging
import os
import random
import re
import shutil
import signal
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
GAME_LINK = "https://www.roblox.com/games/YOUR_GAME_ID"
GAME_READY = "YOUR_GAME_ID" not in GAME_LINK  # link hidden until the real one is pasted above
WELCOME_CHANNEL = "bot-test"     # name of your welcome channel
VERIFY_CHANNEL = "verify"        # name of your verify channel (for the welcome message link)
AUTO_ROLE = "Member"             # role given after verifying
STAFF_ROLE = "Staff Team 🎖️"     # role that can see tickets
TICKET_CATEGORY = "🎫 SUPPORT"   # category tickets go in
LOG_CHANNEL = "logs"             # where warns/kicks/bans/tickets get logged
NO_XP_CHANNELS = ["bot-commands"]  # channels that give no XP (tickets are skipped too)
MIN_XP_LENGTH = 5                # messages shorter than this give no XP
SCAM_FILTER = True               # auto-delete fake Roblox/Discord phishing links

# Optional: paste IDs here (right-click > Copy ID, needs Developer Mode on).
# With an ID set, renaming the role/channel won't break anything. 0 = use the name above.
AUTO_ROLE_ID = 0
STAFF_ROLE_ID = 0
WELCOME_CHANNEL_ID = 1575831774221697024
VERIFY_CHANNEL_ID = 1575836219525431386
LOG_CHANNEL_ID = 1575501381702520832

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
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, lambda: setattr(self, "_close_task", asyncio.create_task(self.close())))
        except (NotImplementedError, RuntimeError):
            pass  # Windows
        await setup_hook()

    async def close(self):
        if http_session and not http_session.closed:
            await http_session.close()
        save_levels()  # chat XP saves are batched, so write the last ones
        await super().close()


bot = HeroBot(command_prefix="!", intents=intents, help_command=None, max_messages=5000)  # message cache: deleted-message logs can show text


# ---------- HELPERS ----------
bot_deleted = set()  # ids of messages the bot removed itself, so the delete log skips them
data_problems = []  # file problems found at startup; posted to the log channel once the bot is online


def _read_dict(path):
    with open(path) as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("file doesn't contain a JSON object")
    return data


def load_json(path):
    """Read a data file. If it's broken, use the .bak copy and keep the broken file for an admin to look at."""
    try:
        return _read_dict(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
        problem = path + " is unreadable (" + str(e)[:120] + ")"
    try:
        data = _read_dict(path + ".bak")
        problem += ", restored from the backup copy"
    except (OSError, ValueError):
        data = {}
        problem += ", and there's no good backup, so it starts empty"
    broken = path + ".corrupt-" + str(int(time.time()))
    try:
        os.replace(path, broken)  # keep it, so it never gets overwritten
        problem += ". Broken file kept as " + broken
    except OSError:
        pass
    print("WARNING:", problem)
    data_problems.append(problem)
    return data


def save_json(path, data):
    """Save safely: temp file -> fsync -> swap in. Keeps the last good file as .bak.
    Returns True if saved, False if not (the old file is left untouched)."""
    folder = os.path.dirname(os.path.abspath(path))
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", suffix=".tmp", dir=folder)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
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


async def log(guild, title, text, color=None, file=None, files=None, thumb=None):
    """Post an entry in the mod-logs channel (if it exists)."""
    channel = find_channel(guild, LOG_CHANNEL_ID, LOG_CHANNEL)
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
