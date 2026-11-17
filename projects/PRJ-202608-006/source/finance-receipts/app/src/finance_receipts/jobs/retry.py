from collections.abc import Callable


RETRY_SECONDS = (120, 600, 1800)
RETRYABLE = frozenset(
    {"timeout", "http_429", "http_500", "http_502", "http_503", "http_504"}
)


def next_delay_seconds(
    attempt: int,
    error_kind: str,
    jitter: Callable[[int], int],
) -> int | None:
    if type(attempt) is not int:
        raise TypeError("attempt must be an integer")
    if attempt < 0:
        raise ValueError("attempt must be non-negative")
    if not isinstance(error_kind, str):
        raise TypeError("error kind must be text")
    if error_kind not in RETRYABLE or attempt >= len(RETRY_SECONDS):
        return None
    base = RETRY_SECONDS[attempt]
    limit = base // 5
    offset = jitter(limit)
    if type(offset) is not int:
        raise TypeError("jitter must return an integer number of seconds")
    bounded_offset = max(-limit, min(limit, offset))
    return max(0, base + bounded_offset)
