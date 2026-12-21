from pathlib import Path

import pytest

from app.pouch_count_replay import CountedFrame, count_pouch
from app.pouch_split import Marker, Observation, PouchCandidate, SplitCalibration, SplitResult
from app.video_inspection import VideoPouch, recheck_frames, record_recheck


@pytest.mark.parametrize("expected", [0, 2, 3, 4])
def test_same_count_in_distinct_frames_outputs_its_own_quantity(expected):
    frames = [CountedFrame(1.0, "a.jpg", expected), CountedFrame(1.2, "b.jpg", expected)]

    assert count_pouch(frames, infer=True) == (expected, "counted")


def test_disagreement_does_not_replace_the_lower_count():
    frames = [CountedFrame(1.0, "a.jpg", 2), CountedFrame(1.2, "b.jpg", 3)]

    assert count_pouch(frames, infer=True) == (None, "frame_disagreement")


def test_same_source_frame_is_not_a_second_confirmation():
    frames = [CountedFrame(1.0, "a.jpg", 2), CountedFrame(1.0, "b.jpg", 2)]

    assert count_pouch(frames, infer=True) == (None, "insufficient_frames")


def test_inference_failure_is_distinct_from_a_zero_detection():
    frames = [
        CountedFrame(1.0, "a.jpg", 2),
        CountedFrame(1.2, "b.jpg", error="연결 실패"),
    ]

    assert count_pouch(frames, infer=True) == (None, "inference_error")


@pytest.mark.parametrize(
    ("first", "retry", "expected"),
    [
        ([2, 3], 3, 3),
        ([2, 3], 4, None),
        ([2, 3], None, None),
        ([None, 0], 3, 3),
        ([None, None], 0, None),
        ([None, 0], 0, 0),
    ],
)
def test_video_recheck_preserves_unresolved_pouch_order(first, retry, expected):
    pouch = VideoPouch(
        sequence_number=7,
        frame_seconds=2.0,
        detected_count=None,
        frame_counts=first,
        status="frame_disagreement",
    )
    frames = [
        {"timestamp": 2.3, "detected_count": retry},
        {"timestamp": 2.6, "detected_count": retry},
    ]
    record_recheck(pouch, retry, frames)

    assert pouch.sequence_number == 7
    assert pouch.detected_count == expected
    assert pouch.recheck_frame_counts == [retry, retry]
    assert pouch.status == (
        "counted_after_recheck" if expected is not None else "frame_disagreement"
    )


def test_recheck_stops_when_the_pouch_starts_moving():
    calibration = SplitCalibration.model_validate_json(
        (Path(__file__).parent / "fixtures" / "img-7070-pouch-calibration.json").read_text()
    )
    marker = (Marker(55, 250, 0.7),)
    pouch = PouchCandidate(start=1.6, end=1.9, frame=2.0, method="feed")
    observations = [
        Observation(2.0, markers=marker),
        Observation(2.3, markers=marker),
        Observation(2.5, advance=10, markers=marker),
        Observation(2.6, markers=marker),
    ]
    split = SplitResult(1920, 1080, 270, observations, [pouch], [])

    assert recheck_frames(split, calibration, pouch, next_start=3.0) == []
