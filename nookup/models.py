"""What Nookup sends. Dates are in milliseconds since 1970, like everywhere in the API."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Any, ClassVar

from .messages import Button, Embed


class Status(str, Enum):
    """Status of a member, or of the bot."""

    ONLINE = "online"
    IDLE = "idle"
    DND = "dnd"
    """Do not disturb."""
    INVISIBLE = "invisible"
    """The bot works, but looks offline."""
    OFFLINE = "offline"
    """Never chosen by a bot: only read on members."""

    @classmethod
    def _missing_(cls, value: object) -> Status:
        return cls.OFFLINE

    def __str__(self) -> str:
        return self.value


class _Model:
    # How to read the fields that are not plain values: a function, or a list that holds one.
    _kinds: ClassVar[dict[str, Any]] = {}

    @classmethod
    def _read(cls, d: Any) -> Any:
        if not isinstance(d, dict):
            return None
        out = {}
        for f in fields(cls):  # type: ignore[arg-type]
            v, kind = d.get(f.name), cls._kinds.get(f.name)
            if v is None:
                continue
            if isinstance(kind, list):
                v = [kind[0](x) for x in v]
            elif kind:
                v = kind(v)
            out[f.name] = v
        return cls(**out)


@dataclass
class Permissions(_Model):
    send_messages: bool = False
    send_files: bool = False
    create_polls: bool = False
    read_all_messages: bool = False
    join_calls: bool = False
    share_screen: bool = False
    listen_to_calls: bool = False
    manage_rooms: bool = False
    delete_messages: bool = False
    send_direct_messages: bool = False
    remove_members: bool = False
    ban_members: bool = False
    mute_members: bool = False


@dataclass
class Me(_Model):
    id: str = ""
    username: str = ""
    name: str = ""
    bio: str = ""
    prefix: str = ""
    avatar_url: str | None = None
    public: bool = False
    verified: bool = False
    status: Status = Status.ONLINE
    group_count: int = 0
    group_limit: int | None = None
    """None once the bot is verified: no limit."""
    permissions: Permissions = field(default_factory=Permissions)
    command_count: int = 0
    created_at: int = 0
    _kinds = {"permissions": Permissions._read, "status": Status}


@dataclass
class User(_Model):
    id: str = ""
    username: str = ""
    name: str = ""
    bot: bool = False
    deleted: bool = False
    avatar_url: str | None = None

    @property
    def mention(self) -> str:
        """Text that notifies this person once sent in a message."""
        return f"@{self.username}"


@dataclass
class Group(_Model):
    id: str = ""
    name: str = ""
    owner_id: str | None = None
    admin_ids: list[str] = field(default_factory=list)
    """The admins chosen by the owner. The owner is not in the list."""
    created_at: int = 0
    member_count: int = 0
    """People only: bots are counted in `bot_count`."""
    bot_count: int = 0
    in_call: bool = False
    permissions: Permissions = field(default_factory=Permissions)
    """What the bot can do here: the group owner can turn permissions off."""
    _kinds = {"permissions": Permissions._read}


@dataclass
class Member(User):
    online: bool = False
    status: Status = Status.OFFLINE
    """OFFLINE also covers people who are invisible."""
    owner: bool = False
    admin: bool = False
    muted: bool = False
    """Muted by the group: this person can read, but neither write nor speak."""
    muted_until: int | None = None
    """None when `muted` has no time limit."""
    joined_at: int | None = None
    _kinds = {"status": Status}


@dataclass
class Ban(_Model):
    """Someone banned from a group."""

    user: User = field(default_factory=User)
    banned_by: str | None = None
    """The name of the person or the bot who did it."""
    created_at: int = 0
    until: int | None = None
    """None for no time limit."""
    _kinds = {"user": User._read}


@dataclass
class CallParticipant(User):
    muted: bool = False
    deafened: bool = False


@dataclass
class ReplyTo(_Model):
    id: str = ""
    author_id: str | None = None


@dataclass
class Attachment(_Model):
    id: str = ""
    name: str = ""
    mime: str | None = None
    kind: str | None = None
    size: int = 0
    width: int | None = None
    height: int | None = None
    url: str = ""


@dataclass
class PollOption(_Model):
    id: int = 0
    text: str = ""
    votes: int = 0


@dataclass
class Poll(_Model):
    question: str = ""
    multiple: bool = False
    ends_at: int = 0
    closed: bool = False
    voter_count: int = 0
    options: list[PollOption] = field(default_factory=list)
    _kinds = {"options": [PollOption._read]}


@dataclass
class Message(_Model):
    id: str = ""
    group_id: str = ""
    author: User = field(default_factory=User)
    text: str = ""
    created_at: int = 0
    edited_at: int | None = None
    reply_to: ReplyTo | None = None
    mentions_me: bool = False
    """The message mentions the bot or replies to it."""
    attachments: list[Attachment] = field(default_factory=list)
    poll: Poll | None = None
    embeds: list[Embed] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)
    _kinds = {"author": User._read, "reply_to": ReplyTo._read, "attachments": [Attachment._read], "poll": Poll._read, "embeds": [Embed._read], "buttons": [Button._read]}


@dataclass
class DirectMessage(_Model):
    """A private message between the bot and someone."""

    id: str = ""
    user: User = field(default_factory=User)
    """The person the bot talks with, whoever wrote the message."""
    author: User = field(default_factory=User)
    text: str = ""
    """Empty when the message only contains files."""
    created_at: int = 0
    edited_at: int | None = None
    reply_to: ReplyTo | None = None
    attachments: list[Attachment] = field(default_factory=list)
    _kinds = {"user": User._read, "author": User._read, "reply_to": ReplyTo._read, "attachments": [Attachment._read]}


@dataclass
class Track(_Model):
    """A track of the bot's own music library, which the speaker of a room can play."""

    id: str = ""
    name: str = ""
    duration: float | None = None


