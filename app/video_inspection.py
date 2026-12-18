import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.pouch_count_replay import (
    PILL_COUNTER_MODEL,
    CountFrame,
    CountManifest,
    CountPouch,
    replay_counts,
)
from app.pouch_split import (
    Observation,
    PouchCandidate,
    Region,
    ReviewRange,
    SplitCalibration,
    SplitResult,
    split_video,
)
from app.schemas.inspection import ReceivePouchRequest
from app.video_replay import infer_count


class VideoPouch(ReceivePouchRequest):
    frame_seconds: float = Field(ge=0, allow_inf_nan=False)
    status: str
    frame_counts: list[int | None] = Field(default_factory=list)
    recheck_frame_seconds: list[float] = Field(default_factory=list)
    recheck_frame_counts: list[int | None] = Field(default_factory=list)


class InspectionReplay(BaseModel):
    pharmacy_id: UUID
    session_id: UUID
    pouches: list[VideoPouch] = Field(min_length=1)
    review_ranges: list[ReviewRange]
    prepared_only: bool = False

    @model_validator(mode="after")
    def check_sequences(self) -> "InspectionReplay":
        numbers = [pouch.sequence_number for pouch in self.pouches]
        if numbers != sorted(set(numbers)):
            raise ValueError("포지 순번은 중복 없이 배출 순서대로 입력해야 합니다.")
        return self


def raw_region(region: Region, split: SplitResult, calibration: SplitCalibration) -> Region:
    clockwise = -split.rotation % 360
    width, height = split.width, split.height
    display_width, display_height = (height, width) if clockwise in (90, 270) else (width, height)
    left, top, right, bottom = region
    left, right = (round(x * display_width / calibration.width) for x in (left, right))
    top, bottom = (round(y * display_height / calibration.height) for y in (top, bottom))
    if clockwise == 90:
        return top, height - right, bottom, height - left
    if clockwise == 180:
        return width - right, height - bottom, width - left, height - top
    if clockwise == 270:
        return width - bottom, left, width - top, right
    return left, top, right, bottom


def count_frames(
    split: SplitResult,
    calibration: SplitCalibration,
    pouch: PouchCandidate,
    next_start: float,
) -> list[CountFrame]:
    crossing = pouch.method == "marker_crossing"
    if crossing:
        start = max(pouch.start, pouch.frame - 0.21)
        stop = min(pouch.end + 1e-6, next_start + 1e-6)
    else:
        start, stop = pouch.frame - 1e-6, min(pouch.frame + 0.65, next_start)
    frames = []
    for sample in split.observations:
        if not start < sample.seconds < stop or sample.camera_unstable:
            continue
        if not crossing and sample.advance > 0:
            break
        frame = marked_frame(
            split,
            calibration,
            sample,
            calibration.count_offsets,
            crossing,
            calibration.use_upright_crop,
        )
        if frame is not None:
            frames.append(frame)
            if len(frames) == 2:
                break
    return frames


def marked_frame(
    split: SplitResult,
    calibration: SplitCalibration,
    sample: Observation,
    offsets: Region,
    crossing: bool,
    upright: bool,
) -> CountFrame | None:
    anchor = max(
        (
            mark
            for mark in sample.markers
            if mark.x < calibration.marker_gate_x + (14 if crossing else 27)
        ),
        key=lambda mark: mark.score,
        default=None,
    )
    if anchor is None:
        return None
    x, y = round(anchor.x), round(anchor.y)
    left, top, right, bottom = offsets
    region = (x + left, y + top, x + right, y + bottom)
    if not (
        0 <= region[0] < region[2] <= calibration.width
        and 0 <= region[1] < region[3] <= calibration.height
    ):
        return None
    return CountFrame(
        at_seconds=sample.seconds,
        crop=raw_region(region, split, calibration),
        clockwise_rotation=-split.rotation % 360 if upright else 0,
    )


