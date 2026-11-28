import asyncio

from agentia_gateway import protocol
from agentia_gateway.sessions import Session


class FakeWs:
    def __init__(self, fail=False):
        self.sent, self.fail, self.closed = [], fail, False

    async def send_json(self, msg):
        if self.fail:
            raise RuntimeError("roto")
        self.sent.append(msg)

    async def close(self, code=1000, reason=""):
        self.closed = True


def delta(text, partial=True, mid="a1"):
    return protocol.agent_message(mid, "s", text, partial)


def test_buzon_fusiona_deltas_y_final_sustituye():
    async def run():
        s = Session("s", "d", outbox_limit=100)
        await s.send(delta("Ho"))
        await s.send(delta("la"))
        await s.send(delta("Hola", partial=False))
        await s.send(protocol.session_state("idle", "s"))
        ws = FakeWs()
        await s.attach(ws)
        return ws.sent

    sent = asyncio.run(run())
    assert sent[0]["state"] == "ready"  # ready siempre primero
    assert [(m.get("content", {}).get("text"), m.get("partial")) for m in sent[1:2]] == [("Hola", False)]
    assert sent[2]["state"] == "idle"


def test_buzon_limitado():
    async def run():
        s = Session("s", "d", outbox_limit=3)
        for i in range(10):
            await s.send(protocol.agent_message(f"m{i}", "s", "x", False))
        ws = FakeWs()
        await s.attach(ws)
        return [m["id"] for m in ws.sent[1:]]

    assert asyncio.run(run()) == ["m7", "m8", "m9"]


def test_envio_fallido_pasa_al_buzon_y_se_reenvia():
    async def run():
        s = Session("s", "d", outbox_limit=10)
        bad = FakeWs()
        await s.attach(bad)
        bad.fail = True
        await s.send(protocol.agent_message("m1", "s", "hola", False))
        assert not s.connected
        good = FakeWs()
        await s.attach(good)
        return [m["type"] for m in good.sent]

    assert asyncio.run(run()) == ["session.state", "message.agent"]


def test_nueva_conexion_reemplaza_a_la_anterior():
    async def run():
        s = Session("s", "d", outbox_limit=10)
        old, new = FakeWs(), FakeWs()
        await s.attach(old)
        await s.attach(new)
        return old.closed

    assert asyncio.run(run()) is True


def test_mark_seen():
    s = Session("s", "d", outbox_limit=10)
    assert s.mark_seen("a") and not s.mark_seen("a") and s.mark_seen("b")
