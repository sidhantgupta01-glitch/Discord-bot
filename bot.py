import asyncio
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
    lines = [
        "**🎮 General** · `/game` `/rank` `/leaderboard`",
        "**🕹️ Games** · `/trivia` `/obby`",
    ]
    perms = ctx.author.guild_permissions if ctx.guild else None
    if perms and (perms.kick_members or perms.ban_members or perms.manage_messages):
        lines.append("**🛡️ Moderation** · `/kick` `/ban` `/clear`")
    if perms and perms.administrator:
        lines.append("**⚙️ Admin** · `/ping` `/verifypanel` `/ticketpanel`")
    await reply(ctx, make_embed("📖 Commands", "\n".join(lines)), private=True)


# ---------- FUN / INFO ----------
@bot.hybrid_command(description="Check the bot is online (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def ping(ctx):
    ms = round(bot.latency * 1000)
    await reply(ctx, make_embed("🟢 Online", "Bot is running. Latency: **" + str(ms) + " ms**", GREEN), private=True)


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
    try:
        await member.kick(reason=reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to kick members.", RED), private=True)
        return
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
    try:
        await member.ban(reason=reason)
    except discord.Forbidden:
        await reply(ctx, make_embed("❌ Missing permission", "I don't have permission to ban members.", RED), private=True)
        return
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
    if not ctx.channel.permissions_for(ctx.guild.me).manage_messages:
        await reply(ctx, make_embed("❌ Missing permission", "I need **Manage Messages** in this channel.", RED), private=True)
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
opening_tickets = set()  # users whose ticket is being made right now (stops double clicks)


def can_close(interaction):
    """Ticket creator, Staff or admins can close."""
    user = interaction.user
    if user.guild_permissions.administrator:
        return True
    staff = discord.utils.get(interaction.guild.roles, name=STAFF_ROLE)
    if staff and staff in user.roles:
        return True
    return interaction.channel.name == "ticket-" + str(user.id)


NO_CLOSE = "Only the ticket creator or Staff can close this."


class ConfirmCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=30)

    @discord.ui.button(label="Yes, close it", emoji="🔒", style=discord.ButtonStyle.red)
    async def confirm(self, interaction, button):
        if not can_close(interaction):
            await interaction.response.edit_message(embed=make_embed("❌ Not allowed", NO_CLOSE, RED), view=None)
            return
        await interaction.response.edit_message(embed=make_embed("🔒 Closing ticket...", "This channel will be deleted.", RED), view=None)
        try:
            await interaction.channel.delete(reason="Ticket closed by " + str(interaction.user))
        except discord.Forbidden:
            await interaction.followup.send(embed=make_embed("❌ Missing permission", "I can't delete this channel. Give me **Manage Channels**.", RED), ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(embed=make_embed("Cancelled", "The ticket stays open."), view=None)


class CloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close Ticket", emoji="🔒", style=discord.ButtonStyle.red, custom_id="close_ticket")
    async def close(self, interaction, button):
        if not can_close(interaction):
            await interaction.response.send_message(embed=make_embed("❌ Not allowed", NO_CLOSE, RED), ephemeral=True)
            return
        await interaction.response.send_message(embed=make_embed("Close this ticket?", "The channel will be deleted.", RED), view=ConfirmCloseView(), ephemeral=True)


class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", emoji="🎫", style=discord.ButtonStyle.blurple, custom_id="open_ticket")
    async def open_ticket(self, interaction, button):
        guild = interaction.guild
        user = interaction.user
        if user.id in opening_tickets:  # second click while the first is still working
            await interaction.response.send_message(embed=make_embed("⏳ Hold on", "Your ticket is already being made.", GOLD), ephemeral=True)
            return
        opening_tickets.add(user.id)
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await self.make_ticket(interaction, guild, user)
        finally:
            opening_tickets.discard(user.id)

    async def make_ticket(self, interaction, guild, user):
        def fail(title, text):
            return interaction.followup.send(embed=make_embed(title, text, RED), ephemeral=True)

        name = "ticket-" + str(user.id)
        existing = discord.utils.get(guild.text_channels, name=name)
        if existing:
            await fail("You already have a ticket", "Go to " + existing.mention)
            return

        staff = discord.utils.get(guild.roles, name=STAFF_ROLE)
        if staff is None:
            await fail("❌ Tickets not set up", "The **" + STAFF_ROLE + "** role doesn't exist. Tell an admin.")
            return
        if not guild.me.guild_permissions.manage_channels:
            await fail("❌ Missing permission", "I need **Manage Channels** to make tickets. Tell an admin.")
            return

        # only the user, staff, and the bot can see the channel
        perms = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, read_message_history=True),
            staff: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
        }
        try:
            category = discord.utils.get(guild.categories, name=TICKET_CATEGORY)
            if category is None:
                category = await guild.create_category(TICKET_CATEGORY)
            channel = await guild.create_text_channel(name, category=category, overwrites=perms, topic="Ticket for " + str(user))
        except discord.Forbidden:
            await fail("❌ Missing permission", "I couldn't make the ticket channel. Tell an admin to check my permissions.")
            return

        embed = make_embed(
            "🎫 Ticket opened",
            "Hi " + user.mention + "! Tell us your problem in as much detail as you can.\n"
            "Staff will reply soon. Click **Close Ticket** when you're done.",
        )
        await channel.send(content=user.mention + " " + staff.mention, embed=embed, view=CloseView())
        await interaction.followup.send(embed=make_embed("✅ Ticket created", channel.mention, GREEN), ephemeral=True)