def recheck_frames(
    split: SplitResult,
    calibration: SplitCalibration,
    pouch: PouchCandidate,
    next_start: float,
) -> list[CountFrame]:
    offsets = calibration.recheck_count_offsets
    if offsets is None or pouch.method == "marker_crossing":
        return []

    candidates = []
    for sample in split.observations:
        if sample.seconds < pouch.frame:
            continue
        if sample.seconds >= min(pouch.frame + 0.82, next_start):
            break
        if sample.camera_unstable or sample.advance > 0:
            break
        if sample.seconds >= pouch.frame + 0.17:
            frame = marked_frame(split, calibration, sample, offsets, False, True)
            if frame is not None:
                candidates.append(frame)

    # Let the film settle and recheck with two distinct exposures of the same pouch.
    chosen = []
    for offset in (0.34, 0.61):
        early = chosen[-1].at_seconds + 0.18 if chosen else pouch.frame
        frame = min(
            (frame for frame in candidates if frame.at_seconds > early),
            key=lambda frame: abs(frame.at_seconds - pouch.frame - offset),
            default=None,
        )
        if frame is None:
            return []
        chosen.append(frame)
    return chosen


def record_recheck(pouch: VideoPouch, count: int | None, frames: list[dict]) -> None:
    pouch.recheck_frame_seconds = [round(frame["timestamp"], 3) for frame in frames]
    pouch.recheck_frame_counts = [frame["detected_count"] for frame in frames]
    first_counts = {value for value in pouch.frame_counts if value}
    if count is None or pouch.detected_count is not None:
        return
    if first_counts and count not in first_counts:
        return
    if count == 0 and 0 not in pouch.frame_counts:
        return
    pouch.detected_count = count
    pouch.status = "counted_after_recheck"


def inspect_video(
    video: Path,
    calibration: SplitCalibration,
    output: Path,
    infer: Callable[[Path], int] | None,
    pharmacy_id: UUID,
    session_id: UUID,
    first_sequence: int = 1,
) -> InspectionReplay:
    import cv2

    cv2.setNumThreads(1)
    split = split_video(video, calibration)
    if not split.pouches:
        raise ValueError("영상에서 배출 포지를 찾을 수 없습니다.")
    records = {}
    readable = []
    moving_captures = set()
    motion_by_time = {sample.seconds: sample.advance for sample in split.observations}
    for index, pouch in enumerate(split.pouches):
        number = first_sequence + index
        next_start = (
            split.pouches[index + 1].start if index + 1 < len(split.pouches) else float("inf")
        )
        frames = count_frames(split, calibration, pouch, next_start)
        records[number] = VideoPouch(
            sequence_number=number,
            detected_count=None,
            frame_seconds=round(pouch.frame, 3),
            status="insufficient_frames",
        )
        if len(frames) >= 2:
            readable.append(CountPouch(number=number, frames=frames))
            if pouch.method == "marker_crossing" and all(
                motion_by_time[frame.at_seconds] > 0 for frame in frames
            ):
                moving_captures.add(number)

    if readable:
        manifest = CountManifest(width=split.width, height=split.height, pouches=readable)
        for result in replay_counts(video, manifest, output, infer)["pouches"]:
            record = records[result["pouch_number"]]
            record.status = result["status"]
            record.detected_count = result["detected_count"]
            record.frame_counts = [frame["detected_count"] for frame in result["frames"]]
            if record.sequence_number in moving_captures and record.status == "counted":
                record.status = "moving_frames"
                record.detected_count = None

    rechecks = []
    for index, pouch in enumerate(split.pouches):
        number = first_sequence + index
        record = records[number]
        if infer is not None and record.status not in (
            "frame_disagreement",
            "low_confidence",
            "insufficient_frames",
        ):
            continue
        next_start = (
            split.pouches[index + 1].start if index + 1 < len(split.pouches) else float("inf")
        )
        frames = recheck_frames(split, calibration, pouch, next_start)
        if frames:
            rechecks.append(CountPouch(number=number, frames=frames))
    if rechecks:
        manifest = CountManifest(width=split.width, height=split.height, pouches=rechecks)
        for result in replay_counts(video, manifest, output / "recheck", infer)["pouches"]:
            record_recheck(
                records[result["pouch_number"]], result["detected_count"], result["frames"]
            )

    return InspectionReplay(
        pharmacy_id=pharmacy_id,
        session_id=session_id,
        pouches=list(records.values()),
        review_ranges=split.review_ranges,
        prepared_only=infer is None,
    )


