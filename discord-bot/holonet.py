"""Galactic HoloNet guild builder and private ticket desk."""
import json
import re
import asyncio
import logging
import os
import sqlite3
from collections import defaultdict
from pathlib import Path

import discord
from discord import app_commands

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("holonet")
root = Path(os.getenv("DATA_DIR", "data"))
root.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(root / "holonet.sqlite3")
db.execute("CREATE TABLE IF NOT EXISTS objects (guild INTEGER, k TEXT, id INTEGER, PRIMARY KEY(guild,k))")
db.execute("CREATE TABLE IF NOT EXISTS tickets (channel INTEGER PRIMARY KEY, guild INTEGER, author INTEGER, kind TEXT, closed INTEGER DEFAULT 0)")
db.commit()
locks = defaultdict(asyncio.Lock)
ROLES = {"Agent": 0x617AC2, "Staff": 0xCA9951, "Moderator": 0xE59942, "Editor": 0x44C1DC, "Group Mentor": 0x83C391,
         "Group Representative": 0xB19ADE, "Member": 0xA4B4C8}
DESKS = {"News tip": "Editor", "Group support": "Group Mentor",
         "Incident report": "Moderator", "Appeal": "Moderator"}
PROMPTS = {"News tip": "Share the headline, source, organizer and timing.",
           "Group support": "Describe your VRChat or Discord group, current setup and the help you need.",
           "Incident report": "Include the date, location, rule involved and firsthand account. Attach relevant redacted evidence here.",
           "Appeal": "Give the case reference, decision under review, new context and requested change."}
PUBLIC_CASE_FRONT = ("blacklistable-offences", "active-blacklist-cases", "active-info-cases")
LAYOUT = {
    "Welcome": ["welcome", "rules", "announcements"],
    "HoloNet News": ["network-news", "events", "group-spotlights"],
    "Community": ["general", "group-directory", "recruitment", "Community Lounge"],
    "New Group Support": ["getting-started", "organizer-help", "resource-exchange"],
    "Moderation Hub": ["reviewed-advisories", "reports-and-appeals"],
    "Public Blacklist Cases": [*PUBLIC_CASE_FRONT, "case-registry-guide", "public-case-notices", "case-corrections", "case-outcomes"],
    "Case Review": ["agent-assignments", "case-review", "publication-drafts"],
    "Ticket Desk": ["open-a-ticket"],
    "Private Tickets": [], "Closed Tickets": [],
    "Staff": ["staff-coordination", "Staff Briefing"],
}
READ_ONLY = {*LAYOUT["Public Blacklist Cases"],"welcome","rules","announcements","network-news","events","group-spotlights",
             "getting-started","reviewed-advisories","reports-and-appeals","open-a-ticket"}
PUBLISH = {**dict.fromkeys(LAYOUT["Public Blacklist Cases"], "Staff"),"announcements":"Moderator","network-news":"Editor","events":"Editor",
           "group-spotlights":"Editor","getting-started":"Group Mentor","reviewed-advisories":"Moderator"}