@bot.hybrid_command(description="Post the ticket button (admin)")
@commands.guild_only()
@commands.has_permissions(administrator=True)
async def ticketpanel(ctx):
    embed = make_embed(
        "🎫 Support",
        "Need help, found a bug or want to report someone?\n\nClick **Open Ticket** and a private channel will be made for you.",
        GOLD,
    )
    if ctx.interaction:
        await ctx.send("Panel posted.", ephemeral=True)
    await ctx.channel.send(embed=embed, view=TicketView())


# ---------- LEVELS / XP ----------
XP_FILE = "levels.json"
XP_COOLDOWN = 60  # seconds between XP gains per user (stops spam farming)
last_xp = {}


def clean_levels(raw):
    """Keep only valid data shaped like {guild_id: {user_id: {"xp": int, "level": int}}}."""
    good = {}
    if not isinstance(raw, dict):
        return good
    for gid, users in raw.items():
        if not (str(gid).isdigit() and isinstance(users, dict)):
            continue  # also drops the old global format (user IDs at the top)
        for uid, d in users.items():
            if not str(uid).isdigit() or not isinstance(d, dict):
                continue
            xp, lvl = d.get("xp"), d.get("level")
            if isinstance(xp, int) and isinstance(lvl, int) and xp >= 0 and lvl >= 0:
                good.setdefault(str(gid), {})[str(uid)] = {"xp": xp, "level": lvl}
    return good


def load_levels():
    try:
        with open(XP_FILE) as f:
            return clean_levels(json.load(f))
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


def add_xp(guild, member, amount):
    """Give XP. Returns the new level if they levelled up, else None."""
    data = levels.setdefault(str(guild.id), {}).setdefault(str(member.id), {"xp": 0, "level": 0})
    data["xp"] += amount
    up = None
    while data["xp"] >= xp_needed(data["level"]):
        data["xp"] -= xp_needed(data["level"])
        data["level"] += 1
        up = data["level"]
    save_levels()
    return up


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


@bot.event
async def on_message(message):
    if message.author.bot or message.guild is None:
        return

    key = (message.guild.id, message.author.id)
    now = time.time()
    if now - last_xp.get(key, 0) >= XP_COOLDOWN:
        last_xp[key] = now
        new_level = add_xp(message.guild, message.author, random.randint(15, 25))
        if new_level:
            embed = make_embed("🎉 Level up!", message.author.mention + " reached **level " + str(new_level) + "**!", GOLD)
            embed.set_thumbnail(url=message.author.display_avatar.url)
            await message.channel.send(embed=embed)

    await bot.process_commands(message)  # keeps ! commands working


@bot.hybrid_command(description="See your level (or someone else's)")
@commands.guild_only()
async def rank(ctx, member: discord.Member = None):
    member = member or ctx.author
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
    await reply(ctx, embed)


