from __future__ import annotations

import asyncio
import json
import math
import random
import sys
import time
import weakref
from collections import deque
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Coroutine, Generic, TypeVar, Union

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from .errors import CallClosed, MediaError, MissingPermission, NookupError, NotRoomManager
from .http import Http, encode
from .media import Audio, Decoder, Encoder, Pcm, Video, Vp8, _needs, level, scale
from .models import Track, User
from .permissions import Permission

if TYPE_CHECKING:
    import os
    from ._crypto import Crypto

T = TypeVar("T")
Source = Union[Audio, str, "os.PathLike[str]"]
# Volume of the speaker when nothing was playing: low enough to keep talking.
START_VOLUME = 0.1


class Scene(str, Enum):
    """Places a room can show."""

    CHILLQUARTERS = "chill"
    CHILLQUARTERS_NIGHT = "chillnight"
    EXECUTIVE_DECISIONS = "exec"

    @classmethod
    def _missing_(cls, value: object) -> Scene:
        return cls.CHILLQUARTERS

    @property
    def seats(self) -> list[tuple[float, float]]:
        """Where the seats of this place are."""
        return _SEATS[self.value]


_SEATS: dict[str, list[tuple[float, float]]] = {
    "chill": [(855, 345), (1017, 332), (1155, 320), (733, 520), (1252, 518), (845, 660), (1012, 712), (1157, 645)],
    "chillnight": [(741, 308), (934, 294), (1098, 278), (596, 515), (1213, 512), (730, 682), (927, 745), (1097, 665)],
    "exec": [(837, 345), (982, 332), (1153, 340), (712, 500), (1245, 488), (845, 668), (985, 683), (1178, 643)],
}


class BuiltinTrack(Enum):
    """Tracks offered by Nookup in every room."""

    OVERDRIVE = ("/music/overdrive.mp3", "Overdrive", "overdrive")
    BLUE_HOUR = ("/music/blue-hour.mp3", "Blue Hour", "blue-hour")


@dataclass
class Caller:
    id: str
    """Same id as `User.id`."""
    bot: bool
    muted: bool
    deafened: bool
    position: tuple[float, float] | None
    """Where they stand in the room, once they have moved."""
    sharing_screen: bool
    camera_on: bool
    _slot: int
    _account: int

    @classmethod
    def _read(cls, p: Any) -> Caller | None:
        if not isinstance(p, dict) or not isinstance(p.get("slot"), int) or not isinstance(p.get("id"), int):
            return None
        pos, streams = p.get("pos"), p.get("streams") or {}
        return cls(p.get("uid") or "", p.get("bot") is True, p.get("muted") is True, p.get("deaf") is True, (pos[0], pos[1]) if isinstance(pos, list) and len(pos) > 1 else None,
                   isinstance(streams.get("screen"), dict), isinstance(streams.get("cam"), dict), p["slot"], p["id"])


@dataclass
class Speaker:
    """What the speaker of the room is playing."""

    name: str
    playing: bool
    looping: bool
    position: float
    """Seconds."""
    volume: float
    """From 0 to 1."""
    _source: str
    _id: str
    _at: float

    @classmethod
    def _read(cls, m: Any) -> Speaker | None:
        t = m.get("track") if isinstance(m, dict) else None
        if not isinstance(t, dict) or not t.get("src"):
            return None
        playing = m.get("playing") is True
        late = max((m.get("now") or 0) - (m.get("at") or 0), 0) / 1000 if playing else 0
        volume = m.get("vol")
        return cls(t.get("name") or "", playing, m.get("loop") is True, (m.get("pos") or 0) + late, START_VOLUME if volume is None else volume, t["src"], t.get("id") or "", time.monotonic())

    def _now(self) -> Speaker:
        now = time.monotonic()
        return replace(self, position=self.position + (now - self._at if self.playing else 0), _at=now)


