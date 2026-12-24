# Everything a bot can do, one command each. Write !help in a group.
import asyncio
import math
import random
import time

from nookup import Audio, Bot, BuiltinTrack, Button, Embed, Field, File, Modal, NewPoll, NotRoomManager, Option, Permission, Scene, Video

HELP = """**Commands**
`!me` who I am
`!poll Question | Yes | No` a poll
`!file` a file
`!card` an embed with buttons
`!say` a sound in the call
`!film <link>` a video as a shared screen
`!record` listens for five seconds and tells who spoke
`!walk` a walk in the room
`!night` the room at night (the room chief must allow it)
`!speaker` music on the speaker (same)
`!bye` leaves the call
`/dice` and `/review` in the menu"""

bot = Bot.from_env()
bot.permissions(Permission)  # All of them. Declare only what your bot uses.


@bot.command("help")
async def help(ctx):
    await ctx.reply(HELP)


@bot.command("me")
async def me(ctx):
    me = await ctx.client.http.me()
    await ctx.reply(f"I am **{me.name}** (@{me.username}), in {me.group_count} groups. My id is `{me.id}`.")


@bot.command("poll")
async def poll(ctx):
    question, *options = [p.strip() for p in ctx.rest.split("|") if p.strip()] or ["Shall we play?"]
    await ctx.send(NewPoll(question, options or ["Yes", "No"], duration=NewPoll.ONE_HOUR))


@bot.command("file")
async def file(ctx):
    await ctx.reply("Here it is.", files=[File("hello.txt", "Hello from a bot!")])


@bot.command("card")
async def card(ctx):
    embed = Embed(title="Friday party", description="Everyone is **welcome**.", color=0x6C00FF).field("Time", "8 pm", inline=True).field("Place", "Here", inline=True)
    await ctx.reply(embed, buttons=[Button("coming:yes", "I am coming", "success"), Button("coming:no", "Not this time", "secondary")])


@bot.button("coming")
async def coming(ctx):
    await ctx.reply_private("See you there!" if ctx.arg == "yes" else "Maybe next time.")


@bot.slash("dice", "Rolls a die", Option.integer("sides", "6 by default", required=False))
async def dice(ctx):
    await ctx.reply(f"🎲 {random.randint(1, max(ctx.integer('sides') or 6, 1))}")


@bot.slash("review", "Gives your opinion")
async def review(ctx):
    await ctx.open_modal(Modal("review", "Your review", Field.integer("stars", "Stars, from 1 to 5"), Field.long_text("why", "Why?", required=False)))


@bot.modal("review")
async def reviewed(ctx):
    await ctx.reply(f"{ctx.integer('stars')} stars. {ctx.text('why')}")


@bot.command("say")
async def say(ctx):
    call = await ctx.join_call()
    # Two notes, computed by the bot. A file works the same way: call.play("song.mp3")
    notes = [int(math.sin(i * hz * math.tau / 48_000) * 9_000) for hz in (523.25, 659.25) for i in range(24_000)]
    sound = await call.play(Audio.samples(notes))
    await sound.finished()


@bot.command("film")
async def film(ctx):
    call = await ctx.join_call()
    await call.share_screen(Video.url(ctx.rest))


@bot.command("record")
async def record(ctx):
    call = await ctx.join_call()
    voices, heard, end = call.listen(), {}, time.monotonic() + 5
    await ctx.reply("I am listening for five seconds. Nothing is kept.")
    while (left := end - time.monotonic()) > 0:
        if voice := await voices.get(timeout=left):
            heard[voice.user.id] = heard.get(voice.user.id, 0) + voice.seconds
    names = await asyncio.gather(*(ctx.client.http.user(id) for id in heard))
    await ctx.reply("Heard:" + "".join(f"\n- {user.name}: {heard[user.id]:.1f} s" for user in names))


@bot.command("walk")
async def walk(ctx):
    call = await ctx.join_call()
    for x, y in [(700, 850), (1300, 850), (1000, 850)]:
        await call.walk_to(x, y)
    call.sit()


@bot.command("night")
async def night(ctx):
    call = await ctx.join_call()
    try:
        call.set_scene(Scene.CHILLQUARTERS_NIGHT)
    except NotRoomManager:
        await ctx.reply("The room chief has to allow me first.")


@bot.command("speaker")
async def speaker(ctx):
    call = await ctx.join_call()
    try:
        call.speaker_play(BuiltinTrack.BLUE_HOUR)
    except NotRoomManager:
        await ctx.reply("The room chief has to allow me first.")


@bot.command("bye")
async def bye(ctx):
    if ctx.call:
        await ctx.call.leave()


@bot.on_message
async def message(ctx):
    if ctx.message.mentions_me:
        await ctx.reply("Write `!help` to see what I can do.")


@bot.on_direct_message
async def direct(dm):
    await dm.reply(f"You wrote: {dm.message.text}")


@bot.event("group.join")
async def joined(client, event):
    await client.group(event.group_id).send("Hello! Write `!help` to see what I can do.")


@bot.event("poll.end")
async def poll_end(client, event):
    if event.winners:
        await client.group(event.group_id).send(f"**{event.question}**: {', '.join(event.winners)}")


bot.run()
