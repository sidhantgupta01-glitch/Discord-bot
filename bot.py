import discord
import json
import os
import random
import time
import logging
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()  # reads .env if it exists (local testing only)

# ---------- SETTINGS ----------
TOKEN = os.getenv("TOKEN")  # set in .env locally, or in the host's settings
GAME_LINK = "https://www.roblox.com/games/YOUR_GAME_ID"
WELCOME_CHANNEL = "bot-test"     # name of your welcome channel
VERIFY_CHANNEL = "verify"        # name of your verify channel (for the welcome message link)
AUTO_ROLE = "Member"             # role given after verifying
STAFF_ROLE = "Staff"             # role that can see tickets
TICKET_CATEGORY = "🎫 SUPPORT"   # category tickets go in

# colours used in every embed
BLUE = discord.Color.from_rgb(88, 101, 242)
GREEN = discord.Color.from_rgb(87, 242, 135)
RED = discord.Color.from_rgb(237, 66, 69)
GOLD = discord.Color.from_rgb(254, 231, 92)

intents = discord.Intents.all()
bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)


def make_embed(title, description="", color=BLUE):
    """One place that builds every embed, so they all look the same."""
    embed = discord.Embed(title=title, description=description, color=color)
    if bot.user:
        embed.set_footer(text=bot.user.name, icon_url=bot.user.display_avatar.url)
    return embed


async def reply(ctx, embed, private=False):
    """Send an embed. 'private' = only the user sees it (works for / commands)."""
    if ctx.interaction and private:
        await ctx.send(embed=embed, ephemeral=True)
    else:
        await ctx.send(embed=embed)


# ---------- SLASH COMMAND SYNC ----------
slash_commands = []  # saved copy of the / commands, so new servers get them too


async def sync_guild(guild):
    for cmd in slash_commands:
        bot.tree.add_command(cmd, guild=guild, override=True)
    cmds = await bot.tree.sync(guild=guild)
    print("Synced", len(cmds), "slash commands to", guild.name)


@bot.event
async def on_ready():
    print("Bot is online as", bot.user)
    await bot.change_presence(activity=discord.Game(name="/help"))
    if not slash_commands:
        slash_commands.extend(bot.tree.get_commands())
        # remove old global copies so commands don't show twice
        bot.tree.clear_commands(guild=None)
        await bot.tree.sync()
        # register / commands straight to each server (shows instantly)
        for guild in bot.guilds:
            await sync_guild(guild)


@bot.event
async def on_guild_join(guild):
    await sync_guild(guild)


# ---------- WELCOME ----------
@bot.event
async def on_member_join(member):
    channel = discord.utils.get(member.guild.text_channels, name=WELCOME_CHANNEL)
    if channel is None:
        return
    verify = discord.utils.get(member.guild.text_channels, name=VERIFY_CHANNEL)
    verify_text = verify.mention if verify else "#" + VERIFY_CHANNEL
    embed = make_embed(
        "👋 Welcome to " + member.guild.name + "!",
        "Hey " + member.mention + ", glad you're here!\n\n"
        "✅ **Step 1:** Verify in " + verify_text + "\n"
        "🎮 **Step 2:** [Play the game](" + GAME_LINK + ")",
        GREEN,
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Member", value="#" + str(member.guild.member_count))
    await channel.send(content=member.mention, embed=embed)


# ---------- HELP ----------
@bot.hybrid_command(description="Show all bot commands")
async def help(ctx):
    embed = make_embed("📖 Commands", "Use them with `/` or `!`.")
    embed.add_field(name="🎮 General", value="`/hello` `/game` `/rank` `/leaderboard`", inline=False)
    embed.add_field(name="🛡️ Moderation", value="`/kick` `/ban` `/clear`", inline=False)
    embed.add_field(name="⚙️ Admin", value="`/verifypanel` `/ticketpanel`", inline=False)
    await reply(ctx, embed, private=True)


# ---------- FUN / INFO ----------
@bot.hybrid_command(description="Say hi to the bot")
async def hello(ctx):
    await reply(ctx, make_embed("👋 Hello!", "Hey " + ctx.author.mention + "!"))


@bot.hybrid_command(description="Get the link to our Roblox game")
async def game(ctx):
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label="Play now", emoji="🎮", url=GAME_LINK))
    await ctx.send(embed=make_embed("🎮 Play the game", "Click the button to jump in!", GREEN), view=view)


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
async def kick(ctx, member: discord.Member, *, reason: str = "No reason"):
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't kick", problem, RED), private=True)
        return
    await member.kick(reason=reason)
    embed = make_embed("👢 Member kicked", member.mention + " was kicked.", RED)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    await reply(ctx, embed)


