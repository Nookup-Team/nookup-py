# The smallest bot: write !ping in a group.
from nookup import Bot, Permission

bot = Bot.from_env()
bot.permissions(Permission.SEND_MESSAGES)


@bot.command("ping")
async def ping(ctx):
    await ctx.reply("Pong!")


bot.run()
