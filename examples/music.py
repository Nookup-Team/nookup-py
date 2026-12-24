# A music bot. Start a call in the group, then: !play <link>, !pause, !resume, !volume <0-200>, !stop, !leave
from nookup import Audio, Bot, NookupError, Permission

bot = Bot.from_env()
bot.permissions(Permission.SEND_MESSAGES, Permission.JOIN_CALLS)
playing = {}


def current(ctx):
    sound = playing.get(ctx.group_id)
    return sound if sound and not sound.is_done else None


@bot.command("play")
async def play(ctx):
    if not ctx.rest:
        return await ctx.reply("Give me a link: `!play https://…/song.mp3`")
    try:
        call = await ctx.join_call()
        # Audio.url refuses anything that is not a link: nobody can play the files of your machine.
        playing[ctx.group_id] = await call.play(Audio.url(ctx.rest))
    except NookupError as e:
        if e.code == "no_active_call":
            return await ctx.reply("Start a call first, then I will join you.")
        return await ctx.reply(f"I cannot play this: {e}")
    await ctx.react("🎵")


@bot.command("pause")
async def pause(ctx):
    if sound := current(ctx):
        sound.pause()
        await ctx.react("👍")


@bot.command("resume")
async def resume(ctx):
    if sound := current(ctx):
        sound.resume()
        await ctx.react("👍")


@bot.command("stop")
async def stop(ctx):
    if sound := current(ctx):
        sound.stop()
        await ctx.react("👍")


@bot.command("volume")
async def volume(ctx):
    sound, number = current(ctx), ctx.rest.rstrip("%")
    if not sound or not number.isdigit():
        return await ctx.reply("Play something, then write a number: `!volume 50`")
    sound.set_volume(int(number) / 100)
    await ctx.react("👍")


@bot.command("leave")
async def leave(ctx):
    if ctx.call:
        await ctx.call.leave()


bot.run()