SEEDS = {
    "blacklistable-offences": "**Conduct staff may review for a blacklist**\nTargeted harassment or credible threats; sharing private identifying information without consent; coordinated raids or retaliation; deliberate fabrication of evidence; or repeated serious violations after a documented warning. Staff consider context, evidence, severity and the rules in effect. In-character rivalries and disagreements alone are insufficient. Submit concerns privately through the ticket desk. Each community makes its own moderation decisions.",
    "active-blacklist-cases": "**Active blacklist decisions**\nStaff publish one redacted notice per reviewed, active decision. Include the case reference, confirmed conduct, scope, effective date, next review date and appeal route. Link corrections or outcomes on the original notice when the status changes. Keep private evidence in the ticket.",
    "active-info-cases": "**Active information cases**\nStaff may post a neutral request for information or a verified update while a matter is being clarified. An information case carries no blacklist decision. Use a case reference, what needs clarification, and a review date. Keep unverified identities and accusations private. Send firsthand information through the ticket desk and cite the reference.",
    "case-registry-guide":"**Public case registry**\nFind reviewed notices in #public-case-notices. Check #case-corrections and #case-outcomes for later decisions under the same case reference. For a correction or appeal, open a private Appeal ticket. Each community decides how to act on a notice.",
    "publication-drafts":"**Private publication workflow**\nAgents prepare a short draft for Staff. Include a case reference, reviewed finding, scope, decision date and next review date. Keep witness identities, private evidence and ticket links out of the public summary. Staff manually post the approved text in #public-case-notices. If a decision changes, update the original notice and post the change under the same reference.",
    "agent-assignments":"**Case assignments**\nUse a case reference, assigned reviewer, review question and due date. A Moderator can share a redacted brief here for Agent review. Ticket evidence stays in the original restricted channel.",
    "welcome":"**Welcome to Galactic HoloNet.** We share Star Wars RP news and help new groups on VRChat and Discord. Read the rules, introduce your group in the directory, or open a private ticket.",
    "rules":"**Community rules**\nRespect members and organizers. Keep in-character rivalries in roleplay. Credit sources and correct mistakes. Ask before representing another group. Keep reports and evidence private. No harassment, raids, retaliation, or personal information.",
    "getting-started":"**Starting a group**\nWrite a short profile with your era, faction, platform and meeting time. Name a host for your first session and explain how new players join. Open a Group support ticket for help planning your launch.",
    "reports-and-appeals":"Open an Incident report or Appeal in the ticket desk. Give the date, context and relevant evidence. Include the case reference for appeals. Each group makes its own moderation decisions.",
    "open-a-ticket":"**Contact the HoloNet desk**\nSelect a request type to open a private channel. You can attach evidence directly in your ticket. Staff archive resolved tickets.",
}

def lookup(guild, key):
    row = db.execute("SELECT id FROM objects WHERE guild=? AND k=?", (guild.id,key)).fetchone()
    return row[0] if row else 0

def remember(guild, key, obj):
    with db:
        db.execute("INSERT OR REPLACE INTO objects VALUES (?,?,?)", (guild.id,key,obj.id))

def role(guild, name):
    return guild.get_role(lookup(guild, "role/"+name))

def channel(guild, name):
    return guild.get_channel(lookup(guild, "channel/"+name))

def access(guild, private=False):
    return {guild.default_role: discord.PermissionOverwrite(view_channel=not private),
            guild.me: discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)}

async def ensure(guild, key, resolver, create):
    obj = resolver(lookup(guild,key))
    if obj is None:
        obj = await create()
        remember(guild,key,obj)
    return obj

class Desk(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.select(custom_id="holonet:desk:v1",placeholder="Choose a ticket type",
                       options=[discord.SelectOption(label=name) for name in DESKS])
    async def select(self, interaction, select):
        kind = interaction.data["values"][0]
        await interaction.response.defer(ephemeral=True,thinking=True)
        g = interaction.guild
        async with locks[g.id]:
            category = channel(g,"Private Tickets")
            handler = role(g,DESKS[kind])
            if not category or not handler:
                return await interaction.followup.send("Ask an administrator to run /setup-holonet to repair the desk.",ephemeral=True)
            rows = db.execute("SELECT channel FROM tickets WHERE guild=? AND author=? AND kind=? AND closed=0",(g.id,interaction.user.id,kind))
            for (cid,) in rows:
                if g.get_channel(cid):
                    return await interaction.followup.send(f"Your open ticket is <#{cid}>.",ephemeral=True)
            overwrites = access(g,True)
            for member in [interaction.user,handler]:
                overwrites[member] = discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True,attach_files=True)
            ticket = await g.create_text_channel(kind.lower().replace(" ","-")+"-"+str(interaction.id)[-7:],category=category,overwrites=overwrites)
            with db:
                db.execute("INSERT INTO tickets(channel,guild,author,kind) VALUES(?,?,?,?)",(ticket.id,g.id,interaction.user.id,kind))
            await ticket.send(f"**{kind} · {ticket.id}**\n{PROMPTS[kind]}\nAssigned desk: {DESKS[kind]}. Staff can use /holonet-close-ticket when resolved.")
            await interaction.followup.send(f"Your private ticket is {ticket.mention}.",ephemeral=True)

    async def on_error(self, interaction, error, item):
        log.error("Ticket creation error",exc_info=error)
        await interaction.followup.send("The ticket could not be fully opened. Check the bot permissions and try again.",ephemeral=True)

