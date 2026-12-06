from collections.abc import Sequence

PATTERN_WINDOW_SIZE = 6


def expected_count(pattern: Sequence[int], sequence_number: int) -> int:
    return pattern[(sequence_number - 1) % len(pattern)]


def learn_pattern(observations: Sequence[tuple[int, int | None]]) -> list[int] | None:
    """Find an exact repeat in the latest contiguous readable window, in pouch order."""
    usable: list[tuple[int, int]] = []
    for position, count in observations[-PATTERN_WINDOW_SIZE:]:
        if count is None:
            usable.clear()
            continue
        if usable and position != usable[-1][0] + 1:
            usable.clear()
        usable.append((position, count))

    for period in range(1, 4):
        if len(usable) < max(5, 2 * period):
            continue
        pattern = [0] * period
        for position, count in usable[:period]:
            pattern[(position - 1) % period] = count
        if all(expected_count(pattern, position) == count for position, count in usable):
            return pattern
    return None
