import pytest

from app.video_replay import count_pills


def test_count_pills_excludes_small_box_detections_and_other_classes():
    predictions = [
        {"class": "pills", "width": 96, "height": 93},
        {"class": "pills", "width": 81, "height": 94},
        {"class": "pills", "width": 34, "height": 73},
        {"class": "pills", "width": 22, "height": 18},
        {"class": "packaging", "width": 100, "height": 40},
    ]

    assert count_pills(predictions) == 4
    assert count_pills(predictions, minimum_box_area=600) == 3


def test_invalid_box_is_a_response_error_instead_of_a_zero_count():
    with pytest.raises(RuntimeError, match="바운딩 박스"):
        count_pills([{"class": "pills", "width": None, "height": 40}], minimum_box_area=600)
