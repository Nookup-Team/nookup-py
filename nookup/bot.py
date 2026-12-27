from __future__ import annotations

import asyncio
import inspect
import json
import os
import random
import sys
import traceback
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable, TypeVar, Union

from websockets.exceptions import ConnectionClosed

from .errors import ApiError, ConfigError, NetworkError, NookupError
from .http import Http
from .messages import Button, Content, Embed, Files, Modal, Option
from .models import Ban, DirectMessage, Event, Group, Me, Member, Message, Status, User
from .permissions import Permission

if TYPE_CHECKING:
    from .call import Call

API = "https://nookup.me/api/bot/v1"
F = TypeVar("F", bound=Callable[..., Awaitable[Any]])

_CLOSED = {
    4003: "This bot was started somewhere else with the same token. Only one can run at a time.",
    4004: "The token of this bot was changed. Use the new one.",
    4005: "This bot has been suspended by the Nookup team.",
    4006: "This bot was deleted.",
}


def _log(text: str) -> None:
    print(f"[nookup] {text}", file=sys.stderr, flush=True)


def _env(name: str) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    try:
        lines = Path(".env").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.strip().partition("=")
        if key.strip() == name and value.strip():
            return value.strip().strip("\"'")
    return None


class Bot:
    """Your bot. Give it functions, then call `run`.

        bot = Bot.from_env()
        bot.permissions(Permission.SEND_MESSAGES)

        @bot.command("ping")
        async def ping(ctx):
            await ctx.reply("Pong!")

        bot.run()"""

    def __init__(self, token: str):
        http = Http(token, os.environ.get("NOOKUP_API") or API)
        http._declared = set()
        self.client = Client(http)
        """Access to the API without waiting for an event."""
        self._commands: dict[str, Callable[..., Awaitable[Any]]] = {}
        self._slash: dict[str, tuple[dict[str, Any], Callable[..., Awaitable[Any]]]] = {}
        self._buttons: dict[str, Callable[..., Awaitable[Any]]] = {}
        self._modals: dict[str, Callable[..., Awaitable[Any]]] = {}
        self._messages: list[Callable[..., Awaitable[Any]]] = []
        self._directs: list[Callable[..., Awaitable[Any]]] = []
        self._ready: list[Callable[..., Awaitable[Any]]] = []
        self._events: list[tuple[str | None, Callable[..., Awaitable[Any]]]] = []
        self._error: Callable[[Exception], Any] | None = None
        self._status: Status | None = None
        self._declared: list[Permission] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._fatal: asyncio.Future[NookupError] | None = None

    @classmethod
    def from_env(cls) -> Bot:
        """Reads the token from NOOKUP_TOKEN, in the environment or in a .env file next to the bot."""
        token = _env("NOOKUP_TOKEN")
        if not token:
            sys.exit("NOOKUP_TOKEN is missing. Put the token of your bot in this environment variable or in a .env file.")
        return cls(token)

    def permissions(self, *permissions: Union[Permission, Iterable[Permission]]) -> None:
        """Declares what the bot uses. Turn on the same permissions in the developer portal, under Bot > Permissions:
        if one is off, the bot stops as soon as it starts and says which one.

            bot.permissions(Permission.SEND_MESSAGES, Permission.JOIN_CALLS)"""
        out: list[Permission] = []
        for p in permissions:
            out.extend([Permission(p)] if isinstance(p, str) else [Permission(x) for x in p])
        self._declared = list(dict.fromkeys(out))
        self.client.http._declared = set(out)

    def status(self, status: Status) -> None:
        """Status the bot takes when it connects. Later, use `Client.set_status`."""
        self._status = Status(status)

    def command(self, name: str) -> Callable[[F], F]:
        """Runs when someone writes the prefix followed by this name, such as !play. Capital letters do not matter."""
        return self._keep(self._commands, name.lower())

    def slash(self, name: str, description: str, *options: Option) -> Callable[[F], F]:
        """A command shown in the menu that opens when someone types "/". The bot sends its list to Nookup each time it connects.

            @bot.slash("play", "Plays a track", Option.text("title", "Title or link"), Option.integer("volume", "0 to 100", required=False))
            async def play(ctx):
                await ctx.reply(f"Playing {ctx.text('title')}")"""
        name = name.lstrip("/").lower()

        def add(f: F) -> F:
            self._slash[name] = ({"name": name, "description": description, "options": [o._data for o in options]}, _check(f))
            return f
        return add

    def button(self, id: str) -> Callable[[F], F]:
        """Runs when someone clicks a `Button` with this id, or with this id followed by ":" and anything else."""
        return self._keep(self._buttons, id)

    def modal(self, id: str) -> Callable[[F], F]:
        """Runs when someone fills in a `Modal` with this id, or with this id followed by ":" and anything else."""
        return self._keep(self._modals, id)

    def on_message(self, f: F) -> F:
        """Runs for every message the bot receives that is not one of its commands.

        Without READ_ALL_MESSAGES, that means messages starting with the prefix, mentions and replies to the bot."""
        self._messages.append(_check(f))
        return f

    def on_direct_message(self, f: F) -> F:
        """Runs when someone writes to the bot in private. It needs SEND_DIRECT_MESSAGES."""
        self._directs.append(_check(f))
        return f

    def on_ready(self, f: F) -> F:
        """Runs once the bot is connected, and again after each new connection. Receives the `Client`."""
        self._ready.append(_check(f))
        return f

    def on_event(self, f: F) -> F:
        """Runs for everything that happens. Receives the `Client` and the `Event`."""
        self._events.append((None, _check(f)))
        return f

    def event(self, name: str) -> Callable[[F], F]:
        """Runs for one kind of `Event`, such as "reaction.add". Receives the `Client` and the `Event`."""
        def add(f: F) -> F:
            self._events.append((name, _check(f)))
            return f
        return add

    def on_error(self, f: Callable[[Exception], Any]) -> Callable[[Exception], Any]:
        """Receives the errors raised by your functions. They are written to the console otherwise."""
        self._error = f
        return f

    @staticmethod
    def _keep(where: dict[str, Any], name: str) -> Callable[[F], F]:
        def add(f: F) -> F:
            where[name] = _check(f)
            return f
        return add

    def run(self) -> None:
        """Connects the bot and keeps it connected. Stops the program only if the bot can no longer work:
        missing permission, wrong token, suspended bot, or the same bot started somewhere else."""
        try:
            asyncio.run(self.start())
        except KeyboardInterrupt:
            pass
        except NookupError as e:
            sys.exit(f"Error: {e}")

    async def start(self) -> None:
        """The same as `run`, inside a program that already uses asyncio. Raises the error that stopped the bot."""
        if self._declared is None:
            raise ConfigError("Declare what your bot uses before bot.run(), for example: bot.permissions(Permission.SEND_MESSAGES), then turn on the same permissions in the developer portal.")
        path = "/gateway?permissions=" + ",".join(p.value for p in self._declared)
        self._fatal = asyncio.get_running_loop().create_future()
        wait = [1.0]
        try:
            while True:
                listening = asyncio.ensure_future(self._listen(path, wait))
                both: list[asyncio.Future[Any]] = [listening, self._fatal]
                try:
                    await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not listening.done():
                        listening.cancel()
                        await asyncio.gather(listening, return_exceptions=True)
                if self._fatal.done():
                    raise self._fatal.result()
                try:
                    listening.result()
                except NookupError as e:
                    if e._is_permission or isinstance(e, ConfigError) or e.code in ("missing_token", "invalid_token", "bot_suspended"):
                        raise
                    if isinstance(e, ApiError):
                        wait[0] = max(wait[0], e.retry_after or 0)
                    _log(f"Disconnected: {e}. New attempt in {wait[0]:.0f} s.")
                # Random delay: after an outage, all bots would come back at the same second.
                await asyncio.sleep(wait[0] + random.random())
                wait[0] = min(wait[0] * 2, 60)
        finally:
            for call in list(self.client._calls.values()):
                await call.leave()
            for t in list(self._tasks):
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            await self.client.http.close()

    async def _listen(self, path: str, wait: list[float]) -> None:
        ws = await self.client.http._socket(path)
        try:
            async for text in _until_closed(ws):
                wait[0] = 1.0
                if isinstance(text, str):
                    m = json.loads(text)
                    if isinstance(m, dict) and isinstance(m.get("event"), str):
                        self._dispatch(m["event"], m.get("data") or {})
        finally:
            await ws.close()
        code = ws.close_code
        if code in _CLOSED:
            raise ConfigError(_CLOSED[code])
        # 4007: the permissions changed, the bot comes back at once with the new ones.
        if code != 4007:
            raise NetworkError("connection closed")

    def _start(self, work: Awaitable[Any]) -> None:
        async def run() -> None:
            try:
                await work
            except Exception as e:
                if isinstance(e, NookupError) and e._is_permission:
                    if self._fatal and not self._fatal.done():
                        self._fatal.set_result(e)
                elif self._error:
                    r = self._error(e)
                    if inspect.isawaitable(r):
                        await r
                elif isinstance(e, NookupError):
                    _log(str(e))
                else:
                    traceback.print_exception(e)
        t = asyncio.ensure_future(run())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _greet(self, me: Me) -> None:
        http = self.client.http
        if self._slash or me.command_count:
            try:
                await http.set_commands([c for c, _ in self._slash.values()])
            except NookupError as e:
                # A mistake in the code: better to stop than to run without commands.
                if e.code == "invalid_commands" and self._fatal and not self._fatal.done():
                    self._fatal.set_result(e)
                else:
                    _log(f"The / commands could not be sent: {e}")
        if self._status and self._status != me.status:
            try:
                await http.set_status(self._status)
            except NookupError as e:
                _log(f"The status could not be changed: {e}")

    def _dispatch(self, name: str, d: dict[str, Any]) -> None:
        client = self.client
        event = Event(name, d)
        if name == "ready":
            me = client.me = Me._read(d["bot"])
            # Hosting panels wait for this line to show the bot as started.
            print(f"[nookup] Connected as {me.name} (@{me.username}), in {me.group_count} group(s).", flush=True)
            self._start(self._greet(me))
            for f in self._ready:
                self._start(f(client))
        elif name == "message.create":
            m = event.message
            prefix = client.me.prefix if client.me else ""
            command, rest = "", ""
            if prefix and m.text.startswith(prefix):
                command, rest = (m.text[len(prefix):].lstrip().split(None, 1) + ["", ""])[:2]
            known = self._commands.get(command.lower()) if command else None
            if known is not None:
                self._start(known(Context(client, m, rest)))
            else:
                for f in self._messages:
                    self._start(f(Context(client, m, m.text)))
        elif name == "direct_message.create":
            for f in self._directs:
                self._start(f(DirectContext(client, event.message)))
        elif name == "command.use":
            if d["command"] in self._slash:
                self._start(self._answer(self._slash[d["command"]][1], Interaction(client, d, d["command"], d.get("options"))))
        elif name in ("button.click", "modal.submit"):
            kind = name.split(".")[0]
            ctx = Interaction(client, d, d[kind], d.get("values"))
            known = (self._buttons if kind == "button" else self._modals).get(ctx.name)
            if known is not None:
                self._start(self._answer(known, ctx))
            elif not self._events:
                _log(f'Nothing answers the {kind} "{ctx.name}". Add @bot.{kind}("{ctx.name}") to your code.')
                self._start(client.http.finish_interaction(ctx.group_id, ctx.id, True))
        for only, f in self._events:
            if only is None or only == name:
                self._start(f(client, event))

    @staticmethod
    async def _answer(f: Callable[..., Awaitable[Any]], ctx: Interaction) -> None:
        """Runs the function, then tells the app to stop waiting if it gave no answer."""
        failed = True
        try:
            await f(ctx)
            failed = False
        finally:
            if not ctx._answered:
                try:
                    await ctx.client.http.finish_interaction(ctx.group_id, ctx.id, failed)
                except NookupError:
                    pass  # The app gives up by itself.


