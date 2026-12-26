"""Create bots for Nookup (https://nookup.me).

    from nookup import Bot, Permission

    bot = Bot.from_env()
    bot.permissions(Permission.SEND_MESSAGES)

    @bot.command("ping")
    async def ping(ctx):
        await ctx.reply("Pong!")

    bot.run()

The token comes from the developer portal (https://nookup.me/portal), in the NOOKUP_TOKEN variable.
"""
__version__ = "0.2.0"

from .errors import ApiError, CallClosed, ConfigError, MediaError, MissingPermission, NetworkError, NookupError, NotRoomManager
from .models import Attachment, Ban, CallParticipant, DirectMessage, Event, Group, Me, Member, Message, Permissions, Poll, PollOption, ReplyTo, Status, Track, User
from .permissions import Permission
from .messages import Button, Embed, Field, File, Modal, NewPoll, Option
from .http import Http
from .media import SAMPLE_RATE, Audio, Video
from .call import BuiltinTrack, Call, CallEvent, Caller, Playback, Scene, ScreenFrame, ScreenShare, Speaker, Stream, Voice
from .bot import Bot, Client, Context, DirectContext, GroupRef, Interaction

__all__ = [
    "ApiError", "Attachment", "Audio", "Ban", "Bot", "BuiltinTrack", "Button", "Call", "CallClosed", "CallEvent", "CallParticipant", "Caller", "Client",
    "ConfigError", "Context", "DirectContext", "DirectMessage", "Embed", "Event", "Field", "File", "Group", "GroupRef", "Http", "Interaction", "Me",
    "MediaError", "Member", "Message", "MissingPermission", "Modal", "NetworkError", "NewPoll", "NookupError", "NotRoomManager", "Option", "Permission",
    "Permissions", "Playback", "Poll", "PollOption", "ReplyTo", "SAMPLE_RATE", "Scene", "ScreenFrame", "ScreenShare", "Speaker", "Status", "Stream",
    "Track", "User", "Video", "Voice",
]
