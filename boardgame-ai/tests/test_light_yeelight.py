"""YeelightDriver 연결 처리: 끊긴 연결 재시도, 명령 직렬화, 낡은 명령 건너뛰기.

가짜 전구(TCP 서버)를 띄워 실제 python-yeelight 경로를 그대로 탄다.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading

import pytest

pytest.importorskip("yeelight")

from bulb.driver import yeelight as ydrv  # noqa: E402
from bulb.driver.yeelight import YeelightDriver  # noqa: E402


class FakeBulb:
    """명령을 받으면 ok로 답한다. 첫 연결만 drop_after개를 받은 뒤 끊는다."""

    def __init__(self, drop_after: int | None = None, delay_s: float = 0.0) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        self.drop_after = drop_after
        self.delay_s = delay_s
        self.commands: list[dict] = []
        self.connections = 0
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with self._lock:
                self.connections += 1
                first = self.connections == 1
            threading.Thread(target=self._serve, args=(conn, first), daemon=True).start()

    def _serve(self, conn: socket.socket, first: bool) -> None:
        handled = 0
        buf = b""
        with conn:
            while True:
                try:
                    data = conn.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while b"\r\n" in buf:
                    line, buf = buf.split(b"\r\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    cmd = json.loads(line)
                    with self._lock:
                        self.active += 1
                        self.max_active = max(self.max_active, self.active)
                    if self.delay_s:
                        threading.Event().wait(self.delay_s)
                    with self._lock:
                        self.active -= 1
                        self.commands.append(cmd)
                    handled += 1
                    if first and self.drop_after is not None and handled >= self.drop_after:
                        return  # 답 없이 끊는다 — 핫스팟이 잠깐 끊긴 상황
                    conn.sendall(json.dumps({"id": cmd["id"], "result": ["ok"]}).encode() + b"\r\n")

    def close(self) -> None:
        self.server.close()


@pytest.fixture
def fake(monkeypatch):
    bulbs: list[FakeBulb] = []

    def make(**kw) -> FakeBulb:
        b = FakeBulb(**kw)
        bulbs.append(b)
        monkeypatch.setattr(ydrv, "YEELIGHT_PORT", b.port)
        return b

    yield make
    for b in bulbs:
        b.close()


def test_명령이_전구까지_간다(fake):
    bulb = fake()
    driver = YeelightDriver("127.0.0.1")
    asyncio.run(driver.apply((255, 0, 0), 80, 300))
    assert [c["method"] for c in bulb.commands] == ["set_scene"]
    asyncio.run(driver.close())


def test_끊긴_연결은_다시_붙어서_한_번_더_보낸다(fake):
    # 첫 명령에 답하지 않고 끊는다. 드라이버는 새로 연결해 같은 명령을 다시 보내야 한다.
    bulb = fake(drop_after=1)
    driver = YeelightDriver("127.0.0.1")
    asyncio.run(driver.apply((0, 255, 0), 80, 300))
    assert bulb.connections == 2
    assert len(bulb.commands) == 2
    asyncio.run(driver.close())


def test_명령은_전구당_하나씩만_나가고_낡은_명령은_건너뛴다(fake):
    bulb = fake(delay_s=0.2)
    driver = YeelightDriver("127.0.0.1")

    async def burst() -> None:
        await asyncio.gather(*(driver.apply((i, 0, 0), 80, 300) for i in range(5)))

    asyncio.run(burst())
    # 같은 소켓에서 동시에 처리된 명령이 없어야 한다.
    assert bulb.max_active == 1
    # 첫 명령이 도는 동안 쌓인 것 중 마지막 것만 나간다.
    assert len(bulb.commands) < 5
    # 마지막으로 나간 건 가장 최근 색 (4, 0, 0) = 0x040000 = 262144.
    assert "262144" in json.dumps(bulb.commands[-1]["params"])
    asyncio.run(driver.close())


def test_전구가_거절한_명령은_재시도하지_않는다(fake, monkeypatch):
    fake()
    driver = YeelightDriver("127.0.0.1")
    calls = []

    def refuse() -> None:
        calls.append(1)
        driver._ensure_bulb()
        raise RuntimeError("client quota exceeded")

    driver._latest = 1
    with pytest.raises(RuntimeError):
        driver._send(1, refuse)
    assert len(calls) == 1
    asyncio.run(driver.close())