async def _until_closed(ws: Any) -> Any:
    try:
        while True:
            yield await ws.recv()
    except ConnectionClosed:
        return


def _check(f: Any) -> Any:
    if not inspect.iscoroutinefunction(f) and not inspect.iscoroutinefunction(getattr(f, "__call__", None)):
        raise TypeError(f"{getattr(f, '__name__', f)} must be written with \"async def\".")
    return f


def _id(user: str | User) -> str:
    return user.id if isinstance(user, User) else user


def _moderates(group: Group, user: User) -> bool:
    return user.id == group.owner_id or user.id in group.admin_ids


class Client:
    """The bot, seen from your functions."""

    def __init__(self, http: Http):
        self.http = http
        self.me: Me | None = None
        """The bot as it was at its last connection. `Http.me` asks Nookup for up-to-date values."""
        self._calls: dict[str, Call] = {}
        self._joining: dict[str, asyncio.Lock] = {}

    async def set_status(self, status: Status) -> Me:
        """Changes the status of the bot. It stays until the next change, even after a restart.

        Everyone in the groups of the bot is told, so Nookup accepts 5 changes in a row, then one every 30 seconds."""
        return await self.http.set_status(status)

    async def send_direct(self, user: str | User, content: Content = None, *, files: Files = ()) -> DirectMessage:
        """Writes in private to someone who shares a group with the bot. `user` is a `User` or an id."""
        return await self.http.send_direct_message(_id(user), content, files=files)

    def group(self, id: str) -> GroupRef:
        return GroupRef(self, id)


