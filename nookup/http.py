from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote

import aiohttp
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .errors import ApiError, ConfigError, MissingPermission, NetworkError, NookupError
from .messages import Button, Content, Embed, Files, Modal, NewPoll, _Message
from .models import Ban, CallParticipant, DirectMessage, Group, Me, Member, Message, Status, Track, User
from .permissions import Permission

MAX_WAIT = 30.0
"""Longest wait accepted before a request is sent again."""


def encode(s: str) -> str:
    return quote(str(s), safe="")


def _duration(d: float | timedelta | None) -> dict[str, Any]:
    if d is None:
        return {}
    return {"duration": int(d.total_seconds() if isinstance(d, timedelta) else d)}


def _content(m: _Message) -> dict[str, Any]:
    if m.files or m.poll:
        raise NookupError("Only the text, the embeds and the buttons of a message can change.")
    return m._json()


class Http:
    """Direct access to the API. Most bots only need `Context`, which knows the current group.

    Requests refused because the bot is too fast wait for the delay given by Nookup, then are sent again."""

    def __init__(self, token: str, base: str = "https://nookup.me/api/bot/v1"):
        token = token.strip().removeprefix("Bot ")
        if not re.fullmatch(r"nkb_[\x21-\x7e]+", token):
            raise ConfigError('This does not look like a Nookup bot token: it starts with "nkb_". Copy it from the developer portal.')
        self._token, self._base = token, base.rstrip("/")
        self._session: aiohttp.ClientSession | None = None
        # None: used without a Bot, only Nookup checks.
        self._declared: set[Permission] | None = None

    def __repr__(self) -> str:
        return f"Http({self._base!r})"

    def _need(self, p: Permission) -> None:
        if self._declared is not None and p not in self._declared:
            raise MissingPermission(p)

    @property
    def _headers(self) -> dict[str, str]:
        from . import __version__
        return {"Authorization": f"Bot {self._token}", "User-Agent": f"nookup-py/{__version__}"}

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    async def _send(self, method: str, path: str, body: Any = None, *, raw: tuple[str, bytes] | None = None) -> Any:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120, sock_connect=10))
        headers, data = self._headers, None
        if raw:
            headers |= {"Content-Type": "application/octet-stream", "X-File-Name": encode(raw[0])}
            data = raw[1]
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        tries = 0
        while True:
            tries += 1
            try:
                async with self._session.request(method, self._base + path, headers=headers, data=data, allow_redirects=False) as r:
                    status, answer = r.status, await r.read()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                # Only requests that change nothing are sent again: a message must never arrive twice.
                if method == "GET" and tries < 3:
                    await asyncio.sleep(0.5 * tries)
                    continue
                raise NetworkError(str(e) or "no answer") from None
            try:
                value = json.loads(answer) if answer else None
            except ValueError:
                value = None
                if 200 <= status < 300:
                    raise NetworkError("unexpected answer") from None
            if 200 <= status < 300:
                return value
            refused = ApiError._read(status, value)
            again = refused.retry_after
            if refused.code == "rate_limited" and again is not None and again <= MAX_WAIT and tries < 6:
                await asyncio.sleep(max(again, 0.05) + 0.05)
            elif status >= 500 and method == "GET" and tries < 3:
                await asyncio.sleep(0.7 * tries)
            else:
                raise refused

    async def _socket(self, path: str) -> ClientConnection:
        """Opens a WebSocket of the API, with the reason given by Nookup if it is refused."""
        headers = self._headers
        agent = headers.pop("User-Agent")
        try:
            return await connect(self._base.replace("http", "ws", 1) + path, additional_headers=headers, user_agent_header=agent, open_timeout=20, close_timeout=3,
                                 ping_interval=25, ping_timeout=45, max_size=16 * 1024 * 1024, compression=None)
        except InvalidStatus as e:
            try:
                value = json.loads(e.response.body or b"")
            except ValueError:
                raise NetworkError(f"HTTP {e.response.status_code}") from None
            raise ApiError._read(e.response.status_code, value) from None
        except (WebSocketException, OSError, asyncio.TimeoutError) as e:
            raise NetworkError(str(e) or "no answer") from None

    async def me(self) -> Me:
        """The bot: id, name, picture, number of groups, limit, permissions."""
        return Me._read(await self._send("GET", "/me"))

    async def set_bio(self, bio: str) -> Me:
        return Me._read(await self._send("PATCH", "/me", {"bio": bio}))

    async def set_status(self, status: Status) -> Me:
        return Me._read(await self._send("PATCH", "/me", {"status": Status(status).value}))

    async def set_commands(self, commands: list[dict[str, Any]]) -> None:
        """Replaces the / commands of the bot. `Bot.slash` does it for you."""
        await self._send("PUT", "/me/commands", {"commands": commands})

    async def groups(self) -> list[Group]:
        return [Group._read(g) for g in (await self._send("GET", "/me/groups"))["groups"]]

    async def group(self, group: str) -> Group:
        return Group._read(await self._send("GET", f"/groups/{encode(group)}"))

    async def leave_group(self, group: str) -> None:
        await self._send("DELETE", f"/groups/{encode(group)}")

    async def members(self, group: str) -> list[Member]:
        return [Member._read(m) for m in (await self._send("GET", f"/groups/{encode(group)}/members"))["members"]]

    async def remove_member(self, group: str, user: str) -> None:
        """Removes someone from a group, from their id. It needs the agreement of the group owner. Never the owner nor another bot."""
        self._need(Permission.REMOVE_MEMBERS)
        await self._send("DELETE", f"/groups/{encode(group)}/members/{encode(user)}")

    async def bans(self, group: str) -> list[Ban]:
        """People banned from a group. Like every function about bans, it needs the agreement of the group owner."""
        self._need(Permission.BAN_MEMBERS)
        return [Ban._read(b) for b in (await self._send("GET", f"/groups/{encode(group)}/bans"))["bans"]]

    async def ban_member(self, group: str, user: str, duration: float | timedelta | None = None) -> None:
        """Removes someone from a group, and nobody can add them again before the end of the ban. Never the owner, an admin nor another bot.

        `duration` is in seconds or a `timedelta`, from one minute to one year. Without it, the ban has no time limit."""
        self._need(Permission.BAN_MEMBERS)
        await self._send("PUT", f"/groups/{encode(group)}/bans/{encode(user)}", _duration(duration))

    async def unban_member(self, group: str, user: str) -> None:
        self._need(Permission.BAN_MEMBERS)
        await self._send("DELETE", f"/groups/{encode(group)}/bans/{encode(user)}")

    async def mute_member(self, group: str, user: str, duration: float | timedelta | None = None) -> None:
        """Stops someone from writing, reacting and speaking in a group. Never the owner, an admin nor another bot. `duration` works like in `ban_member`."""
        self._need(Permission.MUTE_MEMBERS)
        await self._send("PUT", f"/groups/{encode(group)}/mutes/{encode(user)}", _duration(duration))

    async def unmute_member(self, group: str, user: str) -> None:
        self._need(Permission.MUTE_MEMBERS)
        await self._send("DELETE", f"/groups/{encode(group)}/mutes/{encode(user)}")

    async def user(self, user: str) -> User:
        return User._read(await self._send("GET", f"/users/{encode(user)}"))

    async def call_participants(self, group: str) -> list[CallParticipant]:
        """People in the call of a group. Empty when there is no call."""
        return [CallParticipant._read(p) for p in (await self._send("GET", f"/groups/{encode(group)}/call"))["participants"]]

    async def typing(self, group: str) -> None:
        await self._send("POST", f"/groups/{encode(group)}/typing")

    async def _upload(self, path: str, m: _Message) -> list[str]:
        ids = []
        for f in m.files:
            ids.append((await self._send("POST", path, raw=(f.name, await f._bytes())))["id"])
        return ids

    async def _post(self, group: str, to: str, m: _Message) -> Any:
        if m.poll:
            self._need(Permission.CREATE_POLLS)
        elif m.text.strip() or not m.files or m.embeds or m.buttons:
            self._need(Permission.SEND_MESSAGES)
        if m.files:
            self._need(Permission.SEND_FILES)
        if m.poll:
            body: dict[str, Any] = {"poll": m.poll._json()}
        else:
            body = m._json()
            if m.files:
                body["attachments"] = await self._upload(f"/groups/{encode(group)}/attachments", m)
        if m.reply_to:
            body["reply_to"] = m.reply_to
        return await self._send("POST", f"/groups/{encode(group)}/{to}", body)

    async def send_message(self, group: str, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = (), reply_to: str | None = None) -> Message:
        """Sends a text, an Embed or a NewPoll. Files are uploaded first."""
        return Message._read(await self._post(group, "messages", _Message(content, embeds=embeds, buttons=buttons, files=files, reply_to=reply_to)))

    async def message(self, group: str, message: str) -> Message:
        return Message._read(await self._send("GET", f"/groups/{encode(group)}/messages/{encode(message)}"))

    async def history(self, group: str, limit: int = 50, before: str | None = None) -> list[Message]:
        """Latest messages, newest first (100 at most). Needs READ_ALL_MESSAGES."""
        self._need(Permission.READ_ALL_MESSAGES)
        path = f"/groups/{encode(group)}/messages?limit={int(limit)}" + (f"&before={encode(before)}" if before else "")
        return [Message._read(m) for m in (await self._send("GET", path))["messages"]]

    async def edit_message(self, group: str, message: str, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = ()) -> Message:
        """Replaces the text, the embeds and the buttons of a message of the bot."""
        self._need(Permission.SEND_MESSAGES)
        return Message._read(await self._send("PATCH", f"/groups/{encode(group)}/messages/{encode(message)}", _content(_Message(content, embeds=embeds, buttons=buttons))))

    async def delete_message(self, group: str, message: str) -> None:
        """Deletes a message. For the messages of others, see `Permission.DELETE_MESSAGES`."""
        await self._send("DELETE", f"/groups/{encode(group)}/messages/{encode(message)}")

    async def react(self, group: str, message: str, emoji: str) -> None:
        self._need(Permission.SEND_MESSAGES)
        await self._send("PUT", f"/groups/{encode(group)}/messages/{encode(message)}/reactions", {"emoji": emoji})

    async def unreact(self, group: str, message: str, emoji: str) -> None:
        self._need(Permission.SEND_MESSAGES)
        await self._send("DELETE", f"/groups/{encode(group)}/messages/{encode(message)}/reactions?emoji={encode(emoji)}")

    async def end_poll(self, group: str, message: str) -> Message:
        self._need(Permission.CREATE_POLLS)
        return Message._read(await self._send("POST", f"/groups/{encode(group)}/messages/{encode(message)}/poll/end"))

    async def send_direct_message(self, user: str, content: Content = None, *, files: Files = (), reply_to: str | None = None) -> DirectMessage:
        """Writes in private to someone who shares a group with the bot. It accepts text and files."""
        self._need(Permission.SEND_DIRECT_MESSAGES)
        if isinstance(content, (Embed, NewPoll)):
            raise ConfigError("A direct message accepts text and files, but no poll, embed or button.")
        m = _Message(content, files=files, reply_to=reply_to)
        if m.files:
            self._need(Permission.SEND_FILES)
        ids = await self._upload(f"/users/{encode(user)}/attachments", m)
        return DirectMessage._read(await self._send("POST", f"/users/{encode(user)}/messages", {"text": m.text, "attachments": ids, "reply_to": m.reply_to}))

    async def edit_direct_message(self, user: str, message: str, text: str) -> DirectMessage:
        return DirectMessage._read(await self._send("PATCH", f"/users/{encode(user)}/messages/{encode(message)}", {"text": text}))

    async def delete_direct_message(self, user: str, message: str) -> None:
        await self._send("DELETE", f"/users/{encode(user)}/messages/{encode(message)}")

    async def direct_typing(self, user: str) -> None:
        await self._send("POST", f"/users/{encode(user)}/typing")

    async def _interaction(self, group: str, id: str, action: str, body: dict[str, Any]) -> Any:
        return await self._send("POST", f"/groups/{encode(group)}/interactions/{encode(id)}/{action}", body)

    async def reply_interaction(self, group: str, id: str, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = ()) -> Message:
        r = await self._post(group, f"interactions/{encode(id)}/reply", _Message(content, embeds=embeds, buttons=buttons, files=files))
        return Message._read(r["message"])

    async def reply_interaction_private(self, group: str, id: str, content: Content = None, *, embeds: Iterable[Embed] = ()) -> None:
        """Answers with a text or embeds that only this person sees."""
        self._need(Permission.SEND_MESSAGES)
        m = _Message(content, embeds=embeds)
        if m.poll:
            raise NookupError("A private reply only accepts a text and embeds.")
        await self._interaction(group, id, "reply", {"text": m.text, "embeds": [e._json() for e in m.embeds], "private": True})

    async def update_interaction(self, group: str, id: str, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = ()) -> Message:
        """Replaces the message that holds the button."""
        self._need(Permission.SEND_MESSAGES)
        return Message._read(await self._interaction(group, id, "update", _content(_Message(content, embeds=embeds, buttons=buttons))))

    async def open_modal(self, group: str, id: str, modal: Modal) -> None:
        self._need(Permission.SEND_MESSAGES)
        await self._interaction(group, id, "modal", modal._json())

    async def finish_interaction(self, group: str, id: str, failed: bool = False) -> None:
        """Tells the app that no answer will come."""
        await self._interaction(group, id, "done", {"failed": failed})

    async def music(self) -> list[Track]:
        return [Track._read(t) for t in (await self._send("GET", "/me/music"))["tracks"]]

    async def upload_music(self, path: str | os.PathLike[str]) -> Track:
        self._need(Permission.MANAGE_ROOMS)
        p = Path(path)
        return Track._read(await self._send("POST", "/me/music", raw=(p.name, await asyncio.to_thread(p.read_bytes))))

    async def delete_music(self, id: str) -> None:
        await self._send("DELETE", f"/me/music/{encode(id)}")
