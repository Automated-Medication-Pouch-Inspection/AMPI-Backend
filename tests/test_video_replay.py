import pytest

from app.video_replay import PouchSample, ReplayManifest, count_pills, extract_samples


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


def test_deduplication_keeps_distinct_pills_that_touch():
    large = {"class": "pills", "x": 94, "y": 64, "width": 62, "height": 64, "confidence": 0.8}
    duplicate = {**large, "x": 95, "width": 42, "height": 50, "confidence": 0.45}
    touching = {**large, "x": 134, "width": 56, "confidence": 0.7}
    print_mark = {**large, "x": 41, "width": 21, "height": 41, "confidence": 0.6}

    assert count_pills([duplicate, touching, print_mark, large]) == 4
    assert (
        count_pills(
            [duplicate, touching, print_mark, large], minimum_box_area=1000, deduplicate=True
        )
        == 2
    )


def test_extract_samples_rotates_clockwise_before_padding(tmp_path):
    av = pytest.importorskip("av")
    image = pytest.importorskip("PIL.Image")

    video = tmp_path / "sample.mp4"
    source = image.new("RGB", (32, 16), "red")
    source.paste("blue", (16, 0, 32, 16))
    with av.open(str(video), "w") as container:
        stream = container.add_stream("mpeg4", rate=10)
        stream.width, stream.height = source.size
        stream.pix_fmt = "yuv420p"
        for packet in stream.encode(av.VideoFrame.from_image(source)) + stream.encode():
            container.mux(packet)

    manifest = ReplayManifest(
        width=32,
        height=16,
        samples=[
            PouchSample(
                id="rotated",
                at_seconds=0,
                crop=(0, 0, 32, 16),
                visible_count=None,
                clockwise_rotation=90,
            )
        ],
    )

    [(_, path, _)] = extract_samples(video, manifest, tmp_path, pad_size=40)
    with image.open(path) as result:
        assert result.size == (40, 40)
        assert result.getpixel((20, 12))[0] > 200
        assert result.getpixel((20, 28))[2] > 200