class GroupRef:
    """A group where the bot can act."""

    def __init__(self, client: Client, group_id: str):
        self.client, self.group_id = client, group_id

    async def send(self, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = (), reply_to: str | None = None) -> Message:
        """Sends a text, an `Embed` or a `NewPoll`, with files and buttons if you want."""
        return await self.client.http.send_message(self.group_id, content, embeds=embeds, buttons=buttons, files=files, reply_to=reply_to)

    async def edit(self, message_id: str, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = ()) -> Message:
        """Replaces a message of the bot: its text, its embeds and its buttons."""
        return await self.client.http.edit_message(self.group_id, message_id, content, embeds=embeds, buttons=buttons)

    async def delete(self, message_id: str) -> None:
        await self.client.http.delete_message(self.group_id, message_id)

    async def typing(self) -> None:
        await self.client.http.typing(self.group_id)

    async def info(self) -> Group:
        return await self.client.http.group(self.group_id)

    async def members(self) -> list[Member]:
        return await self.client.http.members(self.group_id)

    async def remove_member(self, user: str | User) -> None:
        """Removes someone from the group. `user` is a `User` or an id. The bot needs REMOVE_MEMBERS, and the agreement of the group owner."""
        await self.client.http.remove_member(self.group_id, _id(user))

    async def bans(self) -> list[Ban]:
        """People banned from the group. The bot needs BAN_MEMBERS, and the agreement of the group owner."""
        return await self.client.http.bans(self.group_id)

    async def ban_member(self, user: str | User, duration: float | timedelta | None = None) -> None:
        """Bans someone from the group: nobody can add them again before the end of the ban. `duration` is in seconds or a `timedelta`, from one minute
        to one year. Without it, the ban has no time limit. The bot needs BAN_MEMBERS, and the agreement of the group owner."""
        await self.client.http.ban_member(self.group_id, _id(user), duration)

    async def unban_member(self, user: str | User) -> None:
        await self.client.http.unban_member(self.group_id, _id(user))

    async def mute_member(self, user: str | User, duration: float | timedelta | None = None) -> None:
        """Stops someone from writing, reacting and speaking in the group. `duration` works like in `ban_member`.
        The bot needs MUTE_MEMBERS, and the agreement of the group owner."""
        await self.client.http.mute_member(self.group_id, _id(user), duration)

    async def unmute_member(self, user: str | User) -> None:
        await self.client.http.unmute_member(self.group_id, _id(user))

    async def leave(self) -> None:
        await self.client.http.leave_group(self.group_id)

    async def join_call(self, *, deafened: bool = False, speaker_only: bool = False) -> Call:
        """Joins the call of the group, or returns the one the bot is already in. Someone must have started it.

        With `deafened`, the bot comes in with its headset off: it hears nothing until `Call.set_deafened(False)`,
        and people in the call are told that it listens only then.

        With `speaker_only`, the bot comes in only to use the speaker of the room: it takes no seat and is not shown
        in the room. It hears nothing, and only what it plays with `Call.speaker_live` is heard. Needs MANAGE_ROOMS.
        If the bot is already in the call, it stays as it is."""
        from .call import Call

        async with self.client._joining.setdefault(self.group_id, asyncio.Lock()):
            if call := self.call:
                return call
            call = self.client._calls[self.group_id] = await Call._join(self.client.http, self.group_id, deafened, speaker_only)
            return call

    @property
    def call(self) -> Call | None:
        """The call the bot is in, if any."""
        call = self.client._calls.get(self.group_id)
        if call and call.is_closed:
            del self.client._calls[self.group_id]
            return None
        return call