@bot.hybrid_command(description="Ban a member")
@commands.guild_only()
@commands.has_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason: str = "No reason"):
    problem = can_punish(ctx, member)
    if problem:
        await reply(ctx, make_embed("❌ Can't ban", problem, RED), private=True)
        return
    await member.ban(reason=reason)
    embed = make_embed("🔨 Member banned", member.mention + " was banned.", RED)
    embed.add_field(name="Reason", value=reason)
    embed.add_field(name="By", value=ctx.author.mention)
    await reply(ctx, embed)


@bot.hybrid_command(description="Delete messages (1-100)")
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
async def clear(ctx, amount: int):
    if amount < 1 or amount > 100:
        await reply(ctx, make_embed("❌ Invalid amount", "Pick a number from 1 to 100.", RED), private=True)
        return
    if ctx.interaction:  # used as /clear
        await ctx.defer(ephemeral=True)
        deleted = await ctx.channel.purge(limit=amount)
        await ctx.send(embed=make_embed("🧹 Cleared", "Deleted " + str(len(deleted)) + " messages.", GREEN), ephemeral=True)
    else:  # used as !clear (+1 also deletes the !clear message)
        deleted = await ctx.channel.purge(limit=amount + 1)
        await ctx.send(embed=make_embed("🧹 Cleared", "Deleted " + str(len(deleted) - 1) + " messages.", GREEN), delete_after=3)


# ---------- VERIFICATION ----------
class VerifyView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify", emoji="✅", style=discord.ButtonStyle.green, custom_id="verify")
    async def verify(self, interaction, button):
        role = discord.utils.get(interaction.guild.roles, name=AUTO_ROLE)
        if role is None:
            await interaction.response.send_message(embed=make_embed("❌ Error", "The " + AUTO_ROLE + " role doesn't exist. Tell an admin.", RED), ephemeral=True)
            return
        if role in interaction.user.roles:
            await interaction.response.send_message(embed=make_embed("✅ Already verified", "You already have access.", GREEN), ephemeral=True)
            return
        try:
            await interaction.user.add_roles(role, reason="Verified")
        except discord.Forbidden:
            await interaction.response.send_message(embed=make_embed("❌ Error", "My role is below " + AUTO_ROLE + ". Tell an admin to move my role higher.", RED), ephemeral=True)
            return
        await interaction.response.send_message(embed=make_embed("🎉 Verified!", "Welcome! You can now see the whole server.", GREEN), ephemeral=True)


@bot.hybrid_command(description="Post the verify button (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def verifypanel(ctx):
    embed = make_embed(
        "✅ Verification",
        "Welcome to **" + ctx.guild.name + "**!\n\nClick **Verify** below to unlock the server.",
        GREEN,
    )
    if ctx.guild.icon:
        embed.set_thumbnail(url=ctx.guild.icon.url)
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)
    await ctx.channel.send(embed=embed, view=VerifyView())


# ---------- TICKETS ----------
class ConfirmCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=30)

    @discord.ui.button(label="Yes, close it", emoji="🔒", style=discord.ButtonStyle.red)
    async def confirm(self, interaction, button):
        await interaction.response.edit_message(embed=make_embed("🔒 Closing ticket...", "This channel will be deleted.", RED), view=None)
        await interaction.channel.delete(reason="Ticket closed by " + str(interaction.user))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(embed=make_embed("Cancelled", "The ticket stays open."), view=None)


class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.red, custom_id="close_ticket")
    async def close(self, interaction, button):
        await interaction.response.send_message(embed=make_embed("Close this ticket?", "The channel will be deleted.", RED), view=ConfirmCloseView(), ephemeral=True)


class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.blurple, custom_id="open_ticket")
    async def open_ticket(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)  # creating channels can take a few seconds
        guild = interaction.guild
        user = interaction.user
        name = "ticket-" + str(user.id)

        # stop people opening more than one ticket
        existing = discord.utils.get(guild.text_channels, name=name)
        if existing:
            await interaction.followup.send(embed=make_embed("You already have a ticket", "Go to " + existing.mention, RED), ephemeral=True)
            return

        category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
        if category is None:
            category = await guild.create_category(TICKET_CATEGORY)

        # only the user, staff, and the bot can see the channel
        perms = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
        if staff:
            perms[staff] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        channel = await guild.create_text_channel(name, category=category, overwrites=perms, topic="Ticket for " + str(user))
        embed = make_embed(
            "🎫 Ticket opened",
            "Hi " + user.mention + "! Tell us your problem in as much detail as you can.\n"
            "Staff will reply soon. Click **Close Ticket** when you're done.",
        )
        ping = user.mention + (" " + staff.mention if staff else "")
        await channel.send(content=ping, embed=embed, view=CloseView())
        await interaction.followup.send(embed=make_embed("✅ Ticket created", channel.mention, GREEN), ephemeral=True)


