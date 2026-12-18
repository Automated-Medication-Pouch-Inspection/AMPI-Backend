from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

if TYPE_CHECKING:
    import numpy as np

type Region = tuple[int, int, int, int]


class SplitCalibration(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    sample_fps: float = Field(gt=0, le=30)
    motion_region: Region
    camera_region: Region
    marker_region: Region
    reference_marker: Region
    reference_seconds: float = Field(ge=0, allow_inf_nan=False)
    marker_gate_x: int
    marker_score: float = Field(gt=0, le=1)
    capture_marker_score: float = Field(gt=0, le=1)
    minimum_advance: float = Field(gt=0)
    minimum_first_advance: float = Field(gt=0)
    minimum_startup_advance: float = Field(gt=0)
    quiet_seconds: float = Field(gt=0)
    continuous_seconds: float = Field(gt=0)
    restart_seconds: float = Field(gt=0)
    count_offsets: Region
    recheck_count_offsets: Region | None = None
    use_upright_crop: bool = False
    minimum_peak_confidence: float = Field(default=0.30, ge=0, le=1)

    @model_validator(mode="after")
    def check_regions(self) -> "SplitCalibration":
        for left, top, right, bottom in (
            self.motion_region,
            self.camera_region,
            self.marker_region,
            self.reference_marker,
        ):
            if not (0 <= left < right <= self.width and 0 <= top < bottom <= self.height):
                raise ValueError("보정 영역이 영상 크기를 벗어났습니다.")
        if not self.marker_region[0] < self.marker_gate_x < self.marker_region[2]:
            raise ValueError("배출선이 표식 탐색 영역을 벗어났습니다.")
        if self.capture_marker_score > self.marker_score:
            raise ValueError("프레임 선택 표식 점수는 배출 확인 점수 이하여야 합니다.")
        if not self.minimum_startup_advance <= self.minimum_advance <= self.minimum_first_advance:
            raise ValueError("표식 진입, 일반 배출, 첫 배출 순으로 최소 이동량을 설정해야 합니다.")
        if not self.quiet_seconds < self.continuous_seconds < self.restart_seconds:
            raise ValueError("정지, 연속 배출, 재시작 시간 순으로 설정해야 합니다.")
        for offsets in (self.count_offsets, self.recheck_count_offsets):
            if offsets is not None:
                left, top, right, bottom = offsets
                if left >= right or top >= bottom:
                    raise ValueError("알약 영역의 꼭짓점 순서가 올바르지 않습니다.")
        return self


@dataclass(frozen=True)
class Marker:
    x: float
    y: float
    score: float


@dataclass(frozen=True)
class Observation:
    seconds: float
    advance: float = 0.0
    markers: tuple[Marker, ...] = ()
    camera_unstable: bool = False


@dataclass(frozen=True)
class MarkerCrossing:
    entered: float
    last_before: float
    crossed: float


@dataclass(frozen=True)
class PouchCandidate:
    start: float
    end: float
    frame: float
    method: str


@dataclass(frozen=True)
class ReviewRange:
    start: float
    end: float
    reason: str


@dataclass(frozen=True)
class SplitResult:
    width: int
    height: int
    rotation: int
    observations: list[Observation]
    pouches: list[PouchCandidate]
    review_ranges: list[ReviewRange]


def find_crossings(
    observations: Sequence[Observation], gate: int, minimum_score: float
) -> list[MarkerCrossing]:
    track: tuple[float, Marker] | None = None
    entered = 0.0
    crossings = []
    for observation in observations:
        markers = [point for point in observation.markers if point.score >= minimum_score]
        if track is not None:
            seen_at, previous = track
            if observation.seconds - seen_at <= 0.25:
                continuing = [
                    point
                    for point in markers
                    if -3 <= point.x - previous.x <= 65 and abs(point.y - previous.y) <= 23
                ]
                if continuing:
                    point = min(continuing, key=lambda point: abs(point.y - previous.y))
                    if previous.x < gate <= point.x:
                        crossings.append(MarkerCrossing(entered, seen_at, observation.seconds))
                        track = None
                    else:
                        track = observation.seconds, point
                    continue
                if not markers:
                    continue
        entering = [point for point in markers if gate - 40 <= point.x <= gate - 8]
        track = (
            (observation.seconds, max(entering, key=lambda point: point.score))
            if entering
            else None
        )
        entered = observation.seconds
    return crossings


def separate_pouches(
    observations: Sequence[Observation], calibration: SplitCalibration
) -> tuple[list[PouchCandidate], list[ReviewRange]]:
    candidates = []
    unresolved = []
    first_motion = last_motion = None
    advance = 0.0
    for index, observation in enumerate(observations):
        if observation.advance > 0:
            if first_motion is None:
                first_motion = index
            last_motion = index
            advance += observation.advance
        if first_motion is None or last_motion is None:
            continue

        start = observations[first_motion].seconds
        end = observations[last_motion].seconds
        finished = observation.seconds - end >= calibration.quiet_seconds
        if not finished and index != len(observations) - 1:
            continue

        restarting = not candidates or start - candidates[-1].end >= calibration.restart_seconds
        minimum = calibration.minimum_first_advance if restarting else calibration.minimum_advance
        if end - start >= calibration.continuous_seconds:
            crossings = find_crossings(
                observations[max(0, first_motion - 3) : last_motion + 1],
                calibration.marker_gate_x,
                calibration.marker_score,
            )
            boundary = start
            for crossing in crossings:
                if crossing.crossed < start:
                    continue
                # A pouch already recorded during the preceding burst can still cross this gate.
                if restarting or crossing.entered >= start:
                    frame = max(boundary, crossing.last_before)
                    candidates.append(
                        PouchCandidate(boundary, crossing.crossed, frame, "marker_crossing")
                    )
                boundary = crossing.crossed
            unresolved.append(ReviewRange(start, end, "continuous_feed"))
        elif not finished:
            unresolved.append(ReviewRange(start, observation.seconds, "unclosed_feed"))
        elif advance >= minimum:
            frame = observations[last_motion + 1].seconds
            candidates.append(PouchCandidate(start, end, frame, "feed"))
        elif restarting and advance >= calibration.minimum_startup_advance:
            before = observations[max(0, first_motion - 4) : first_motion]
            after = observations[last_motion + 1 : index + 1]
            had_marker = any(
                marker.x < calibration.marker_gate_x and marker.score >= calibration.marker_score
                for sample in before
                for marker in sample.markers
            )
            visible = [
                sample
                for sample in after
                if any(
                    marker.x < calibration.marker_gate_x
                    and marker.score >= calibration.marker_score
                    for marker in sample.markers
                )
            ]
            if not had_marker and len(visible) >= 2:
                candidates.append(PouchCandidate(start, end, visible[0].seconds, "marker_entry"))
        first_motion = last_motion = None
        advance = 0.0
    return candidates, unresolved


def crop_region(image: "np.ndarray", region: Region) -> "np.ndarray":
    left, top, right, bottom = region
    return image[top:bottom, left:right]


def video_frames(
    video_path: Path, calibration: SplitCalibration
) -> Iterator[tuple[float, "np.ndarray", int, int, int]]:
    import av
    import cv2

    interval = 1 / calibration.sample_fps
    with av.open(str(video_path)) as video:
        stream = next(iter(video.streams.video), None)
        if stream is None:
            raise ValueError("영상 트랙을 찾을 수 없습니다.")
        stream.thread_type = "AUTO"
        target = interval / 2
        first_time = None
        profile = None
        rotations = {
            90: cv2.ROTATE_90_COUNTERCLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_CLOCKWISE,
        }
        for frame in video.decode(stream):
            if frame.time is None:
                continue
            if first_time is None:
                first_time = frame.time
            seconds = frame.time - first_time
            if seconds + 1e-6 < target:
                continue
            while target <= seconds + 1e-6:
                target += interval

            rotation = frame.rotation % 360
            current_profile = (frame.width, frame.height, rotation)
            if rotation not in (0, 90, 180, 270):
                raise ValueError("90도 단위로 회전한 영상을 지원합니다.")
            if profile is not None and profile != current_profile:
                raise ValueError("영상 도중 프레임 크기나 방향이 변경됐습니다.")
            profile = current_profile
            width, height = calibration.width, calibration.height
            if rotation in (90, 270):
                width, height = height, width
            gray = frame.reformat(width=width, height=height, format="gray").to_ndarray()
            if rotation:
                gray = cv2.rotate(gray, rotations[rotation])
            yield seconds, gray, *profile


def marker_detector(reference: "np.ndarray", calibration: SplitCalibration):
    import cv2
    import numpy as np

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))

    def highlight(gray: np.ndarray) -> np.ndarray:
        contrast = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel).astype(np.float32)
        return contrast - cv2.blur(contrast, (1, 17))

    template = crop_region(highlight(reference), calibration.reference_marker)
    if np.std(template) < 1:
        raise ValueError("보정 표식의 명암 차이가 부족합니다.")

    left, top, right, bottom = calibration.marker_region
    templates = []
    for scale_x in (0.65, 0.8, 1.0, 1.25):
        for scale_y in (0.65, 0.8, 1.0, 1.2, 1.4):
            height = max(1, round(template.shape[0] * scale_y))
            width = max(1, round(template.shape[1] * scale_x))
            if height <= bottom - top and width <= right - left:
                templates.append(cv2.resize(template, (width, height)))
    if not templates:
        raise ValueError("보정 표식이 탐색 영역보다 큽니다.")

    def locate(gray: np.ndarray) -> tuple[Marker, ...]:
        region = crop_region(highlight(gray), calibration.marker_region)
        matches = []
        for template in templates:
            scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED)
            height, width = template.shape
            for _ in range(2):
                _, score, _, (x, y) = cv2.minMaxLoc(scores)
                if score < calibration.capture_marker_score:
                    break
                matches.append(Marker(left + x + width / 2, top + y + height / 2, score))
                scores[max(0, y - 16) : y + 17, max(0, x - 12) : x + 13] = -1

        markers = []
        for mark in sorted(matches, key=lambda mark: mark.score, reverse=True):
            if all(
                abs(mark.x - existing.x) > 12 or abs(mark.y - existing.y) > 16
                for existing in markers
            ):
                markers.append(mark)
        return tuple(markers)

    return locate