@dataclass
class CallEvent:
    """What happens in the call. See `Call.events`.

    joined, left    `caller`
    changed         `caller`: muted, deafened, moved, or started or stopped sharing
    scene           `scene`
    speaker         `speaker`, None when it stops
    skip            `forward`: during `speaker_live`, the room chief pressed next (True) or previous (False). The bot chooses what to play
    manager         `manager`: the room chief allowed the bot to manage the room, refused, or no longer does
    closed"""

    name: str
    caller: Caller | None = None
    scene: Scene | None = None
    speaker: Speaker | None = None
    manager: bool | None = None
    forward: bool | None = None


@dataclass
class Voice:
    user: Caller
    samples: bytes
    """48,000 samples per second, one channel, 16 bits in little endian."""

    @property
    def seconds(self) -> float:
        return len(self.samples) / 96_000


@dataclass
class ScreenFrame:
    """A picture, or a piece of sound, from someone's shared screen."""

    kind: str
    """"picture" or "sound"."""
    data: bytes
    """An encoded picture, or samples like the ones of `Voice`."""
    codec: str = "vp8"
    """"vp8" or "h264", for a picture."""
    key: bool = False
    """Decoding must start on a picture where this is true."""


class Stream(Generic[T]):
    """What a call gives little by little. Read it with "async for", or with `get`. It ends with the call.

    A bot that is too slow loses the oldest pieces rather than memory."""

    def __init__(self, size: int):
        self._items: deque[T] = deque(maxlen=size)
        self._wake = asyncio.Event()
        self._closed = False

    def _put(self, item: T) -> None:
        if not self._closed:
            self._items.append(item)
            self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    async def get(self, timeout: float | None = None) -> T | None:
        """The next piece. None at the end, or after `timeout` seconds."""
        try:
            return await asyncio.wait_for(self.__anext__(), timeout)
        except (StopAsyncIteration, asyncio.TimeoutError):
            return None

    def __aiter__(self) -> Stream[T]:
        return self

    async def __anext__(self) -> T:
        while not self._items:
            if self._closed:
                raise StopAsyncIteration
            self._wake.clear()
            await self._wake.wait()
        return self._items.popleft()


class _Ending:
    def __init__(self) -> None:
        self._done = asyncio.Event()

    def stop(self) -> None:
        self._done.set()

    @property
    def is_done(self) -> bool:
        return self._done.is_set()

    async def finished(self) -> None:
        await self._done.wait()


class Playback(_Ending):
    def __init__(self) -> None:
        super().__init__()
        self._volume = 1.0
        self._running = asyncio.Event()
        self._running.set()

    def pause(self) -> None:
        self._running.clear()

    def resume(self) -> None:
        self._running.set()

    def stop(self) -> None:
        super().stop()
        self._running.set()

    @property
    def is_paused(self) -> bool:
        return not self._running.is_set()

    def set_volume(self, volume: float) -> None:
        """1 is the original volume, 0.5 half of it, 2 at most."""
        self._volume = min(max(float(volume), 0.0), 2.0)


class ScreenShare(_Ending):
    """A screen being shared."""


def loudness_at(distance: float) -> float:
    """Full volume up to 200, then it fades out until 900."""
    return min(max(1 - (distance - 200) / 700, 0), 1) ** 2


async def _or_end(work: Coroutine[Any, Any, T], end: _Ending) -> T | None:
    """The result, or None if the sound or the screen is stopped first."""
    a, b = asyncio.ensure_future(work), asyncio.ensure_future(end.finished())
    try:
        await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
        return a.result() if a.done() else None
    finally:
        for t in (a, b):
            if not t.done():
                t.cancel()
        await asyncio.gather(a, b, return_exceptions=True)


class _Line:
    """A WebSocket that sends in the background, so that nothing waits for the network."""

    def __init__(self, ws: ClientConnection, size: int):
        self.ws, self._size = ws, size
        self._queue: deque[str | bytes] = deque()
        self._wake = asyncio.Event()
        self.closed = False
        self._task = asyncio.ensure_future(self._work())

    def send(self, m: str | bytes) -> bool:
        if self.closed or len(self._queue) >= self._size:
            return False
        self._queue.append(m)
        self._wake.set()
        return True

    async def _work(self) -> None:
        try:
            while True:
                while self._queue:
                    await self.ws.send(self._queue.popleft())
                self._wake.clear()
                await self._wake.wait()
        except ConnectionClosed:
            pass
        finally:
            self.closed = True

    async def close(self) -> None:
        self.closed = True
        self._task.cancel()
        await self.ws.close()