# ---------- GAMES ----------
TRIVIA = [
    ("What is Roblox's in-game currency called?", ["Robux", "Bloxcoins", "Tix", "Gems"], 0),
    ("What language are Roblox games scripted in?", ["Python", "Luau", "JavaScript", "C#"], 1),
    ("What is the app used to build Roblox games?", ["Roblox Studio", "Blox Maker", "Unity", "Roblox Forge"], 0),
    ("What sound did Roblox characters famously make when they died?", ["Boom", "Oof", "Ouch", "Bonk"], 1),
    ("What's the name of the default Roblox character model with 15 parts?", ["R6", "R15", "R30", "Blocky"], 1),
    ("Which service saves player data between sessions?", ["DataStoreService", "SaveService", "PlayerStorage", "CloudSave"], 0),
    ("What do you call a game made of jumping obstacles?", ["Tycoon", "Simulator", "Obby", "RPG"], 2),
    ("In Studio, which object holds the 3D world?", ["Lighting", "Workspace", "StarterGui", "ServerStorage"], 1),
]
GAME_XP = 30


class TriviaView(discord.ui.View):
    def __init__(self, player, answers, correct):
        super().__init__(timeout=20)
        self.player = player
        self.correct = correct
        for i, text in enumerate(answers):
            button = discord.ui.Button(label=text, style=discord.ButtonStyle.blurple)
            button.callback = self.make_callback(i)
            self.add_item(button)

    def make_callback(self, choice):
        async def callback(interaction):
            if interaction.user != self.player:
                await interaction.response.send_message("This isn't your question! Use `/trivia`.", ephemeral=True)
                return
            for i, b in enumerate(self.children):
                b.disabled = True
                if i == self.correct:
                    b.style = discord.ButtonStyle.green
                elif i == choice:
                    b.style = discord.ButtonStyle.red
            if choice == self.correct:
                add_xp(interaction.guild, self.player, GAME_XP)
                embed = make_embed("✅ Correct!", "+" + str(GAME_XP) + " XP", GREEN)
            else:
                embed = make_embed("❌ Wrong!", "Better luck next time.", RED)
            self.stop()
            await interaction.response.edit_message(embed=embed, view=self)
        return callback


@bot.hybrid_command(description="Answer a Roblox trivia question for XP")
@commands.guild_only()
async def trivia(ctx):
    question, answers, correct = random.choice(TRIVIA)
    await ctx.send(embed=make_embed("🧠 Roblox Trivia", question + "\n\n*20 seconds to answer!*", GOLD), view=TriviaView(ctx.author, answers, correct))


class ObbyView(discord.ui.View):
    STAGES = 5

    def __init__(self, player):
        super().__init__(timeout=30)
        self.player = player
        self.stage = 1
        for label, emoji in (("Left", "⬅️"), ("Middle", "⬆️"), ("Right", "➡️")):
            button = discord.ui.Button(label=label, emoji=emoji, style=discord.ButtonStyle.grey)
            button.callback = self.jump
            self.add_item(button)

    def screen(self, text=""):
        track = "🟩" * (self.stage - 1) + "🧍" + "⬜" * (self.STAGES - self.stage) + "🏁"
        return make_embed("🏃 Obby Run — Stage " + str(self.stage) + "/" + str(self.STAGES),
                          track + "\n\n" + (text or "One of the 3 platforms is fake. Pick where to jump!"), BLUE)

    async def jump(self, interaction):
        if interaction.user != self.player:
            await interaction.response.send_message("This isn't your obby! Use `/obby`.", ephemeral=True)
            return
        if random.randint(1, 3) == 1:  # 1 in 3 chance the platform was fake
            for b in self.children:
                b.disabled = True
            self.stop()
            embed = make_embed("💀 Oof!", "You fell on stage " + str(self.stage) + ". Try again with `/obby`.", RED)
            await interaction.response.edit_message(embed=embed, view=self)
            return
        if self.stage == self.STAGES:
            for b in self.children:
                b.disabled = True
            self.stop()
            reward = GAME_XP * 3
            add_xp(interaction.guild, self.player, reward)
            embed = make_embed("🏆 You beat the obby!", "+" + str(reward) + " XP", GREEN)
            await interaction.response.edit_message(embed=embed, view=self)
            return
        self.stage += 1
        await interaction.response.edit_message(embed=self.screen("✅ Safe! Keep going..."), view=self)


@bot.hybrid_command(description="Run a 5-stage obby, win XP if you finish")
@commands.guild_only()
async def obby(ctx):
    view = ObbyView(ctx.author)
    await ctx.send(embed=view.screen(), view=view)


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
    elif isinstance(error, commands.BotMissingPermissions):
        text = "I'm missing permissions for that. Tell an admin."
    elif isinstance(error, commands.NoPrivateMessage):
        text = "That command only works in the server, not in DMs."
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
