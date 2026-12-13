"""단일 카메라 관리자.

카메라를 한 번만 열고 여러 파이프라인에 프레임을 배분한다.
각 파이프라인은 subscribe()로 queue.Queue를 받아 독립적으로 소비한다.
큐가 꽉 차면 오래된 프레임을 버리고 최신 프레임을 넣는다 (drop-oldest).
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Any

import cv2

# 장치가 열린 뒤 첫 프레임을 기다리는 한도. USB 카메라는 깨어나는 데 몇 초 걸린다.
FIRST_FRAME_TIMEOUT_S = 10.0
# 연결 실패 시 재시도 간격: 1, 2, 4, 8초 … 최대 10초. 성공할 때까지 계속 시도한다.
RETRY_BASE_S = 1.0
RETRY_MAX_S = 10.0
# 연속으로 이만큼 read 실패하면 끊긴 것으로 보고 다시 연결한다 (약 2초).
MAX_READ_MISSES = 40


class CameraManager:
    def __init__(
        self,
        source: int | str = 0,
        resolution: tuple[int, int] | None = (1920, 1080),
        fps: int = 30,
    ) -> None:
        self._source = source
        self._resolution = resolution
        self._fps = fps
        self._queues: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._latest_frame: Any | None = None

    def subscribe(self, maxsize: int = 2) -> queue.Queue:
        """프레임 큐 생성 후 반환. 파이프라인은 이 큐에서 프레임을 소비한다."""
        q: queue.Queue = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._queues.append(q)
        return q

    def start(self) -> None:
        self._running = True
        print(f"[camera] starting source={self._source} resolution={self._resolution} fps={self._fps}", flush=True)
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="camera-manager"
        )
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def latest_frame(self) -> Any | None:
        with self._lock:
            return None if self._latest_frame is None else self._latest_frame.copy()

    def _open(self) -> cv2.VideoCapture:
        # CAP_DSHOW는 Windows 전용 백엔드. macOS/Linux에서는 기본 백엔드(AVFoundation/V4L2) 사용.
        if sys.platform == "win32":
            cap = cv2.VideoCapture(self._source, cv2.CAP_DSHOW)
        else:
            cap = cv2.VideoCapture(self._source)
        if self._resolution is not None:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._resolution[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._resolution[1])
        if self._fps:
            cap.set(cv2.CAP_PROP_FPS, self._fps)
        return cap

    def _connect(self) -> cv2.VideoCapture | None:
        """열리고 첫 프레임이 나올 때까지 재시도. stop() 되면 None."""
        attempt = 0
        while self._running:
            attempt += 1
            cap = self._open()
            if cap.isOpened():
                # 장치는 열렸어도 첫 프레임이 늦게 나오는 경우가 있어 잠시 기다린다.
                deadline = time.monotonic() + FIRST_FRAME_TIMEOUT_S
                while self._running and time.monotonic() < deadline:
                    ret, _ = cap.read()
                    if ret:
                        print(
                            f"[camera] 연결됨 (시도 {attempt})  "
                            f"w={cap.get(cv2.CAP_PROP_FRAME_WIDTH):.0f}  "
                            f"h={cap.get(cv2.CAP_PROP_FRAME_HEIGHT):.0f}  "
                            f"fps={cap.get(cv2.CAP_PROP_FPS):.0f}",
                            flush=True,
                        )
                        return cap
                    time.sleep(0.05)
                print(
                    f"[camera] 열렸지만 {FIRST_FRAME_TIMEOUT_S:.0f}초 동안 프레임 없음 "
                    f"(시도 {attempt})",
                    flush=True,
                )
            else:
                print(f"[camera] 열기 실패 source={self._source} (시도 {attempt})", flush=True)
            cap.release()
            delay = min(RETRY_BASE_S * 2 ** (attempt - 1), RETRY_MAX_S)
            print(f"[camera] {delay:.0f}초 후 재시도", flush=True)
            self._sleep(delay)
        return None

    def _sleep(self, seconds: float) -> None:
        """stop() 되면 바로 깨어나도록 잘게 나눠 잔다."""
        end = time.monotonic() + seconds
        while self._running and time.monotonic() < end:
            time.sleep(0.1)

    def _loop(self) -> None:
        print("[camera] loop entered", flush=True)
        cap = self._connect()
        if cap is None:
            return

        misses = 0
        try:
            while self._running:
                ret, frame = cap.read()
                if not ret:
                    misses += 1
                    if misses < MAX_READ_MISSES:
                        time.sleep(0.05)
                        continue
                    print(
                        "[camera] 프레임이 계속 안 나옴 — 카메라 연결 끊김, 다시 연결 시도",
                        flush=True,
                    )
                    cap.release()
                    cap = self._connect()
                    if cap is None:
                        return
                    misses = 0
                    continue
                misses = 0
                with self._lock:
                    self._latest_frame = frame.copy()
                    qs = list(self._queues)
                for q in qs:
                    if q.full():
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                    try:
                        q.put_nowait(frame)
                    except queue.Full:
                        pass
        finally:
            if cap is not None:
                cap.release()
