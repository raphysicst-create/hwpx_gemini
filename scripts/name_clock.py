"""이름으로 빈칸 찾기·채우기의 시간 상한 하나. 넘으면 NameTimeUp으로 멈춘다(파일은 고치지 않은 채로 끝난다).

쓰는 법: 도구가 `with name_limit(시작 시각):` 안에서 일하고, 이름을 다루는 코드는 되풀이할 때마다 check_time()을 부른다.
name_limit 밖에서는 check_time()이 아무 일도 하지 않으므로 이름을 쓰지 않는 고치기는 예전처럼 끝까지 돈다.
시험은 clock을 바꿔 끼운다.

검증: python tests/test_name_clock.py
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

NAME_SECONDS = 7.0              # 도구가 시작된 때부터 센다. 한 단계가 끝나야 멈추는 곳이 있어 10초보다 넉넉히 낮춘다
clock = time.monotonic
_deadline: ContextVar[float | None] = ContextVar("name_deadline", default=None)      # 요청(스레드)마다 따로


class ScanLimit(SystemExit):
    """문서가 너무 커서 빈칸의 이름을 다루지 않았다. 글은 사용자에게 그대로 보여도 되는 말."""


class NameTimeUp(ScanLimit):
    pass


def now() -> float:
    return clock()


def check_time() -> None:
    deadline = _deadline.get()
    if deadline is not None and clock() > deadline:
        raise NameTimeUp(f"문서가 너무 커서 정한 시간({NAME_SECONDS:g}초) 안에 이름으로 빈칸을 찾거나 채우지 못했습니다(파일은 그대로입니다). "
                         "slots_hwpx의 자리(slots)를 보고 slot_changes로 채우세요")


@contextmanager
def name_limit(started: float | None, seconds: float | None = None) -> Iterator[None]:
    """started부터 seconds(없으면 NAME_SECONDS) 안에 끝나야 한다. started가 None이면 상한을 걸지 않는다."""
    if started is None:
        yield
        return
    until, outer = started + (NAME_SECONDS if seconds is None else seconds), _deadline.get()
    token = _deadline.set(until if outer is None else min(until, outer))      # 안에서 다시 걸어도 늘어나지 않는다
    try:
        check_time()
        yield
        check_time()
    finally:
        _deadline.reset(token)