def submit_counts(report: InspectionReplay, submit: Callable[[str, dict], None]) -> None:
    if report.prepared_only:
        raise ValueError("이미지만 준비한 보고서는 검수 API에 등록할 수 없습니다.")
    path = (
        f"/api/v1/pharmacies/{report.pharmacy_id}/inspection-sessions/{report.session_id}/pouches"
    )
    for pouch in report.pouches:
        try:
            submit(
                path,
                {"sequence_number": pouch.sequence_number, "detected_count": pouch.detected_count},
            )
        except RuntimeError as error:
            raise RuntimeError(f"{pouch.sequence_number}번 포지 저장 중단 - {error}") from None


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_sender(base_url: str, token: str) -> Callable[[str, dict], None]:
    parsed = urlsplit(base_url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parsed.hostname or (
        parsed.scheme != "https" and not (parsed.scheme == "http" and local)
    ):
        raise ValueError("검수 API는 HTTPS 주소 또는 로컬 HTTP 주소를 사용하세요.")
    if (
        parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("API 기본 주소에는 호스트와 포트만 입력하세요.")
    opener = build_opener(RejectRedirect())

    def send(path: str, payload: dict) -> None:
        request = Request(
            base_url.rstrip("/") + path,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with opener.open(request, timeout=15) as response:
                if response.status not in (200, 201):
                    raise RuntimeError(
                        f"검수 API 응답이 올바르지 않습니다 (HTTP {response.status})."
                    )
        except HTTPError as error:
            raise RuntimeError(f"검수 API 요청 실패 (HTTP {error.code}).") from None
        except (URLError, TimeoutError):
            raise RuntimeError("검수 API에 연결하지 못했습니다.") from None

    return send


def save_report(path: Path, report: InspectionReplay) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            file.write(report.model_dump_json(indent=2) + "\n")
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="영상의 약포지를 분리하고 검수 API에 등록합니다.")
    parser.add_argument("--api-url")
    parser.add_argument("--report", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("video", type=Path)
    run.add_argument("calibration", type=Path)
    run.add_argument("--pharmacy-id", type=UUID, required=True)
    run.add_argument("--session-id", type=UUID, required=True)
    run.add_argument("--first-sequence", type=int, default=1)
    run.add_argument("--frames", type=Path, required=True)
    run.add_argument(
        "--prepare-only", action="store_true", help="추론 전에 자른 이미지를 확인합니다."
    )
    commands.add_parser("submit", help="기록된 결과를 같은 세션에 다시 전송합니다.")
    args = parser.parse_args()

    try:
        send = None
        if args.api_url:
            token = os.environ.get("AMPI_ACCESS_TOKEN", "").strip()
            if not token:
                raise ValueError("전송하려면 AMPI_ACCESS_TOKEN을 환경 변수에 설정하세요.")
            send = api_sender(args.api_url, token)

        if args.command == "run":
            key = os.environ.get("ROBOFLOW_API_KEY", "").strip()
            if not args.prepare_only and not key:
                raise ValueError("ROBOFLOW_API_KEY를 환경 변수에 설정하세요.")
            if args.prepare_only and send is not None:
                raise ValueError("이미지만 준비하는 실행에서는 --api-url을 사용하지 않습니다.")
            if args.first_sequence < 1:
                raise ValueError("첫 포지 순번은 1 이상이어야 합니다.")
            if args.report.exists():
                raise ValueError(
                    "이미 있는 보고서를 보존합니다. 같은 보고서는 submit으로 보내세요."
                )
            calibration = SplitCalibration.model_validate_json(
                args.calibration.read_text(encoding="utf-8")
            )

            def infer_frame(image: Path) -> int:
                return infer_count(
                    image,
                    PILL_COUNTER_MODEL,
                    key,
                    16,
                    1100,
                    deduplicate=True,
                    minimum_peak_confidence=calibration.minimum_peak_confidence,
                )

            report = inspect_video(
                args.video,
                calibration,
                args.frames,
                None if args.prepare_only else infer_frame,
                args.pharmacy_id,
                args.session_id,
                args.first_sequence,
            )
            save_report(args.report, report)
        else:
            if send is None:
                raise ValueError("submit에는 --api-url이 필요합니다.")
            report = InspectionReplay.model_validate_json(args.report.read_text(encoding="utf-8"))

        if send is not None:
            submit_counts(report, send)
        if report.prepared_only:
            prepared = sum(pouch.status == "prepared" for pouch in report.pouches)
            print(f"{len(report.pouches)}포 분리, {prepared}포 입력 이미지 준비")
        else:
            unreadable = sum(pouch.detected_count is None for pouch in report.pouches)
            print(f"{len(report.pouches)}포, 판독 불가 {unreadable}포")
    except (ImportError, OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
