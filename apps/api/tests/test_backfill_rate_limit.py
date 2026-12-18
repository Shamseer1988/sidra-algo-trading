from datetime import date

from app.services import upstox_backfill
from app.services.upstox_backfill import needs_daily_fetch, previous_weekday


class Answer:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code


class Client:
    def __init__(self, *codes: int) -> None:
        self.codes = list(codes)
        self.calls = 0

    async def get(self, url: str) -> Answer:
        self.calls += 1
        return Answer(self.codes.pop(0))


async def test_a_refused_request_is_asked_again_after_a_wait(monkeypatch):
    waits: list[float] = []

    async def no_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(upstox_backfill.asyncio, "sleep", no_sleep)
    client = Client(429, 429, 200)
    answer = await upstox_backfill._get(client, "u")
    assert answer.status_code == 200
    assert client.calls == 3
    assert waits[:2] == [2.0, 5.0]


async def test_it_gives_up_after_the_last_wait(monkeypatch):
    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(upstox_backfill.asyncio, "sleep", no_sleep)
    client = Client(429, 429, 429, 429)
    assert (await upstox_backfill._get(client, "u")).status_code == 429
    assert client.calls == 4


def test_the_previous_weekday_skips_the_weekend():
    assert previous_weekday(date(2026, 12, 21)) == date(2026, 12, 18)  # Monday -> Friday
    assert previous_weekday(date(2026, 12, 18)) == date(2026, 12, 17)


def test_only_shares_missing_the_last_session_are_fetched():
    today = date(2026, 12, 18)
    latest = {"A": date(2026, 12, 17), "B": date(2026, 12, 16), "C": date(2026, 12, 18)}
    assert needs_daily_fetch(["A", "B", "C", "D"], latest, today) == ["B", "D"]