class Call:
    """A call the bot has joined, from `GroupRef.join_call`."""

    def __init__(self, http: Http, group: str, ws: ClientConnection, hello: dict[str, Any]):
        from ._crypto import Crypto

        self._http = http
        self.group_id = group
        self._slot: int = hello["slot"]
        self._callers: dict[int, Caller] = {c._slot: c for c in map(Caller._read, hello.get("peers") or []) if c}
        self._chief: int = hello.get("chief") or 0
        self._managers: set[int] = set(hello.get("managers") or [])
        self._refused = False
        self._listen = hello.get("listen") is True
        self._seated = True
        self._scene = Scene(hello.get("scene"))
        self._speaker = Speaker._read(hello.get("music"))
        # Chosen by the room chief. By default, from 5 people.
        self._prox: bool | None = hello.get("prox") if isinstance(hello.get("prox"), bool) else None
        self._crypto: Crypto = Crypto(self._slot)
        # A stream nobody holds any more disappears by itself.
        self._events: weakref.WeakSet[Stream[CallEvent]] = weakref.WeakSet()
        self._voices: weakref.WeakKeyDictionary[Stream[Voice], bool] = weakref.WeakKeyDictionary()
        self._screens: dict[int, tuple[Stream[ScreenFrame], str]] = {}
        self._walks: dict[int, asyncio.Future[None]] = {}
        self._ears: dict[int, Decoder] = {}
        self._screen_ears: dict[int, Decoder] = {}
        self._line = _Line(ws, 512)
        self._video: _Line | None = None
        self._video_lock = asyncio.Lock()
        self._playing: Playback | None = None
        self._sharing: ScreenShare | None = None
        self._closed = asyncio.Event()
        self._tasks: set[asyncio.Task[Any]] = set()

    @classmethod
    async def _join(cls, http: Http, group: str, deafened: bool = False, speaker_only: bool = False) -> Call:
        http._need(Permission.JOIN_CALLS)
        if speaker_only:
            http._need(Permission.MANAGE_ROOMS)
        _needs()
        ws = await http._socket(f"/call?g={encode(group)}" + ("&speaker=1" if speaker_only else "&deaf=1" if deafened else ""))
        try:
            while True:
                m = await asyncio.wait_for(ws.recv(), 15)
                hello = json.loads(m) if isinstance(m, str) else {}
                if hello.get("t") == "hello":
                    break
            call = cls(http, group, ws, hello)
            call._seated = not speaker_only
        except (ConnectionClosed, asyncio.TimeoutError, ValueError, KeyError):
            await ws.close()
            raise CallClosed() from None
        for slot in call._callers:
            if slot != call._slot:
                call._say(call._crypto.announce(slot))
        # Someone without a place is not shown in the room.
        if call._seated:
            call.sit()
        call._spawn(call._receive(ws))
        return call

    def __repr__(self) -> str:
        return f"Call({self.group_id!r}, {len(self._callers)} people{', closed' if self.is_closed else ''})"

    def _spawn(self, work: Coroutine[Any, Any, Any]) -> None:
        t = asyncio.ensure_future(work)
        self._tasks.add(t)

        def ended(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if not t.cancelled() and (e := t.exception()):
                print(f"[nookup] {e}" if isinstance(e, NookupError) else f"[nookup] {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        t.add_done_callback(ended)

    def _say(self, m: dict[str, Any]) -> None:
        if self.is_closed or not self._line.send(json.dumps(m)):
            raise CallClosed()

    async def _receive(self, ws: ClientConnection) -> None:
        try:
            while True:
                m = await ws.recv()
                if isinstance(m, bytes):
                    self._hear(m)
                    continue
                try:
                    d = json.loads(m)
                    if isinstance(d, dict):
                        self._read(d)
                except (ValueError, KeyError, TypeError, CallClosed):
                    pass  # A message added by a later version of Nookup is ignored.
        except ConnectionClosed:
            pass
        finally:
            self._end()
            await self._line.close()
            if self._video:
                await self._video.close()

    def _tell(self, name: str, **what: Any) -> None:
        for s in list(self._events):
            s._put(CallEvent(name, **what))

    def _end(self) -> None:
        if self.is_closed:
            return
        self._closed.set()
        for x in (self._playing, self._sharing):
            if x:
                x.stop()
        for w in self._walks.values():
            if not w.done():
                w.set_result(None)
        self._tell("closed")
        streams: list[Stream[Any]] = [*self._events, *self._voices, *(s for s, _ in self._screens.values())]
        for stream in streams:
            stream.close()
        self._screens.clear()

    def _read(self, m: dict[str, Any]) -> None:
        t, slot = m.get("t"), m.get("slot")
        if t == "join":
            c = Caller._read(m.get("peer"))
            if c:
                self._crypto.forget(c._slot)
                self._ears.pop(c._slot, None)
                self._callers[c._slot] = c
                self._say(self._crypto.announce(c._slot))
                self._tell("joined", caller=c)
        elif t == "leave" and isinstance(slot, int):
            for a in self._crypto.left(slot):
                self._say(a)
            self._ears.pop(slot, None)
            self._stop_screen(slot)
            c = self._callers.pop(slot, None)
            if c:
                self._tell("left", caller=c)
        elif t == "e2ee":
            answer = self._crypto.receive(m)
            if answer:
                self._say(answer)
        elif t == "chief":
            self._chief = m.get("id") or 0
        elif t == "managers":
            before = self._me in self._managers
            self._managers = set(m.get("ids") or [])
            now = self._me in self._managers
            self._refused = before and not now
            if now != before:
                self._tell("manager", manager=now)
        elif t == "skip":
            self._tell("skip", forward=m.get("forward") is True)
        elif t == "manager_refused":
            self._refused = True
            self._tell("manager", manager=False)
        elif t == "walked":
            w = self._walks.get(m.get("id"))  # type: ignore[arg-type]
            if w and not w.done():
                w.set_result(None)
        elif t == "scene":
            self._scene = Scene(m.get("id"))
            # Everyone starts again from a seat of the new place.
            for c in self._callers.values():
                c.position = None
            if self._seated:
                self.sit()
            self._tell("scene", scene=self._scene)
        elif t == "prox":
            self._prox = m.get("v") if isinstance(m.get("v"), bool) else None
        elif t == "music":
            self._speaker = Speaker._read(m.get("m"))
            self._tell("speaker", speaker=self._speaker)
        elif t in ("pos", "flags", "stream") and slot in self._callers:
            c = self._callers[slot]
            if t == "pos":
                c.position = (m["x"], m["y"])
            elif t == "flags":
                c.muted, c.deafened = m.get("muted") is True, m.get("deaf") is True
            elif m.get("kind") == "screen":
                c.sharing_screen = m.get("on") is True
                if not c.sharing_screen:
                    self._stop_screen(slot)
                elif slot in self._screens:
                    self._screens[slot] = (self._screens[slot][0], "h264" if m.get("codec") == "avc" else "vp8")
            else:
                c.camera_on = m.get("on") is True
            # The bot's own steps are not news.
            if not (slot == self._slot and t == "pos"):
                self._tell("changed", caller=replace(c))

    def _stop_screen(self, slot: int) -> None:
        self._screen_ears.pop(slot, None)
        s = self._screens.pop(slot, None)
        if s:
            s[0].close()

    @property
    def _me(self) -> int:
        c = self._callers.get(self._slot)
        return c._account if c else 0

    @property
    def callers(self) -> list[Caller]:
        """Everyone in the call, the bot included."""
        return [replace(c) for c in self._callers.values()]

    def caller(self, user: str | User | Caller) -> Caller | None:
        id = user if isinstance(user, str) else user.id
        return next((replace(c) for c in self._callers.values() if c.id == id), None)

    def events(self) -> Stream[CallEvent]:
        """What happens in the call from now on.

            async for e in call.events():
                if e.name == "joined": ..."""
        s: Stream[CallEvent] = Stream(256)
        if self.is_closed:
            s.close()
        self._events.add(s)
        return s

    @property
    def is_closed(self) -> bool:
        return self._closed.is_set()

    async def closed(self) -> None:
        """Waits for the end of the call. A bot left alone is removed after 30 seconds."""
        await self._closed.wait()

    async def leave(self) -> None:
        self._end()
        await self._line.close()
        # Lets the sounds, the videos and ffmpeg stop.
        me = asyncio.current_task()
        others = [t for t in self._tasks if t is not me]
        if others:
            await asyncio.wait(others, timeout=5)

    def set_muted(self, muted: bool) -> None:
        """Turns the microphone of the bot off or on. What it plays is not heard while it is off."""
        self._flags(bool(muted), self.is_deafened)

    def set_deafened(self, deafened: bool) -> None:
        """Turns the headset of the bot off or on. While it is off, the bot receives no voice, no screen and no camera, and it can still speak.

        Everyone in the call is told when a bot that can listen turns it on. Without LISTEN_TO_CALLS, it stays off.
        To come in with the headset off: `ctx.join_call(deafened=True)`."""
        if not deafened:
            self._may_listen()
        self._flags(self.is_muted, bool(deafened))

    @property
    def is_muted(self) -> bool:
        me = self._callers.get(self._slot)
        return me is not None and me.muted

    @property
    def is_deafened(self) -> bool:
        me = self._callers.get(self._slot)
        return me is not None and me.deafened

    def _flags(self, muted: bool, deafened: bool) -> None:
        me = self._callers.get(self._slot)
        if me is None or (me.muted, me.deafened) == (muted, deafened):
            return
        # Nookup does not send the bot its own changes back.
        me.muted, me.deafened = muted, deafened
        self._say({"t": "flags", "muted": muted, "deaf": deafened})

    async def play(self, audio: Source) -> Playback:
        """Plays a sound in the call: a file, a link or samples. It replaces the one already playing.

        The sound continues on its own. Keep the `Playback` to pause it, change its volume or wait for its end."""
        if self.is_closed:
            raise CallClosed()
        pcm = await Pcm.open(Audio._of(audio))
        try:
            first, encoder = await pcm.next(), Encoder(64_000)
        except BaseException:
            await pcm.close()
            raise
        if self.is_closed:
            await pcm.close()
            raise CallClosed()
        p = Playback()
        if self._playing:
            self._playing.stop()
        self._playing = p
        self._spawn(self._play(p, pcm, first, encoder))
        return p

    async def _play(self, p: Playback, pcm: Pcm, f: bytes | None, encoder: Encoder) -> None:
        try:
            due = time.monotonic()
            while f is not None and not p.is_done:
                if p.is_paused:
                    await p._running.wait()
                    due = time.monotonic()
                    continue
                f = scale(f, p._volume)
                packets = encoder.encode(f)
                await asyncio.sleep(max(due - time.monotonic(), 0))
                if p.is_done:
                    break
                for packet in packets:
                    self._line.send(self._crypto.seal(bytes([level(f)]), packet))
                due += 0.02
                # After a cut in the source, start again from now instead of sending everything at once.
                if due + 0.2 < time.monotonic():
                    due = time.monotonic()
                f = await _or_end(pcm.next(), p)
        finally:
            p.stop()
            await pcm.close()

    def _hear(self, frame: bytes) -> None:
        if not self._voices or not frame:
            return
        c, packet = self._callers.get(frame[0]), self._crypto.open(frame, 1)
        if not c or packet is None:
            return
        ear = self._ears.get(frame[0]) or self._ears.setdefault(frame[0], Decoder())
        samples = ear.decode(packet)
        if not samples:
            return
        loud, who = self._loudness(c), replace(c)
        for s, nearby in list(self._voices.items()):
            if not nearby or loud >= 1:
                s._put(Voice(who, samples))
            elif loud > 0:
                s._put(Voice(who, scale(samples, loud)))

    def _loudness(self, c: Caller) -> float:
        """How loud a person is for the bot: the same rule as between people."""
        me = self._callers.get(self._slot)
        if not self.proximity or not me or not me.position or not c.position:
            return 1.0
        return loudness_at(math.dist(me.position, c.position))

    @property
    def proximity(self) -> bool:
        """The proximity chat is on: by the choice of the room chief, or else from 5 people in the call."""
        return len(self._callers) >= 5 if self._prox is None else self._prox

    def listen(self, nearby: bool = False) -> Stream[Voice]:
        """Hears what people say. Needs LISTEN_TO_CALLS, for bots verified by Nookup only.

            async for voice in call.listen():
                print(voice.user.id, len(voice.samples))

        Everyone is heard at full volume. With `nearby`, the bot hears as someone in the room would: with the proximity chat on,
        voices fade with the distance to the bot, and people too far away are not heard."""
        self._may_listen()
        s: Stream[Voice] = Stream(256)
        if self.is_closed:
            s.close()
        self._voices[s] = nearby
        return s

    def _may_listen(self) -> None:
        self._http._need(Permission.LISTEN_TO_CALLS)
        if not self._listen:
            raise MissingPermission(Permission.LISTEN_TO_CALLS)

    async def _video_line(self) -> _Line:
        async with self._video_lock:
            if self._video and not self._video.closed:
                return self._video
            line = self._video = _Line(await self._http._socket(f"/call?g={encode(self.group_id)}&v=1"), 120)
            self._spawn(self._watch_line(line))
            return line

    async def _watch_line(self, line: _Line) -> None:
        try:
            while True:
                m = await line.ws.recv()
                if isinstance(m, bytes):
                    self._see(m)
        except ConnectionClosed:
            pass
        finally:
            await line.close()

    def _see(self, frame: bytes) -> None:
        if len(frame) < 4 or frame[1] == 1 or frame[0] not in self._screens:
            return
        stream, codec = self._screens[frame[0]]
        data = self._crypto.open(frame, 2)
        if data is None:
            return
        if frame[1] == 2:
            ear = self._screen_ears.get(frame[0]) or self._screen_ears.setdefault(frame[0], Decoder())
            sound = ear.decode(data)
            if sound:
                stream._put(ScreenFrame("sound", sound))
        else:
            stream._put(ScreenFrame("picture", data, codec, frame[2] == 1))

    async def share_screen(self, video: Union[Video, str, "os.PathLike[str]"]) -> ScreenShare:
        """Shares a screen in the call: a video, a link, the screen of the machine or pictures drawn by the bot. Needs SHARE_SCREEN."""
        self._http._need(Permission.SHARE_SCREEN)
        if self.is_closed:
            raise CallClosed()
        video = Video._of(video)
        pictures = await Vp8.open(video)
        try:
            line = await self._video_line()
            self._say({"t": "stream", "kind": "screen", "on": True, "w": video.width, "h": video.height, "codec": "vp8"})
        except BaseException:
            await pictures.close()
            raise
        share = ScreenShare()
        if self._sharing:
            self._sharing.stop()
        self._sharing = share
        start = time.monotonic() + 0.1
        if video._sound:
            self._spawn(self._share_sound(share, line, video._sound, start))
        self._spawn(self._share(share, line, pictures, start))
        return share

    async def _share_sound(self, share: ScreenShare, line: _Line, sound: Audio, due: float) -> None:
        pcm = await Pcm.open(sound)
        try:
            encoder = Encoder(96_000)
            while (f := await _or_end(pcm.next(), share)) is not None:
                await asyncio.sleep(max(due - time.monotonic(), 0))
                if share.is_done:
                    break
                for packet in encoder.encode(f):
                    line.send(self._crypto.seal(b"\x02\x00", packet))
                due += 0.02
        except MediaError:
            pass  # A video without sound.
        finally:
            await pcm.close()

    async def _share(self, share: ScreenShare, line: _Line, pictures: Vp8, start: float) -> None:
        lost, zero = False, None
        try:
            while p := await _or_end(pictures.next(), share):
                seconds, key, data = p
                zero = seconds if zero is None else zero
                await asyncio.sleep(max(start + seconds - zero - time.monotonic(), 0))
                if share.is_done or line.closed:
                    break
                # When the line is full, wait for the next full picture: the ones in between could not be shown.
                if not lost or key:
                    lost = not line.send(self._crypto.seal(bytes([0, key]), data))
        finally:
            await pictures.close()
            share.stop()
            if self._sharing is share:
                self._sharing = None
                if not self.is_closed:
                    self._say({"t": "stream", "kind": "screen", "on": False})

    async def watch_screen(self, user: str | User | Caller) -> Stream[ScreenFrame]:
        """Receives the screen shared by someone. Needs LISTEN_TO_CALLS."""
        self._http._need(Permission.LISTEN_TO_CALLS)
        c = self.caller(user)
        if not c or not c.sharing_screen:
            raise NookupError("This person is not sharing their screen.")
        self._may_listen()
        await self._video_line()
        self._stop_screen(c._slot)
        s: Stream[ScreenFrame] = Stream(240)
        self._screens[c._slot] = (s, "vp8")
        self._say({"t": "watch", "slot": c._slot, "kind": "screen", "on": True})
        return s

    def sit(self) -> None:
        """Puts the bot on a free seat. It is done for you when the bot joins and when the place changes."""
        taken = [c.position for c in self._callers.values() if c._slot != self._slot and c.position]
        seats = self._scene.seats
        start = self._slot % len(seats)
        free = (p for p in seats[start:] + seats[:start] if all(math.dist(t, p) > 96 for t in taken))
        self.move_to(*next(free, (1000, 850)))

    def move_to(self, x: float, y: float) -> None:
        """Moves the bot in the room at once. The room is about 2,000 wide and 1,000 high.

        On furniture, a seat or someone, the bot is put at the nearest free place. The exact place of a seat makes it sit."""
        _real(x, y)
        x, y = min(max(x, 0), 2000), min(max(y, 0), 1000)
        self._say({"t": "pos", "x": x, "y": y})
        me = self._callers.get(self._slot)
        if me:
            me.position = (x, y)

    async def walk_to(self, x: float, y: float) -> None:
        """Makes the bot walk to a place, and returns once it is there. It goes around the furniture, the seats and the people.

        When the place is taken, it stops right next to it. Another move cancels this one."""
        _real(x, y)
        id = random.getrandbits(32)
        done = self._walks[id] = asyncio.get_running_loop().create_future()
        try:
            self._say({"t": "walk", "id": id, "x": x, "y": y})
            await asyncio.wait({done}, timeout=60)
        finally:
            del self._walks[id]

    def set_collisions(self, *, furniture: bool = True, seats: bool = True, people: bool = True) -> None:
        """Chooses what the bot goes around, until it leaves the call."""
        self._say({"t": "collisions", "furniture": furniture, "seats": seats, "people": people})

    @property
    def can_manage_room(self) -> bool:
        """The room chief allowed this bot to manage the room: place, speaker, distance and speed."""
        return self._me in self._managers or self._chief == self._me

    async def wait_for_room(self, timeout: float = 60) -> bool:
        """Waits for the room chief to answer. When a bot with `Permission.MANAGE_ROOMS` joins, Nookup asks the chief by itself.

        False if the chief refuses, if the call ends or if nobody answers within `timeout` seconds."""
        self._http._need(Permission.MANAGE_ROOMS)

        async def answer() -> bool:
            news = self.events()
            try:
                while not (self.can_manage_room or self._refused or self.is_closed):
                    if await news.get() is None:
                        break
            finally:
                self._events.discard(news)
            return self.can_manage_room and not self.is_closed

        try:
            return await asyncio.wait_for(answer(), timeout)
        except asyncio.TimeoutError:
            return False

    def _manage(self, m: dict[str, Any]) -> None:
        self._http._need(Permission.MANAGE_ROOMS)
        if not self.can_manage_room:
            raise NotRoomManager()
        self._say(m)

    def kick(self, user: str | User | Caller) -> None:
        """Removes someone from the call. Room managers only, and never the room chief. The person can come back."""
        who = self.caller(user)
        if not who:
            raise NookupError("This person is not in the call.")
        if who._account == self._chief:
            raise NookupError("The room chief cannot be removed from the call.")
        self._manage({"t": "kick", "id": who.id})

    @property
    def scene(self) -> Scene:
        return self._scene

    def set_scene(self, scene: Scene) -> None:
        """Changes the place shown by the room. Room managers only."""
        self._manage({"t": "scene", "id": scene.value})

    def set_proximity(self, on: bool) -> None:
        """With proximity, people hear each other according to their distance. Room managers only."""
        self._manage({"t": "prox", "v": bool(on)})

    def set_speed(self, speed: int) -> None:
        """Walking speed in the room, from 0 to 5. Room managers only."""
        self._manage({"t": "speed", "v": min(max(int(speed), 0), 5)})

    @property
    def speaker(self) -> Speaker | None:
        """What the speaker of the room is playing."""
        return self._speaker._now() if self._speaker else None

    def speaker_play(self, track: Track | BuiltinTrack) -> None:
        """Plays a track on the speaker of the room: a `BuiltinTrack`, or one of the bot's library (see `Http.upload_music`). Room managers only."""
        src, name, id = track.value if isinstance(track, BuiltinTrack) else (f"/api/music/{track.id}", track.name, track.id)
        now = self.speaker
        self._manage({"t": "music", "m": {"track": {"src": src, "name": name, "id": id}, "playing": True, "loop": False, "pos": 0, "vol": now.volume if now else START_VOLUME}})

    async def speaker_live(self, name: str, audio: Source, *, image: str | None = None) -> Playback:
        """Plays a sound live on the speaker of the room, such as an online radio: people hear it from the speaker, which shows `name`.
        Room managers only.

        It takes the place of `play`: a bot plays one sound at a time. The sound stops when something else is put on the speaker,
        and the speaker stops when the sound ends. The room chief can pause it and change its volume.

        `image` is shown round in the middle of the disc instead of the bot's avatar, such as the logo of the radio: an `https` address
        of at most 1000 characters, to a PNG, JPEG, GIF, WebP or AVIF of at most 5 MB. A square one looks best.
        The avatar stays when the picture cannot be loaded."""
        self._http._need(Permission.MANAGE_ROOMS)
        if not self.can_manage_room:
            raise NotRoomManager()
        p = await self.play(audio)
        news = self.events()
        try:
            now = self.speaker
            self._manage({"t": "music", "m": {"track": {"src": "live", "name": name, "id": "", "image": image or ""}, "playing": True, "loop": False, "pos": 0, "vol": now.volume if now else START_VOLUME}})
        except BaseException:
            self._events.discard(news)
            p.stop()
            raise
        self._spawn(self._follow_live(p, news))
        return p

    async def _follow_live(self, p: Playback, news: Stream[CallEvent]) -> None:
        started = False
        try:
            while (e := await _or_end(news.get(), p)) and e.name != "closed":
                if e.name != "speaker":
                    continue
                if e.speaker and e.speaker._source == "live":
                    started = True
                elif started:
                    if self._playing is p:
                        p.stop()
                    return
        finally:
            self._events.discard(news)
        # Another sound may already have taken its place.
        if self._playing is p and not self.is_closed and self._speaker and self._speaker._source == "live" and self.can_manage_room:
            self.speaker_stop()

    def _speaker_change(self, **what: Any) -> None:
        if not self.speaker:
            raise NookupError("The speaker is not playing anything.")
        s = replace(self.speaker, **what)
        self._manage({"t": "music", "m": {"track": {"src": s._source, "name": s.name, "id": s._id}, "playing": s.playing, "loop": s.looping, "pos": s.position, "vol": s.volume}})

    def speaker_pause(self) -> None:
        self._speaker_change(playing=False)

    def speaker_resume(self) -> None:
        self._speaker_change(playing=True)

    def speaker_volume(self, volume: float) -> None:
        """From 0 to 1."""
        self._speaker_change(volume=min(max(volume, 0), 1))

    def speaker_seek(self, seconds: float) -> None:
        """Seconds from the start of the track."""
        self._speaker_change(position=max(seconds, 0))

    def speaker_loop(self, on: bool) -> None:
        self._speaker_change(looping=bool(on))

    def speaker_stop(self) -> None:
        self._manage({"t": "music", "m": None})


def _real(x: float, y: float) -> None:
    if not (math.isfinite(x) and math.isfinite(y)):
        raise NookupError("A position must be a real number.")
