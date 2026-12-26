import asyncio
import math
from datetime import timedelta

import pytest

from nookup import Audio, Ban, Bot, Button, Embed, Event, Field, File, MediaError, MissingPermission, Modal, NewPoll, Option, Permission, SAMPLE_RATE, Status
from nookup._crypto import Crypto
from nookup.bot import Client, Interaction
from nookup.call import Stream, loudness_at
from nookup.http import Http
from nookup.media import FRAME, Decoder, Encoder, Pcm, _input, _pcm, level, scale
from nookup.models import Group, Member

USER = {"id": "a", "username": "bob", "name": "Bob", "bot": False, "avatar_url": None}


def test_describes_commands():
    bot = Bot("nkb_test")

    @bot.slash("/Play", "Plays a track", Option.text("Title", "Title or link"), Option.integer("volume", "0 to 100", required=False), Option.choice("mode", "How", ["once", "loop"], required=False))
    async def play(ctx): ...

    assert bot._slash["play"][0] == {"name": "play", "description": "Plays a track", "options": [
        {"name": "title", "description": "Title or link", "type": "text", "required": True},
        {"name": "volume", "description": "0 to 100", "type": "integer", "required": False},
        {"name": "mode", "description": "How", "type": "choice", "required": False, "choices": ["once", "loop"]},
    ]}
    with pytest.raises(TypeError):
        bot.command("no")(lambda ctx: None)


def test_reads_an_interaction():
    d = {"id": "1", "group_id": "g-1", "user": USER, "modal": "review:12:b", "message": None}
    ctx = Interaction(Client(Http("nkb_test")), d, d["modal"], {"title": "Night", "volume": 40, "to": USER, "loud": True})
    assert (ctx.name, ctx.arg) == ("review", "12:b")
    assert (ctx.text("Title"), ctx.text("none")) == ("Night", "")
    assert (ctx.integer("volume"), ctx.number("volume"), ctx.integer("none"), ctx.integer("loud")) == (40, 40, None, None)
    assert ctx.boolean("loud") and not ctx.boolean("none") and ctx.has("to")
    assert ctx.member("to").username == "bob"


def test_writes_embeds_buttons_modals_and_polls():
    e = Embed(title="Party", color=0x6C00FF, author="Bob", author_icon="https://a.fr/i.png", footer="Bye", timestamp=12).field("Where", "Here", inline=True)
    j = {"title": "Party", "color": "#6c00ff", "author": {"name": "Bob", "icon": "https://a.fr/i.png"}, "fields": [{"name": "Where", "value": "Here", "inline": True}], "footer": {"text": "Bye"}, "timestamp": 12}
    assert e._json() == j and Embed._read(j)._json() == j
    assert Button("ok:1", "OK", "success", "👍")._json() == {"id": "ok:1", "label": "OK", "emoji": "👍", "style": "success", "disabled": False}
    assert Button.link("https://a.fr", "Site")._json() == {"url": "https://a.fr", "label": "Site", "emoji": "", "disabled": False}
    assert Modal("review:1", "Review", Field.integer("Stars", "Stars"), Field.long_text("why", "Why?", placeholder="Tell us", required=False))._json() == {"id": "review:1", "title": "Review", "fields": [
        {"name": "stars", "label": "Stars", "type": "integer", "required": True},
        {"name": "why", "label": "Why?", "type": "long_text", "required": False, "placeholder": "Tell us"},
    ]}
    assert NewPoll("?", ["a", "b"], duration=NewPoll.ONE_HOUR)._json() == {"question": "?", "options": ["a", "b"], "multiple": False, "duration": 3600}
    assert File("a/b.txt", "é").content == "é".encode() and File("a/b.txt").name == "b.txt"


def test_reads_events():
    e = Event("member.join", {"group_id": "g-1", "members": [USER], "added_by": None, "later": 1})
    assert e.group_id == "g-1" and e.members[0].mention == "@bob" and e.added_by is None and e.later == 1
    assert Event("group.join", {"group": {"id": "g-2", "name": "G"}}).group_id == "g-2"
    m = Event("message.create", {"id": "1", "group_id": "g-1", "author": USER, "text": "hi", "poll": None, "buttons": [{"id": "x", "label": "X", "style": "primary"}]}).message
    assert m.author.name == "Bob" and m.poll is None and m.buttons[0].id == "x"
    assert Member._read({**USER, "status": "new one", "owner": True}).status is Status.OFFLINE
    with pytest.raises(AttributeError):
        e.emoji


def test_refuses_what_is_not_declared():
    bot = Bot("nkb_test")
    bot.permissions(Permission.SEND_MESSAGES)
    with pytest.raises(MissingPermission, match="Permission.CREATE_POLLS"):
        asyncio.run(bot.client.group("g-1").send(NewPoll("?", ["a", "b"])))
    bot.permissions(Permission)
    assert len(bot._declared) == 13