def split_video(video: Path, calibration: SplitCalibration) -> SplitResult:
    import cv2
    import numpy as np

    frames = video_frames(video, calibration)
    try:
        reference = next(
            (gray for seconds, gray, *_ in frames if seconds >= calibration.reference_seconds),
            None,
        )
    finally:
        frames.close()
    if reference is None:
        raise ValueError("보정 표식에 해당하는 영상 프레임을 찾을 수 없습니다.")

    locate = marker_detector(reference, calibration)
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    flow.setFinestScale(0)
    observations = []
    unstable_ranges = []
    unstable_since = None
    previous = None
    for seconds, gray, *_profile in video_frames(video, calibration):
        advance = 0.0
        unstable = False
        if previous is not None:
            vectors = flow.calc(previous, gray, None)
            camera = np.median(crop_region(vectors, calibration.camera_region), axis=(0, 1))
            unstable = np.linalg.norm(camera) > 9
            if not unstable:
                corrected = crop_region(vectors, calibration.motion_region) - camera
                forward, vertical = corrected[:, :, 0], corrected[:, :, 1]
                moving = (forward > 3) & (np.abs(vertical) < forward * 0.95)
                if np.mean(moving) >= 0.32:
                    advance = max(0.0, float(np.quantile(forward, 0.8)))
                if unstable_since is not None:
                    unstable_ranges.append(ReviewRange(unstable_since, seconds, "camera_motion"))
                    unstable_since = None
            elif unstable_since is None:
                unstable_since = observations[-1].seconds
        observations.append(Observation(seconds, advance, locate(gray), bool(unstable)))
        previous = gray

    if not observations:
        raise ValueError("처리할 영상 프레임을 찾을 수 없습니다.")
    if unstable_since is not None:
        unstable_ranges.append(
            ReviewRange(unstable_since, observations[-1].seconds, "camera_motion")
        )
    candidates, unresolved = separate_pouches(observations, calibration)
    review = sorted(unresolved + unstable_ranges, key=lambda item: item.start)
    return SplitResult(*_profile, observations, candidates, review)