class Context(GroupRef):
    """A message received by the bot. It also has every function of `GroupRef`."""

    def __init__(self, client: Client, message: Message, rest: str):
        super().__init__(client, message.group_id)
        self.message = message
        self.rest: str = rest.strip()
        """What follows the name of the command."""
        self.args: list[str] = rest.split()
        """The same, cut at each space."""

    @property
    def author(self) -> User:
        return self.message.author

    async def reply(self, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = ()) -> Message:
        return await self.send(content, embeds=embeds, buttons=buttons, files=files, reply_to=self.message.id)

    async def delete_message(self) -> None:
        """Deletes the message. The bot needs DELETE_MESSAGES, and the agreement of the group owner."""
        self.client.http._need(Permission.DELETE_MESSAGES)
        await self.delete(self.message.id)

    async def react(self, emoji: str) -> None:
        await self.client.http.react(self.group_id, self.message.id, emoji)

    async def author_is_owner(self) -> bool:
        """True if the author owns the group."""
        return (await self.info()).owner_id == self.author.id

    async def author_is_admin(self) -> bool:
        """True if the author is an admin of the group, or its owner."""
        return _moderates(await self.info(), self.author)


class DirectContext:
    def __init__(self, client: Client, message: DirectMessage):
        self.client, self.message = client, message

    @property
    def author(self) -> User:
        return self.message.author

    async def reply(self, content: Content = None, *, files: Files = ()) -> DirectMessage:
        return await self.client.http.send_direct_message(self.message.user.id, content, files=files, reply_to=self.message.id)

    async def send(self, content: Content = None, *, files: Files = ()) -> DirectMessage:
        """Writes in the conversation, without quoting the message."""
        return await self.client.send_direct(self.message.user, content, files=files)

    async def typing(self) -> None:
        await self.client.http.direct_typing(self.message.user.id)


