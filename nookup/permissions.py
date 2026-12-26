from enum import Enum


class Permission(str, Enum):
    """What a bot is allowed to do. Each one must be turned on in the developer portal, under Bot > Permissions,
    then declared in the code with `Bot.permissions`."""

    SEND_MESSAGES = "send_messages"
    """Write, reply, edit its messages, add reactions."""
    SEND_FILES = "send_files"
    CREATE_POLLS = "create_polls"
    """Start a poll and end it."""
    READ_ALL_MESSAGES = "read_all_messages"
    """Receive every message, and read the history. Without it, the bot only gets its commands, mentions and replies."""
    JOIN_CALLS = "join_calls"
    """Enter a call, speak, play sound and move in the room."""
    SHARE_SCREEN = "share_screen"
    """Share a screen in a call. Needs JOIN_CALLS too."""
    LISTEN_TO_CALLS = "listen_to_calls"
    """Receive the voices and the shared screens of a call. Needs JOIN_CALLS too."""
    MANAGE_ROOMS = "manage_rooms"
    """Change the place and use the speaker, if the room chief allows it too."""
    DELETE_MESSAGES = "delete_messages"
    """Delete the messages of others, if the group owner allows it too."""
    SEND_DIRECT_MESSAGES = "send_direct_messages"
    """Write in private to people who share a group with the bot, and receive their answers."""
    REMOVE_MEMBERS = "remove_members"
    """Remove people from a group, if the group owner allows it too."""
    BAN_MEMBERS = "ban_members"
    """Ban people from a group and unban them, if the group owner allows it too."""
    MUTE_MEMBERS = "mute_members"
    """Mute people in a group and unmute them, if the group owner allows it too."""

    def __str__(self) -> str:
        return self.value
