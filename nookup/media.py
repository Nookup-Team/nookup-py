"""Sounds and videos. Files and addresses are read with ffmpeg, which must be installed next to the bot."""
from __future__ import annotations

import array
import asyncio
import math
import os
import sys
from pathlib import Path
from typing import Any, AsyncIterable, Iterable, Union

from .errors import MediaError

SAMPLE_RATE = 48_000
"""Samples per second of every sound: 48,000, on one channel."""
FRAME = 960
"""Samples sent every 20 milliseconds."""
Samples = Union[bytes, Iterable[int]]


def _is_link(s: str) -> bool:
    return s.startswith(("https://", "http://"))


def _pcm(samples: Samples) -> bytes:
    if isinstance(samples, (bytes, bytearray, memoryview)):
        return bytes(samples)
    a = array.array("h", samples)
    if sys.byteorder == "big":
        a.byteswap()
    return a.tobytes()


def _numbers(pcm: bytes) -> array.array[int]:
    a = array.array("h", pcm)
    if sys.byteorder == "big":
        a.byteswap()
    return a


class Audio:
    """A sound to play in a call.

    call.play("song.mp3") is enough for a file. Use `Audio.url` for a link given by someone: it never reads the disk."""

    def __init__(self, kind: str, source: Any):
        self._kind, self._source = kind, source

    @classmethod
    def file(cls, path: str | os.PathLike[str]) -> Audio:
        """Any sound or video file that ffmpeg can read."""
        return cls("file", Path(path))

    @classmethod
    def url(cls, url: str) -> Audio:
        """A direct link to a sound, or an online radio."""
        return cls("url", url)

    @classmethod
    def samples(cls, samples: Samples) -> Audio:
        """Samples made by the bot: 48,000 per second, one channel, 16 bits. Numbers, or bytes in little endian."""
        return cls("samples", _pcm(samples))

    @classmethod
    def stream(cls, samples: AsyncIterable[Samples]) -> Audio:
        """Samples received little by little, for example from a synthetic voice: an async generator of pieces."""
        return cls("stream", samples)

    @classmethod
    def _of(cls, a: Audio | str | os.PathLike[str]) -> Audio:
        if isinstance(a, Audio):
            return a
        return cls.url(a) if isinstance(a, str) and _is_link(a) else cls.file(a)


async def _ffmpeg(args: list[str], stdin: bool = False) -> asyncio.subprocess.Process:
    program = os.environ.get("NOOKUP_FFMPEG") or "ffmpeg"
    try:
        return await asyncio.create_subprocess_exec(program, "-hide_banner", "-loglevel", "error", "-nostdin", *args, stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=1 << 20)
    except FileNotFoundError:
        raise MediaError("ffmpeg was not found. Install it, or give its path in the NOOKUP_FFMPEG variable.") from None
    except OSError as e:
        raise MediaError(f"ffmpeg could not start: {e}") from None


def _input(kind: str, source: Any) -> list[str]:
    """-i with only the protocols this kind of source needs: a link can never open a local file."""
    if kind == "file":
        if not source.exists():
            raise MediaError(f"{source}: file not found")
        return ["-protocol_whitelist", "file", "-i", f"file:{source}"]
    if not isinstance(source, str) or not _is_link(source):
        raise MediaError("A link must start with https:// or http://")
    return ["-protocol_whitelist", "http,https,tcp,tls,crypto,httpproxy", "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5", "-i", source]


async def _complaint(p: asyncio.subprocess.Process) -> MediaError:
    text = ""
    if p.stderr:
        try:
            text = (await asyncio.wait_for(p.stderr.read(4000), 5)).decode(errors="replace").strip()
        except asyncio.TimeoutError:
            pass
    return MediaError(f"ffmpeg could not read this source. {text.splitlines()[-1] if text else 'It contains nothing to play.'}")


async def _kill(p: asyncio.subprocess.Process) -> None:
    if p.returncode is None:
        try:
            p.kill()
        except ProcessLookupError:
            pass
    await p.wait()