class Interaction(GroupRef):
    """A / command, a click on a button or a filled in window.
    The bot has 15 minutes and 10 answers. It also has every function of `GroupRef`."""

    def __init__(self, client: Client, d: dict[str, Any], name: str, values: dict[str, Any] | None):
        super().__init__(client, d["group_id"])
        self.id: str = d["id"]
        self.name, _, self.arg = name.partition(":")
        """`name` is the command, the button or the window; `arg` is what follows the ":" in the id of a button or a window."""
        self.user: User = User._read(d["user"])
        self.message: Message | None = Message._read(d.get("message"))
        """The message that holds the button."""
        self._values, self._answered = values or {}, False

    @property
    def author(self) -> User:
        return self.user

    async def reply(self, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = ()) -> Message:
        """Answers in the group. Everyone sees it, with what the person did."""
        m = await self.client.http.reply_interaction(self.group_id, self.id, content, embeds=embeds, buttons=buttons, files=files)
        self._answered = True
        return m

    async def reply_private(self, content: Content = None, *, embeds: Iterable[Embed] = ()) -> None:
        """Answers with a text or embeds that only this person sees. It is not kept: it goes away when they reload Nookup."""
        await self.client.http.reply_interaction_private(self.group_id, self.id, content, embeds=embeds)
        self._answered = True

    async def update(self, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = ()) -> Message:
        """Replaces the message that holds the button: its text, its embeds and its buttons."""
        m = await self.client.http.update_interaction(self.group_id, self.id, content, embeds=embeds, buttons=buttons)
        self._answered = True
        return m

    async def open_modal(self, modal: Modal) -> None:
        """Opens a window to fill in. Only once, and within 15 seconds after a command or a click."""
        await self.client.http.open_modal(self.group_id, self.id, modal)
        self._answered = True

    async def author_is_owner(self) -> bool:
        """True if this person owns the group."""
        return (await self.info()).owner_id == self.user.id

    async def author_is_admin(self) -> bool:
        """True if this person is an admin of the group, or its owner."""
        return _moderates(await self.info(), self.user)

    def has(self, name: str) -> bool:
        """The option or the field was filled in."""
        return self._values.get(name.lower()) is not None

    def text(self, name: str) -> str:
        """A text or a choice. Empty if it was not filled in."""
        v = self._values.get(name.lower())
        return v if isinstance(v, str) else ""

    def number(self, name: str) -> float | None:
        v = self._values.get(name.lower())
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def integer(self, name: str) -> int | None:
        v = self.number(name)
        return None if v is None else int(v)

    def boolean(self, name: str) -> bool:
        """False if it was not filled in."""
        return self._values.get(name.lower()) is True

    def member(self, name: str) -> User | None:
        return User._read(self._values.get(name.lower()))
