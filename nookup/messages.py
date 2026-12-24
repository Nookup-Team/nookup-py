"""What a bot writes: embeds, buttons, polls, files, windows to fill in, and the options of / commands."""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence, Union


def _clean(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


@dataclass
class Embed:
    """A framed block in a message. The description and the fields accept Markdown.

        Embed(title="Friday party", description="Everyone is **welcome**.", color=0x6C00FF).field("Time", "8 pm", inline=True)

    Pictures are public https:// addresses. A message holds 5 embeds and 6,000 characters in them."""

    title: str | None = None
    description: str | None = None
    color: int | str | None = None
    """Color of the side line, for example 0x6C00FF."""
    url: str | None = None
    """Opened by a click on the title."""
    image: str | None = None
    """Large picture."""
    thumbnail: str | None = None
    """Small picture on the right."""
    author: str | None = None
    author_icon: str | None = None
    author_url: str | None = None
    footer: str | None = None
    footer_icon: str | None = None
    timestamp: int | None = None
    """A date in the footer, in milliseconds since 1970. See `now`."""
    fields: list[dict[str, Any]] = field(default_factory=list)

    def field(self, name: str, value: str, inline: bool = False) -> Embed:
        """Adds a field (25 at most). Inline ones are placed next to each other."""
        self.fields.append({"name": name, "value": value, "inline": inline})
        return self

    def now(self) -> Embed:
        """Shows the current date in the footer."""
        self.timestamp = int(time.time() * 1000)
        return self

    def _json(self) -> dict[str, Any]:
        d = _clean({k: getattr(self, k) for k in ("title", "url", "description", "image", "thumbnail", "timestamp")})
        if self.color is not None:
            d["color"] = f"#{self.color & 0xFFFFFF:06x}" if isinstance(self.color, int) else self.color
        if self.author is not None or self.author_icon or self.author_url:
            d["author"] = _clean({"name": self.author or "", "icon": self.author_icon, "url": self.author_url})
        if self.footer is not None or self.footer_icon:
            d["footer"] = _clean({"text": self.footer or "", "icon": self.footer_icon})
        if self.fields:
            d["fields"] = self.fields
        return d

    @classmethod
    def _read(cls, d: dict[str, Any]) -> Embed:
        a, f = d.get("author") or {}, d.get("footer") or {}
        return cls(author=a.get("name"), author_icon=a.get("icon"), author_url=a.get("url"), footer=f.get("text"), footer_icon=f.get("icon"), fields=list(d.get("fields") or []),
                   **{k: d.get(k) for k in ("title", "description", "color", "url", "image", "thumbnail", "timestamp")})


@dataclass
class Button:
    """A button under a message. A click runs the function given to `Bot.button`.

    Whatever follows a ":" in the id is yours: Button("vote:12", "Vote") runs @bot.button("vote") with ctx.arg equal to "12".
    Old buttons keep working after a restart, since the id is all the bot needs."""

    id: str | None = None
    label: str = ""
    style: str | None = "primary"
    """primary, secondary (grey), success (green) or danger (red)."""
    emoji: str = ""
    disabled: bool = False
    """Visible, but nobody can click on it."""
    url: str | None = None

    @classmethod
    def link(cls, url: str, label: str, emoji: str = "") -> Button:
        """A button that opens an address. The bot does not know who clicks on it."""
        return cls(label=label, emoji=emoji, url=url, style=None)

    def _json(self) -> dict[str, Any]:
        return _clean({"id": self.id, "url": self.url, "label": self.label, "emoji": self.emoji, "style": None if self.url else self.style, "disabled": self.disabled})

    @classmethod
    def _read(cls, d: dict[str, Any]) -> Button:
        return cls(d.get("id"), d.get("label") or "", d.get("style"), d.get("emoji") or "", bool(d.get("disabled")), d.get("url"))


class File:
    """A file to send: File("cat.png") from the disk, or File("notes.txt", b"...") made by the bot. 50 MB each, 10 at most."""

    def __init__(self, name: str | os.PathLike[str], content: bytes | str | None = None):
        self.path = Path(name) if content is None else None
        self.name = Path(name).name or "file"
        self.content = content.encode() if isinstance(content, str) else content

    async def _bytes(self) -> bytes:
        if self.path is None:
            return self.content or b""
        return await asyncio.to_thread(self.path.read_bytes)


@dataclass
class NewPoll:
    """A poll to send, open for a day unless told otherwise.

        await ctx.send(NewPoll("Movie night?", ["Friday", "Saturday"], duration=NewPoll.THREE_DAYS))"""

    question: str
    options: Sequence[str]
    multiple: bool = False
    """Lets each person choose several options."""
    duration: int = 86400
    """In seconds. Only the durations below are accepted."""

    ONE_MINUTE = 60
    ONE_HOUR = 3600
    FOUR_HOURS = 14400
    EIGHT_HOURS = 28800
    ONE_DAY = 86400
    THREE_DAYS = 259200
    ONE_WEEK = 604800

    def _json(self) -> dict[str, Any]:
        return {"question": self.question, "options": list(self.options), "multiple": self.multiple, "duration": self.duration}


Content = Union[str, Embed, NewPoll, None]
Files = Iterable[Union[File, str, "os.PathLike[str]"]]


class _Message:
    """The arguments of send, reply, edit... gathered once."""

    def __init__(self, content: Content = None, *, embeds: Iterable[Embed] = (), buttons: Iterable[Button] = (), files: Files = (), reply_to: str | None = None):
        self.text, self.poll, self.embeds, self.buttons, self.reply_to = "", None, list(embeds), list(buttons), reply_to
        if isinstance(files, (str, os.PathLike, File)):
            files = [files]
        self.files = [f if isinstance(f, File) else File(f) for f in files]
        if isinstance(content, Embed):
            self.embeds.insert(0, content)
        elif isinstance(content, NewPoll):
            self.poll = content
        elif content is not None:
            self.text = str(content)

    def _json(self) -> dict[str, Any]:
        return {"text": self.text, "embeds": [e._json() for e in self.embeds], "buttons": [b._json() for b in self.buttons]}


class Option:
    """An option of a / command. Required ones come first. Read them with ctx.text, ctx.integer, ctx.number, ctx.boolean and ctx.member."""

    def __init__(self, kind: str, name: str, description: str, required: bool = True, choices: Iterable[str] | None = None):
        self._data = _clean({"name": name.lower(), "description": description, "type": kind, "required": required, "choices": None if choices is None else [str(c) for c in choices]})

    @classmethod
    def text(cls, name: str, description: str, *, required: bool = True) -> Option:
        return cls("text", name, description, required)

    @classmethod
    def integer(cls, name: str, description: str, *, required: bool = True) -> Option:
        return cls("integer", name, description, required)

    @classmethod
    def number(cls, name: str, description: str, *, required: bool = True) -> Option:
        """With or without decimals."""
        return cls("number", name, description, required)

    @classmethod
    def boolean(cls, name: str, description: str, *, required: bool = True) -> Option:
        return cls("boolean", name, description, required)

    @classmethod
    def member(cls, name: str, description: str, *, required: bool = True) -> Option:
        """A member of the group."""
        return cls("user", name, description, required)

    @classmethod
    def choice(cls, name: str, description: str, choices: Iterable[str], *, required: bool = True) -> Option:
        """One text among a list. Read it with ctx.text."""
        return cls("choice", name, description, required, choices)


class Field:
    """A field of a Modal. `help` is shown with the field; `placeholder` and `value` are for texts."""

    def __init__(self, kind: str, name: str, label: str, required: bool = True, help: str | None = None, placeholder: str | None = None, value: str | None = None, choices: Iterable[str] | None = None):
        self._data = _clean({"name": name.lower(), "label": label, "type": kind, "required": required, "choices": None if choices is None else [str(c) for c in choices],
                             "placeholder": placeholder, "value": value, "description": help})

    @classmethod
    def text(cls, name: str, label: str, *, required: bool = True, placeholder: str | None = None, value: str | None = None, help: str | None = None) -> Field:
        """One line of text."""
        return cls("text", name, label, required, help, placeholder, value)

    @classmethod
    def long_text(cls, name: str, label: str, *, required: bool = True, placeholder: str | None = None, value: str | None = None, help: str | None = None) -> Field:
        """Several lines of text, 2,000 characters at most. Read it with ctx.text."""
        return cls("long_text", name, label, required, help, placeholder, value)

    @classmethod
    def integer(cls, name: str, label: str, *, required: bool = True, help: str | None = None) -> Field:
        return cls("integer", name, label, required, help)

    @classmethod
    def number(cls, name: str, label: str, *, required: bool = True, help: str | None = None) -> Field:
        return cls("number", name, label, required, help)

    @classmethod
    def boolean(cls, name: str, label: str, *, required: bool = True, help: str | None = None) -> Field:
        return cls("boolean", name, label, required, help)

    @classmethod
    def member(cls, name: str, label: str, *, required: bool = True, help: str | None = None) -> Field:
        """A member of the group."""
        return cls("user", name, label, required, help)

    @classmethod
    def choice(cls, name: str, label: str, choices: Iterable[str], *, required: bool = True, help: str | None = None) -> Field:
        """One text among a list. Read it with ctx.text."""
        return cls("choice", name, label, required, help, choices=choices)


class Modal:
    """A window to fill in, opened with `Interaction.open_modal`. What the person writes goes to `Bot.modal`.

        Modal("review", "Your review", Field.integer("stars", "Stars, from 1 to 5"), Field.long_text("why", "Why?", required=False))

    10 fields at most. `intro` is a text above them, `submit` the text of the button."""

    def __init__(self, id: str, title: str, *fields: Field, intro: str | None = None, submit: str | None = None):
        self.id, self.title, self.fields, self.intro, self.submit = id, title, list(fields), intro, submit

    def _json(self) -> dict[str, Any]:
        return _clean({"id": self.id, "title": self.title, "text": self.intro, "submit": self.submit, "fields": [f._data for f in self.fields]})