_EVENT_KINDS: dict[str, Any] = {
    "bot": Me._read, "groups": [Group._read], "group": Group._read, "user": User._read, "member": User._read, "members": [User._read],
    "added_by": User._read, "removed_by": User._read, "started_by": User._read, "by": User._read, "participants": [CallParticipant._read],
}


class Event:
    """What happens in the groups of the bot. `name` says what, the rest depends on it:

    message.create, message.update, direct_message.create   `message`
    message.delete                                          `group_id`, `message_id`
    reaction.add, reaction.remove                           `group_id`, `message_id`, `user`, `emoji`
    poll.vote                                               `group_id`, `message_id`, `user`, `option_ids`
    poll.end                                                `group_id`, `question`, `winners`, `votes`
    member.join                                             `group_id`, `members`, `added_by`
    member.leave                                            `group_id`, `member`, `removed_by`, `banned`
    member.unban, member.unmute                             `group_id`, `member`, `by`
    member.mute                                             `group_id`, `member`, `by`, `until`
    group.join                                              `group`, `added_by`
    group.update                                            `group`
    group.leave, call.end                                   `group_id`
    call.start                                              `group_id`, `started_by`
    call.update                                             `group_id`, `participants`

    `data` is what Nookup sent, untouched.
    """

    def __init__(self, name: str, data: dict[str, Any]):
        self.name, self.data = name, data
        self.group_id: str | None = data.get("group_id")
        if name in ("message.create", "message.update"):
            self.message = Message._read(data)
        elif name == "direct_message.create":
            self.message = DirectMessage._read(data)
        else:
            for k, v in data.items():
                kind = _EVENT_KINDS.get(k)
                if k in ("name", "data"):
                    continue
                if v is not None and kind:
                    v = [kind[0](x) for x in v] if isinstance(kind, list) else kind(v)
                setattr(self, k, v)
            if self.group_id is None and isinstance(data.get("group"), dict):
                self.group_id = data["group"].get("id")

    def __getattr__(self, key: str) -> Any:
        # Only called for what the event does not have.
        raise AttributeError(f"The event {self.__dict__.get('name')!r} has no {key!r}.")

    def __repr__(self) -> str:
        return f"Event({self.name!r}, {self.data!r})"
