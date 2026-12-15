"""Quick checks. Run before pushing:  TOKEN= venv/bin/python test_bot.py"""
import io
import json
import os
import tempfile

os.chdir(tempfile.mkdtemp())  # never touch the real data files
import bot  # noqa: E402
import discord  # noqa: E402

assert len(bot.bot.tree.get_commands()) == 42

# safe saves + backup + corrupt restore
assert bot.save_json("x.json", {"a": 1}) and bot.save_json("x.json", {"a": 2})
assert json.load(open("x.json.bak")) == {"a": 1}
open("x.json", "w").write("{broken")
assert bot.load_json("x.json") == {"a": 1}
assert any(f.startswith("x.json.corrupt") for f in os.listdir("."))
assert bot.save_json("x.json", {"s": {1}}) is False and json.load(open("x.json.bak")) == {"a": 1}

# lock restores exact old values
po = discord.PermissionOverwrite(send_messages=True)
state = bot.lock_state(po, None)
for field in bot.LOCK_FIELDS:
    setattr(po, field, False)
bot.apply_unlock(po, state)
assert po.send_messages is True and po.create_public_threads is None

# scam filter
assert bot.scam_reason("free robux at robiox.com/login")
assert bot.scam_reason("https://discord-nitro.gift/x")
assert not bot.scam_reason("play on roblox.com")
assert bot.scam_reason("[roblox.com/login](https://evil.tld/x)") == "masked fake link"
assert not bot.scam_reason("[roblox](https://www.roblox.com/games/1)")

# deleted/edited message log text: exact, links defanged, can't break out of the code block
q = bot.quote("hi https://evil.tld/x ```")
assert "evil[.]tld" in q and q.count("```") == 2
assert bot.quote("") == "```(no text)```" and len(bot.quote("a" * 5000)) < 1600
e = bot.discord.Embed(title="T", description="D").add_field(name="F", value="V")
assert bot.embed_text(e) == "\n    [embed] T\n    D\n    F: V", bot.embed_text(e)

# old transcripts get cleaned
os.makedirs(bot.TRANSCRIPT_DIR)
old = os.path.join(bot.TRANSCRIPT_DIR, "old.txt")
open(old, "w").close()
os.utime(old, (0, 0))
assert bot.backup_transcript("ticket-1", b"hi") and not os.path.exists(old)

# level role milestones
assert bot.level_role_name(4) is None and bot.level_role_name(5) == "Rookie 🌱"
assert bot.level_role_name(49) == "Hero ⚡" and bot.level_role_name(150) == "Immortal 🌌"
print("all tests passed")

# chat XP saves are batched; level-ups save at once
class G: id = 1
class M: id = 2
bot.levels.clear(); bot.last_xp_save = 0
bot.add_xp(G, M, 1, chat=True)
first = os.path.getmtime(bot.XP_FILE)
os.remove(bot.XP_FILE)
bot.add_xp(G, M, 1, chat=True)
assert not os.path.exists(bot.XP_FILE), "second chat XP within 30s should not save"
assert bot.add_xp(G, M, 200, chat=True) == 1 and os.path.exists(bot.XP_FILE), "level-up saves now"
print("xp batching ok")

# rank card renders
from PIL import Image
_av = io.BytesIO(); Image.new("RGB", (64, 64), "red").save(_av, "PNG")
_card = bot.rank_card(_av.getvalue(), "Tester", 3, 50, 200, 1)
assert Image.open(_card).size == (934, 282)
_g = {"prize": "P", "winners": 2, "end": 1, "host": 5, "entrants": [1, 2, 3]}
assert [f.value for f in bot.giveaway_embed(_g).fields][:2] == ["2", "3"]

import asyncio
from unittest.mock import AsyncMock, MagicMock

async def _leave_tests():
    msg = MagicMock(id=999)
    bot.giveaways["999"] = {"end": 9e12, "entrants": [5], "prize": "x", "guild": 1, "channel": 1, "winners": 1, "host": 1}
    bot.save_json = lambda *a: True
    def inter():
        i = MagicMock(); i.user.id = 5; i.response.edit_message = AsyncMock(); return i
    v = bot.LeaveGiveawayView(msg)
    await v.stay.callback(inter())
    assert bot.giveaways["999"]["entrants"] == [5]
    v = bot.LeaveGiveawayView(msg)
    await v.leave.callback(inter())
    assert bot.giveaways["999"]["entrants"] == []
    t1 = bot.giveaway_edits["999"]; bot.schedule_count_edit(msg)
    assert bot.giveaway_edits["999"] is t1  # debounced: one task
    t1.cancel()
    bot.giveaways.pop("999")

_save = bot.save_json
asyncio.run(_leave_tests())
bot.save_json = _save
m = bot.BugModal()
assert len(m.children) == 4 and m.upload.component.required is False
print("ui ok")

assert bot.parse_sale("Bob bought **Speed Pass** for 50 Robux") == ("Bob", "Speed Pass", 50)
assert bot.parse_sale("Bob bought **X** for ? Robux") == ("Bob", "X", None)
assert bot.parse_sale("hello") is None and bot.parse_sale(None) is None
_s = bot.sales_summary([("Bob", "A", 100), ("Amy", "A", 50), ("Bob", "B", None)], 7)
assert "**3** sales" in _s and "**150** Robux" in _s and "**105**" in _s and "unknown price" in _s and "A × 2" in _s
assert "Top items" not in bot.sales_summary([], 1)
print("sales ok")
