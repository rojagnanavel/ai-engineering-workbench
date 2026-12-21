from app.core.rate_limit import SlidingWindowLimiter


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_allows_up_to_the_limit_then_says_how_long_to_wait() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(2, window_seconds=60, clock=clock)
    assert limiter.check("alice") is None
    clock.now = 10
    assert limiter.check("alice") is None
    clock.now = 20
    assert limiter.check("alice") == 40  # the first attempt leaves the window at t=60


def test_keys_are_independent_and_the_window_slides() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(1, window_seconds=60, clock=clock)
    assert limiter.check("alice") is None
    assert limiter.check("bob") is None
    assert limiter.check("alice") is not None
    clock.now = 60
    assert limiter.check("alice") is None


def test_rejected_attempts_do_not_extend_the_wait() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(1, window_seconds=60, clock=clock)
    limiter.check("alice")
    for second in range(1, 59):
        clock.now = second
        assert limiter.check("alice") is not None
    clock.now = 60
    assert limiter.check("alice") is None