async def welcome_member(member: discord.Member):
    if member.bot:
        return
    guild = member.guild
    destination = channel(guild, "welcome")
    if destination is None:
        return

    def link(name):
        target = channel(guild, name)
        return target.mention if target else "#" + name

    message = (
        f"**Incoming transmission** 🛰️ Welcome to Galactic HoloNet, {member.mention}!\n"
        "Whether you’re starting your first Star Wars RP group or bringing news from an established crew, "
        "there’s a place for you here. We connect VRChat and Discord communities across every era and faction.\n\n"
        f"Start with {link('rules')}, then introduce yourself in {link('general')}. "
        f"If you represent a group, tell us about it in {link('group-directory')}. "
        f"For help getting started or to contact staff privately, visit {link('open-a-ticket')}.\n\n"
        "May the Force be with you!"
    )
    try:
        await destination.send(message, allowed_mentions=discord.AllowedMentions(users=[member]))
    except discord.HTTPException:
        log.exception("Could not send the welcome message in guild %s", guild.id)


@app_commands.command(name="setup-holonet",description="Build or repair this server’s Galactic HoloNet layout")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def setup(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True,thinking=True)
    g = interaction.guild
    async with locks[g.id]:
        for name, color in ROLES.items():
            await ensure(g,"role/"+name,g.get_role,lambda: g.create_role(name=name,colour=discord.Colour(color),permissions=discord.Permissions.none()))
        for category_name, names in LAYOUT.items():
            private = category_name in {"Private Tickets","Closed Tickets","Staff","Case Review"}
            overwrites = access(g,private)
            if category_name == "Staff":
                for name in set(DESKS.values()):
                    overwrites[role(g,name)] = discord.PermissionOverwrite(view_channel=True,send_messages=True)
            if category_name == "Case Review":
                for name in ("Agent", "Staff", "Moderator"):
                    overwrites[role(g,name)] = discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True)
            category = await ensure(g,"channel/"+category_name,g.get_channel,lambda: g.create_category(category_name,overwrites=overwrites))
            if category_name == "Staff" and not category.overwrites_for(role(g,"Staff")).view_channel:
                await category.set_permissions(role(g,"Staff"),view_channel=True,send_messages=True,read_message_history=True)
            for name in names:
                kwargs = {"category":category}
                if name in READ_ONLY:
                    perms = access(g)
                    perms[g.default_role] = discord.PermissionOverwrite(view_channel=True,send_messages=False,create_public_threads=False,create_private_threads=False,send_messages_in_threads=False)
                    if name in PUBLISH:
                        perms[role(g,PUBLISH[name])] = discord.PermissionOverwrite(send_messages=True)
                    kwargs["overwrites"] = perms
                factory = g.create_voice_channel if name in {"Community Lounge","Staff Briefing"} else g.create_text_channel
                ch = await ensure(g,"channel/"+name,g.get_channel,lambda: factory(name,**kwargs))
                if name in SEEDS:
                    msgid = lookup(g,"seed/"+name)
                    if msgid:
                        try:
                            await ch.fetch_message(msgid)
                            continue
                        except discord.NotFound:
                            pass
                    options = {"view":Desk()} if name=="open-a-ticket" else {}
                    msg = await ch.send(SEEDS[name],**options)
                    remember(g,"seed/"+name,msg)
            if category_name == "Public Blacklist Cases":
                # Position existing installations as well as fresh builds.
                front = [channel(g, name) for name in PUBLIC_CASE_FRONT]
                if category.text_channels[:len(front)] != front:
                    await front[0].move(beginning=True, category=category, sync_permissions=False)
                    for previous, current in zip(front, front[1:]):
                        await current.move(after=previous, category=category, sync_permissions=False)
    await interaction.followup.send("HoloNet is ready. Assign Agent and Staff for case review and publishing, and assign desk roles for ticket access. Members can now use the ticket desk.",ephemeral=True)

