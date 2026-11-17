import pytest

from finance_receipts.jobs.retry import next_delay_seconds


@pytest.mark.parametrize(
    "error_kind",
    ["timeout", "http_429", "http_500", "http_502", "http_503", "http_504"],
)
def test_retryable_errors_have_exact_three_bounded_delays(error_kind: str) -> None:
    assert [
        next_delay_seconds(attempt, error_kind, jitter=lambda _: 0)
        for attempt in range(4)
    ] == [120, 600, 1800, None]


@pytest.mark.parametrize(
    "error_kind",
    ["bad_schema", "http_401", "http_403", "budget", "bad_file", "HTTP_500"],
)
def test_terminal_errors_never_retry(error_kind: str) -> None:
    assert next_delay_seconds(0, error_kind, jitter=lambda _: 0) is None


def test_jitter_is_clamped_to_twenty_percent_and_never_negative() -> None:
    assert next_delay_seconds(0, "timeout", jitter=lambda limit: limit * 100) == 144
    assert next_delay_seconds(0, "timeout", jitter=lambda limit: -limit * 100) == 96
    assert next_delay_seconds(2, "timeout", jitter=lambda limit: -10_000) == 1440


@pytest.mark.parametrize("attempt", [-1, True, 1.5])
def test_invalid_attempt_is_rejected(attempt: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        next_delay_seconds(attempt, "timeout", jitter=lambda _: 0)  # type: ignore[arg-type]


def test_non_integer_jitter_is_rejected() -> None:
    with pytest.raises(TypeError):
        next_delay_seconds(0, "timeout", jitter=lambda _: 0.5)  # type: ignore[arg-type,return-value]
