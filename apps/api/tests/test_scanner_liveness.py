import inspect

from app.services import scanner_liveness as liveness_module
from app.services.scanner_liveness import (
    LONG_STEP_LIMIT_SECONDS,
    STEP_LIMIT_SECONDS,
    Liveness,
    beat_once,
)


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeRedis:
    def __init__(self) -> None:
        self.writes: list[tuple[str, int]] = []

    async def set(self, key: str, value: str, ex: int) -> None:
        self.writes.append((key, ex))


def test_a_loop_that_stops_moving_stops_beating():
    clock = Clock()
    liveness = Liveness(clock)
    clock.now += STEP_LIMIT_SECONDS
    assert liveness.alive()
    clock.now += 1
    assert not liveness.alive()
    liveness.progressed()
    assert liveness.alive()


def test_a_slow_start_keeps_beating_but_not_for_ever():
    clock = Clock()
    liveness = Liveness(clock)
    with liveness.long_step():
        clock.now += 8 * 60
        assert liveness.alive()
        clock.now += LONG_STEP_LIMIT_SECONDS
        assert not liveness.alive()
    # Back to the short limit once the step is over.
    assert liveness.alive()
    clock.now += STEP_LIMIT_SECONDS + 1
    assert not liveness.alive()


async def test_the_beat_writes_the_key_only_while_alive():
    clock = Clock()
    liveness = Liveness(clock)
    redis = FakeRedis()
    await beat_once(redis, liveness, logger=None)
    clock.now += STEP_LIMIT_SECONDS + 1
    await beat_once(redis, liveness, logger=None)
    assert redis.writes == [(liveness_module.HEARTBEAT_KEY, 90)]


def test_the_scanner_marks_its_slow_steps():
    from app import worker

    source = inspect.getsource(worker.run)
    assert '"scanner:heartbeat"' not in source, "only the heartbeat task writes it"
    assert source.index("keep_beating(") < source.index("while True")
    assert source.index("with liveness.long_step():") < source.index("await backfill_daily_history(")