@app_commands.command(name="holonet-close-ticket",description="Archive the current HoloNet ticket for its assigned desk")
@app_commands.guild_only()
async def close(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True,thinking=True)
    g = interaction.guild
    async with locks[g.id]:
        row = db.execute("SELECT kind,closed FROM tickets WHERE channel=? AND guild=?",(interaction.channel_id,g.id)).fetchone()
        if not row or row[1]:
            return await interaction.followup.send("Use this in an open HoloNet ticket.",ephemeral=True)
        handler = role(g,DESKS[row[0]])
        if not interaction.permissions.administrator and handler not in interaction.user.roles:
            return await interaction.followup.send("Only the assigned desk or an administrator can close this ticket.",ephemeral=True)
        archive = channel(g,"Closed Tickets")
        if not archive or not handler:
            return await interaction.followup.send("Run /setup-holonet to repair the archive or role.",ephemeral=True)
        perms = access(g,True)
        perms[handler] = discord.PermissionOverwrite(view_channel=True,send_messages=False,read_message_history=True)
        await interaction.channel.edit(category=archive,overwrites=perms)
        with db:
            db.execute("UPDATE tickets SET closed=1 WHERE channel=?",(interaction.channel_id,))
    await interaction.followup.send("Archived. The assigned desk can read the record.",ephemeral=True)


@app_commands.command(name="blacklist-alert", description="Notify everyone of a published active blacklist notice")
@app_commands.guild_only()
@app_commands.describe(notice="Copy Message Link from the published notice in active-blacklist-cases",
                       confirm="Choose True to send the @everyone announcement")
async def blacklist_alert(interaction: discord.Interaction, notice: str, confirm: bool = False):
    guild = interaction.guild
    if not (interaction.permissions.administrator or role(guild, "Staff") in interaction.user.roles):
        return await interaction.response.send_message("Only HoloNet Staff or a server administrator can send this alert.", ephemeral=True)
    target = channel(guild, "active-blacklist-cases")
    if not target:
        return await interaction.response.send_message("Run /setup-holonet first to create the active case registry.", ephemeral=True)
    match = re.fullmatch(r"https://(?:www\.)?discord\.com/channels/([0-9]+)/([0-9]+)/([0-9]+)", notice.strip())
    if not match or (int(match[1]), int(match[2])) != (guild.id, target.id):
        return await interaction.response.send_message(f"Copy the message link from a published case in {target.mention}.", ephemeral=True)
    if not confirm:
        return await interaction.response.send_message(f"This will mention everyone in {target.mention}. Run the command with confirm: True to send.", ephemeral=True)
    await interaction.response.defer(ephemeral=True, thinking=True)
    async with locks[guild.id]:
        permissions = target.permissions_for(guild.me)
        if not all((permissions.view_channel, permissions.send_messages, permissions.read_message_history, permissions.mention_everyone)):
            return await interaction.followup.send(f"Grant the bot View Channel, Send Messages, Read Message History and Mention @everyone in {target.mention}.", ephemeral=True)
        message_id = int(match[3])
        key = "alert/" + str(message_id)
        if lookup(guild, key):
            return await interaction.followup.send("This notice already has an announcement.", ephemeral=True)
        try:
            original = await target.fetch_message(message_id)
            if original.author.bot:
                return await interaction.followup.send("Choose the staff-authored case notice.", ephemeral=True)
            alert = await target.send(f"@everyone **New active blacklist case**\nRead the published staff notice: {original.jump_url}",
                                      allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False))
        except discord.NotFound:
            return await interaction.followup.send("The linked notice is no longer available.", ephemeral=True)
        except discord.HTTPException:
            return await interaction.followup.send("Discord could not confirm delivery. Check the registry before retrying.", ephemeral=True)
        remember(guild, key, alert)
    await interaction.followup.send(f"Published: {alert.jump_url}", ephemeral=True)


def install(host):
    client = host.bot
    client.tree.add_command(setup)
    client.tree.add_command(close)
    client.tree.add_command(blacklist_alert)
    original_setup = client.setup_hook
    async def setup_hook():
        client.add_view(Desk())
        await original_setup()
    client.setup_hook = setup_hook
    prior_join = client.on_member_join
    async def on_member_join_with_holonet(member):
        await prior_join(member)
        if member.guild.id == host.GUILD_ID:
            await welcome_member(member)
    client.on_member_join = on_member_join_with_holonet