class Pcm:
    """Gives a sound 20 milliseconds at a time."""

    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._pieces: Any = None
        self._rest = bytearray()
        self._started = False

    @classmethod
    async def open(cls, a: Audio) -> Pcm:
        self = cls()
        if a._kind == "samples":
            self._rest += a._source
        elif a._kind == "stream":
            self._pieces = a._source.__aiter__()
        else:
            self._process = await _ffmpeg([*_input(a._kind, a._source), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"])
        return self

    async def next(self) -> bytes | None:
        """The next frame, completed with silence at the end; None once finished."""
        size = FRAME * 2
        if self._process:
            assert self._process.stdout
            try:
                f = await self._process.stdout.readexactly(size)
            except asyncio.IncompleteReadError as e:
                f = e.partial
            if not f and not self._started:
                raise await _complaint(self._process)
            self._started = True
        else:
            while self._pieces is not None and len(self._rest) < size:
                try:
                    self._rest += _pcm(await self._pieces.__anext__())
                except StopAsyncIteration:
                    self._pieces = None
            f = bytes(self._rest[:size])
            del self._rest[:size]
        return f.ljust(size, b"\0") if f else None

    async def close(self) -> None:
        if self._process:
            await _kill(self._process)


def level(pcm: bytes) -> int:
    """Loudness written in front of each sound, on the same scale as the app."""
    s = _numbers(pcm)
    mean = sum(x * x for x in s) / max(len(s), 1) / 32768**2
    return min(max(round((20 * math.log10(math.sqrt(mean) + 1e-6) + 60) * 4.25), 0), 255)


def scale(pcm: bytes, volume: float) -> bytes:
    if volume == 1:
        return pcm
    return _pcm(min(max(int(x * volume), -32768), 32767) for x in _numbers(pcm))


def _needs() -> Any:
    try:
        import av
        import cryptography  # noqa: F401
    except ImportError as e:
        raise MediaError(f'Calls need a few more modules. Install them with: pip install "nookup[calls]" ({e})') from None
    return av


class Encoder:
    def __init__(self, bitrate: int):
        av = _needs()
        self._av, self._at = av, 0
        c = self._codec = av.CodecContext.create("libopus", "w")
        c.sample_rate, c.layout, c.format, c.bit_rate, c.options = SAMPLE_RATE, "mono", "s16", bitrate, {"application": "audio", "frame_duration": "20"}
        c.open()

    def encode(self, pcm: bytes) -> list[bytes]:
        f = self._av.AudioFrame(format="s16", layout="mono", samples=FRAME)
        f.sample_rate, f.pts = SAMPLE_RATE, self._at
        self._at += FRAME
        # The memory of a frame can be larger than its sound.
        plane = f.planes[0]
        plane.update(pcm.ljust(plane.buffer_size, b"\0"))
        return [bytes(p) for p in self._codec.encode(f)]


class Decoder:
    def __init__(self) -> None:
        self._av = _needs()
        c = self._codec = self._av.CodecContext.create("libopus", "r")
        c.sample_rate, c.layout = SAMPLE_RATE, "mono"
        c.open()

    def decode(self, packet: bytes) -> bytes | None:
        try:
            return b"".join(bytes(f.planes[0])[:f.samples * 2] for f in self._codec.decode(self._av.Packet(packet))) or None
        except self._av.FFmpegError:
            return None


class Video:
    """Something to show in a call as a shared screen. The picture keeps its proportions.

        Video.file("film.mp4", width=1920, height=1080, fps=30, bitrate=4000)"""

    def __init__(self, kind: str, source: Any, width: int = 1280, height: int = 720, fps: int = 30, bitrate: int = 2500):
        self._kind, self._source = kind, source
        self.width, self.height = (min(max(x, 64), 1920) & ~1 for x in (width, height))
        self.fps, self.bitrate = min(max(fps, 1), 60), min(max(bitrate, 100), 8000)

    @classmethod
    def file(cls, path: str | os.PathLike[str], **options: int) -> Video:
        """A video file, with its sound."""
        return cls("file", Path(path), **options)

    @classmethod
    def url(cls, url: str, **options: int) -> Video:
        """A direct link to a video, with its sound."""
        return cls("url", url, **options)

    @classmethod
    def screen(cls, **options: int) -> Video:
        """The screen of the machine that runs the bot."""
        return cls("screen", None, **options)

    @classmethod
    def pictures(cls, pictures: AsyncIterable[bytes], width: int, height: int, fps: int = 30, bitrate: int = 2500) -> Video:
        """Pictures drawn by the bot, in RGBA (width * height * 4 bytes each): an async generator. The sharing ends with it."""
        v = cls("pictures", pictures, width, height, fps, bitrate)
        if (v.width, v.height) != (width, height):
            raise MediaError("The width and the height must be even numbers from 64 to 1920.")
        return v

    @classmethod
    def _of(cls, v: Video | str | os.PathLike[str]) -> Video:
        if isinstance(v, Video):
            return v
        return cls.url(v) if isinstance(v, str) and _is_link(v) else cls.file(v)

    @property
    def _sound(self) -> Audio | None:
        return Audio(self._kind, self._source) if self._kind in ("file", "url") else None


class Vp8:
    """Encoded pictures (VP8), read from ffmpeg."""

    _process: asyncio.subprocess.Process
    _out: asyncio.StreamReader
    _rate: float
    _feeder: asyncio.Task[None] | None

    @classmethod
    async def open(cls, v: Video) -> Vp8:
        self, w, h, fps, rate = cls(), v.width, v.height, str(v.fps), f"{v.bitrate}k"
        self._feeder = None
        if v._kind == "screen":
            if sys.platform == "win32":
                source = ["-f", "gdigrab", "-framerate", fps, "-i", "desktop"]
            elif sys.platform == "darwin":
                source = ["-f", "avfoundation", "-framerate", fps, "-i", "Capture screen 0:none"]
            elif os.environ.get("DISPLAY"):
                source = ["-f", "x11grab", "-framerate", fps, "-i", os.environ["DISPLAY"]]
            else:
                raise MediaError("This machine has no screen (DISPLAY is not set).")
        elif v._kind == "pictures":
            source = ["-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", fps, "-i", "pipe:0"]
        else:
            source = _input(v._kind, v._source)
        self._process = await _ffmpeg([
            *source, "-an", "-vf", f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p",
            # A full picture every second: someone who starts watching never waits longer.
            "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-lag-in-frames", "0", "-auto-alt-ref", "0", "-g", fps,
            "-b:v", rate, "-maxrate", rate, "-bufsize", rate, "-threads", "4", "-flush_packets", "1", "-f", "ivf", "pipe:1",
        ], stdin=v._kind == "pictures")
        assert self._process.stdout
        self._out = self._process.stdout
        if v._kind == "pictures":
            self._feeder = asyncio.ensure_future(self._feed(v._source, w * h * 4))
        try:
            head = await self._out.readexactly(32)
        except asyncio.IncompleteReadError:
            head = b""
        except BaseException:
            await self.close()
            raise
        if head[:4] != b"DKIF":
            e = await _complaint(self._process)
            await self.close()
            raise e
        self._rate = max(int.from_bytes(head[20:24], "little"), 1) / max(int.from_bytes(head[16:20], "little"), 1)
        return self

    async def _feed(self, pictures: AsyncIterable[bytes], size: int) -> None:
        to = self._process.stdin
        assert to
        try:
            async for p in pictures:
                if len(p) != size:
                    raise MediaError(f"A picture must be {size} bytes long (width * height * 4), not {len(p)}.")
                to.write(p)
                await to.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print(f"[nookup] The pictures stopped: {e}", file=sys.stderr, flush=True)
        finally:
            to.close()

    async def next(self) -> tuple[float, bool, bytes] | None:
        """Seconds from the start, full picture or not, data."""
        try:
            h = await self._out.readexactly(12)
            data = await self._out.readexactly(int.from_bytes(h[:4], "little"))
        except asyncio.IncompleteReadError:
            return None
        return int.from_bytes(h[4:], "little") * self._rate, bool(data) and data[0] & 1 == 0, data

    async def close(self) -> None:
        if self._feeder:
            self._feeder.cancel()
        await _kill(self._process)
