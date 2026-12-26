# nookup

Create bots for [Nookup](https://nookup.me) in Python.

```python
from nookup import Bot, Permission

bot = Bot.from_env()
bot.permissions(Permission.SEND_MESSAGES)


@bot.command("ping")
async def ping(ctx):
    await ctx.reply("Pong!")


# Shown in the menu that opens when someone types "/".
@bot.slash("hello", "Says hello")
async def hello(ctx):
    await ctx.reply(f"Hello {ctx.author.name}!")


bot.run()
```

1. Create an app on the [developer portal](https://nookup.me/portal), open its Bot page and copy the token.
2. `pip install nookup` (Python 3.10 or later)
3. Paste the code above in `bot.py`, then start it: `NOOKUP_TOKEN=nkb_… python bot.py`

You can also write `NOOKUP_TOKEN=…` in a `.env` file in the folder where you start the bot. Never publish it.

## Features

| | |
| --- | --- |
| Messages | `ctx.reply`, `ctx.send`, `edit`, `delete`, `react`, Markdown, mentions |
| Members | `ctx.members`, `ctx.remove_member`, `ctx.author_is_admin` |
| Moderation | `ctx.ban_member(user, timedelta(days=7))`, `ctx.unban_member`, `ctx.bans`, `ctx.mute_member(user, 600)`, `ctx.unmute_member` |
| `/` commands | `@bot.slash("play", "Plays a track", Option.text("title", "Title or link"))`, `ctx.reply_private` |
| Embeds | `Embed(title="Party", color=0x6C00FF, image="https://…")` |
| Buttons | `ctx.reply("Coming?", buttons=[Button("yes", "Yes")])`, then `@bot.button("yes")` |
| Windows to fill in | `ctx.open_modal(Modal("review", "Review", Field.long_text("why", "Why?")))`, then `@bot.modal("review")` |
| Private messages | `@bot.on_direct_message`, `ctx.client.send_direct(user, "Hi")` |
| Status | `bot.status(Status.DND)`, then `ctx.client.set_status(Status.IDLE)` |
| Files | `ctx.reply("Look", files=["cat.mp4"])`, 50 MB each |
| Polls | `ctx.send(NewPoll("Tonight?", ["Yes", "No"]))` |
| Events | `@bot.event("reaction.add")`, or `@bot.on_event` for all of them |
| Sound in a call | `call = await ctx.join_call()`, `await call.play("song.mp3")` |
| Microphone and headset | `call.set_muted(True)`, `call.set_deafened(True)`, `ctx.join_call(deafened=True)` |
| Hearing people | `async for voice in call.listen()`, for bots verified by Nookup |
| Screen sharing | `await call.share_screen("film.mp4")` |
| Rooms | `await call.walk_to(700, 850)`, `call.set_scene(Scene.EXECUTIVE_DECISIONS)`, `call.speaker_play(track)`, `await call.speaker_live("My radio", "https://…")`, `call.kick(user)` |

## Calls

Calls need two more packages, and [ffmpeg](https://ffmpeg.org/download.html) to read sounds and videos:

```
pip install "nookup[calls]"
```

Set `NOOKUP_FFMPEG` if ffmpeg is not in the `PATH`. Calls are end-to-end encrypted, the module handles the keys.

## Examples

- [`ping.py`](https://github.com/Nookup-Team/nookup-py/blob/main/examples/ping.py): the smallest bot
- [`music.py`](https://github.com/Nookup-Team/nookup-py/blob/main/examples/music.py): plays links in a call
- [`tour.py`](https://github.com/Nookup-Team/nookup-py/blob/main/examples/tour.py): one command per feature

## Hosting

There is an egg for [Pterodactyl](https://nookup.me/portal/eggs/egg-nookup-bot-python.json) and one for [Pelican](https://nookup.me/portal/eggs/egg-nookup-bot-python.yaml).

Full guide and error codes: <https://nookup.me/docs/bots>