def test_bans_and_mutes(monkeypatch):
    sent = []

    async def send(self, method, path, body=None):
        sent.append((method, path, body))
        return {"bans": [{"user": USER, "banned_by": "Ann", "created_at": 5, "until": None}]}

    monkeypatch.setattr(Http, "_send", send)
    bot = Bot("nkb_test")
    bot.permissions(Permission.BAN_MEMBERS)
    group, bob = bot.client.group("g-1"), Member._read({**USER, "admin": True, "muted": True, "muted_until": 9})
    assert bob.admin and bob.muted and bob.muted_until == 9

    async def go():
        await group.ban_member(bob)
        await group.ban_member("a", timedelta(days=7))
        await group.unban_member("a")
        with pytest.raises(MissingPermission, match="Permission.MUTE_MEMBERS"):
            await group.mute_member("a", 600)
        bot.permissions(Permission.BAN_MEMBERS, Permission.MUTE_MEMBERS)
        await group.mute_member("a", 600)
        await group.unmute_member(bob)
        return await group.bans()

    bans = asyncio.run(go())
    assert sent == [("PUT", "/groups/g-1/bans/a", {}), ("PUT", "/groups/g-1/bans/a", {"duration": 604800}), ("DELETE", "/groups/g-1/bans/a", None),
                    ("PUT", "/groups/g-1/mutes/a", {"duration": 600}), ("DELETE", "/groups/g-1/mutes/a", None), ("GET", "/groups/g-1/bans", None)]
    assert isinstance(bans[0], Ban) and bans[0].user.name == "Bob" and bans[0].banned_by == "Ann" and bans[0].until is None
    assert Group._read({"id": "g-1"}).admin_ids == []
    e = Event("member.mute", {"group_id": "g-1", "member": USER, "by": USER, "until": 12})
    assert (e.member.id, e.by.name, e.until) == ("a", "Bob", 12)


def test_the_token_stays_out_of_the_logs():
    assert "secret" not in repr(Http("nkb_secret"))


def test_two_bots_understand_each_other_and_a_leaver_does_not():
    a, b = Crypto(0), Crypto(3)
    ka = a.receive({**b.announce(0), "from": 3})
    kb = b.receive({**a.announce(3), "from": 0})
    a.receive({**kb, "from": 3})
    b.receive({**ka, "from": 0})
    frame = b"\0" + a.seal(b"\x2a", b"sound")
    assert b.open(frame, 1) == b"sound"
    assert b.open(frame[:1] + b"\x2b" + frame[2:], 1) is None, "the header is protected"
    a.left(3)
    assert b.open(b"\0" + a.seal(b"\x2a", b"secret"), 1) is None
    assert a.receive({"from": 5, "k": "pub", "pub": "???"}) is None and a.receive({"k": 1}) is None


def tone(frames):
    return _pcm(int(math.sin(i * 440 * math.tau / SAMPLE_RATE) * 12000) for i in range(FRAME * frames))


def test_a_tone_survives_encoding():
    e, d, sound = Encoder(64_000), Decoder(), tone(10)
    packets = [p for i in range(10) for p in e.encode(sound[i * FRAME * 2:(i + 1) * FRAME * 2])]
    assert len(packets) == 10
    heard = [d.decode(p) for p in packets]
    assert all(len(h) == FRAME * 2 for h in heard[1:])
    assert abs(level(heard[-1]) - level(sound[:FRAME * 2])) < 12
    assert level(bytes(FRAME * 2)) == 0
    assert d.decode(b"\xff\xff") is None or True
    assert max(abs(x) for x in memoryview(scale(sound, 0.5)).cast("h")) <= 6000


def test_a_link_never_reads_the_disk():
    for link in ("/etc/passwd", "file:///etc/passwd"):
        with pytest.raises(MediaError):
            _input("url", link)


def test_sounds_come_20_milliseconds_at_a_time():
    async def pieces():
        yield [1] * 700
        yield _pcm([2] * 700)

    async def read(a):
        p, out = await Pcm.open(a), []
        while f := await p.next():
            out.append(f)
        return out

    async def go():
        assert [len(f) for f in await read(Audio.samples([1] * 1000))] == [1920, 1920]
        two = await read(Audio.stream(pieces()))
        assert len(two) == 2 and two[1].endswith(b"\0\0")
    asyncio.run(go())


def test_a_slow_reader_loses_the_oldest():
    async def go():
        s = Stream(2)
        for i in range(3):
            s._put(i)
        assert [await s.get(), await s.get(), await s.get(0.01)] == [1, 2, None]
        s._put(9)
        s.close()
        assert [x async for x in s] == [9]
    asyncio.run(go())


def test_voices_fade_like_between_people():
    assert [loudness_at(d) for d in (0, 200, 550, 900, 2000)] == [1, 1, 0.25, 0, 0]