@bot.hybrid_command(description="Post the ticket button (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def ticketpanel(ctx):
    embed = make_embed(
        "🎫 Support",
        "Need help, found a bug or want to report someone?\n\nClick **Open Ticket** and a private channel will be made for you.",
    )
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)
    await ctx.channel.send(embed=embed, view=TicketView())


# ---------- LEVELS / XP ----------
XP_FILE = "levels.json"
XP_COOLDOWN = 60  # seconds between XP gains per user (stops spam farming)
last_xp = {}


def load_levels():
    try:
        with open(XP_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}  # no file yet, or it got corrupted: start fresh instead of crashing


levels = load_levels()


def save_levels():
    # write to a temp file first, so a crash mid-save can't corrupt levels.json
    with open(XP_FILE + ".tmp", "w") as f:
        json.dump(levels, f)
    os.replace(XP_FILE + ".tmp", XP_FILE)


def xp_needed(level):
    return (level + 1) * 100  # level 0->1 = 100 XP, 1->2 = 200 XP, ...


def progress_bar(xp, needed, size=12):
    filled = int(size * xp / needed)
    return "🟦" * filled + "⬛" * (size - filled)


@bot.event
async def on_message(message):
    if message.author.bot or message.guild is None:
        return

    uid = str(message.author.id)
    now = time.time()
    if now - last_xp.get(uid, 0) >= XP_COOLDOWN:
        last_xp[uid] = now
        data = levels.setdefault(uid, {"xp": 0, "level": 0})
        data["xp"] += random.randint(15, 25)
        if data["xp"] >= xp_needed(data["level"]):
            data["xp"] -= xp_needed(data["level"])
            data["level"] += 1
            embed = make_embed("🎉 Level up!", message.author.mention + " reached **level " + str(data["level"]) + "**!", GOLD)
            embed.set_thumbnail(url=message.author.display_avatar.url)
            await message.channel.send(embed=embed)
        save_levels()

    await bot.process_commands(message)  # keeps ! commands working


@bot.hybrid_command(description="See your level (or someone else's)")
@commands.guild_only()
async def rank(ctx, member: discord.Member = None):
    member = member or ctx.author
    data = levels.get(str(member.id), {"xp": 0, "level": 0})
    needed = xp_needed(data["level"])
    ranked = sorted(levels, key=lambda u: (levels[u]["level"], levels[u]["xp"]), reverse=True)
    position = ranked.index(str(member.id)) + 1 if str(member.id) in levels else "-"

    embed = make_embed("📊 " + member.display_name + "'s rank", color=GOLD)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="Level", value=str(data["level"]))
    embed.add_field(name="XP", value=str(data["xp"]) + " / " + str(needed))
    embed.add_field(name="Rank", value="#" + str(position))
    embed.add_field(name="Progress", value=progress_bar(data["xp"], needed), inline=False)
    await reply(ctx, embed)


@bot.hybrid_command(description="Top 10 most active members")
@commands.guild_only()
async def leaderboard(ctx):
    top = sorted(levels.items(), key=lambda x: (x[1]["level"], x[1]["xp"]), reverse=True)[:10]
    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, (uid, data) in enumerate(top):
        member = ctx.guild.get_member(int(uid))
        name = member.mention if member else "*Left the server*"
        badge = medals[i] if i < 3 else "**" + str(i + 1) + ".**"
        lines.append(badge + " " + name + " — Level " + str(data["level"]) + " (" + str(data["xp"]) + " XP)")
    embed = make_embed("🏆 Leaderboard", "\n".join(lines) or "No one has XP yet. Start chatting!", GOLD)
    await reply(ctx, embed)


# ---------- KEEP BUTTONS WORKING AFTER RESTART ----------
async def setup_hook():
    bot.add_view(VerifyView())
    bot.add_view(TicketView())
    bot.add_view(CloseView())

bot.setup_hook = setup_hook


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
    elif isinstance(error, commands.NoPrivateMessage):
        text = "That command only works in the server, not in DMs."
    else:
        print("Command error in", ctx.command, ":", repr(error))
        text = "Something went wrong. Try again in a moment."
    try:
        await reply(ctx, make_embed("❌ Error", text, RED), private=True)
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
