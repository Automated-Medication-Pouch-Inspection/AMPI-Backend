import argparse
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.video_replay import (
    InferenceConfigurationError,
    LowConfidenceError,
    PouchSample,
    ReplayManifest,
    extract_samples,
    infer_count,
)

PILL_COUNTER_MODEL = "fireworkss-workspace/pill-counter-v7-10-rfdetr-seg-2xlarge-t1"


class CountFrame(BaseModel):
    at_seconds: float = Field(ge=0, allow_inf_nan=False)
    crop: tuple[int, int, int, int]
    clockwise_rotation: Literal[0, 90, 180, 270] = 0


class CountPouch(BaseModel):
    number: int = Field(gt=0)
    visible_count: int | None = Field(default=None, ge=0)
    frames: list[CountFrame] = Field(min_length=2)


class CountManifest(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    pouches: list[CountPouch] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_pouches(self) -> "CountManifest":
        numbers = [pouch.number for pouch in self.pouches]
        if numbers != sorted(set(numbers)):
            raise ValueError("포지 순번은 중복 없이 배출 순서대로 입력해야 합니다.")
        last_time = -1.0
        for pouch in self.pouches:
            times = sorted({frame.at_seconds for frame in pouch.frames})
            if len(times) != len(pouch.frames) or times[0] <= last_time:
                raise ValueError(f"{pouch.number}번 포지의 프레임 시각이 중복되거나 겹칩니다.")
            last_time = times[-1]
        return self


@dataclass(frozen=True)
class CountedFrame:
    timestamp: float
    image: str
    detected_count: int | None = None
    error: str | None = None
    low_confidence: bool = False


def count_pouch(frames: list[CountedFrame], *, infer: bool) -> tuple[int | None, str]:
    if not infer:
        return None, "prepared"
    if any(frame.low_confidence for frame in frames):
        return None, "low_confidence"
    if any(frame.error is not None for frame in frames):
        return None, "inference_error"
    if len({frame.timestamp for frame in frames}) < 2:
        return None, "insufficient_frames"
    counts = {frame.detected_count for frame in frames}
    if None in counts:
        return None, "inference_error"
    if len(counts) != 1:
        return None, "frame_disagreement"
    return counts.pop(), "counted"


def replay_counts(
    video: Path,
    manifest: CountManifest,
    output: Path,
    infer: Callable[[Path], int] | None = None,
    pad_size: int = 384,
) -> dict:
    frames_by_pouch: dict[int, list[CountedFrame]] = {
        pouch.number: [] for pouch in manifest.pouches
    }
    samples_by_id: dict[str, int] = {}
    samples = []
    for pouch in manifest.pouches:
        for index, frame in enumerate(pouch.frames, start=1):
            sample_id = f"pouch-{pouch.number:02d}-{index}"
            samples_by_id[sample_id] = pouch.number
            samples.append(PouchSample(id=sample_id, visible_count=None, **frame.model_dump()))

    replay = ReplayManifest(width=manifest.width, height=manifest.height, samples=samples)
    output.mkdir(parents=True, exist_ok=True)
    for frame, crop, timestamp in extract_samples(video, replay, output, pad_size, fit_pad=True):
        count = error = None
        low_confidence = False
        if infer is not None:
            try:
                count = infer(crop)
            except InferenceConfigurationError:
                raise
            except LowConfidenceError as exc:
                error = str(exc)
                low_confidence = True
            except RuntimeError as exc:
                error = str(exc)
        frames_by_pouch[samples_by_id[frame.id]].append(
            CountedFrame(timestamp, crop.name, count, error, low_confidence)
        )

    results = []
    for pouch in manifest.pouches:
        frames = frames_by_pouch[pouch.number]
        count, status = count_pouch(frames, infer=infer is not None)
        matches = count == pouch.visible_count if None not in (count, pouch.visible_count) else None
        results.append(
            {
                "pouch_number": pouch.number,
                "status": status,
                "visible_count": pouch.visible_count,
                "detected_count": count,
                "matches": matches,
                "frames": [asdict(frame) for frame in frames],
            }
        )

    return {
        "pouch_count": len(results),
        "counts": dict(
            sorted(
                Counter(
                    row["detected_count"] for row in results if row["status"] == "counted"
                ).items()
            )
        ),
        "review_count": sum(row["status"] not in ("counted", "prepared") for row in results),
        "reference_matches": sum(row["matches"] is True for row in results),
        "reference_mismatches": sum(row["matches"] is False for row in results),
        "pouches": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="영상에서 약포지별 알약 검출 결과를 비교합니다.")
    parser.add_argument("video", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--infer", action="store_true")
    parser.add_argument("--model-id", default=PILL_COUNTER_MODEL)
    parser.add_argument(
        "--confidence", type=int, choices=range(1, 101), default=16, metavar="1~100"
    )
    parser.add_argument("--min-box-area", type=int, default=1100)
    parser.add_argument("--pad-size", type=int, default=384)
    args = parser.parse_args()

    key = os.environ.get("ROBOFLOW_API_KEY", "").strip()
    if args.infer and not key:
        parser.error("--infer를 사용하려면 ROBOFLOW_API_KEY를 환경 변수에 설정하세요.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+", args.model_id):
        parser.error("모델 ID는 프로젝트/버전 또는 워크스페이스/모델 형식이어야 합니다.")
    if args.min_box_area < 0 or args.pad_size < 0:
        parser.error("최소 박스 면적과 패딩 크기는 0 이상이어야 합니다.")

    def infer_frame(path: Path) -> int:
        return infer_count(
            path, args.model_id, key, args.confidence, args.min_box_area, deduplicate=True
        )

    try:
        manifest = CountManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
        report = replay_counts(
            args.video, manifest, args.output, infer_frame if args.infer else None, args.pad_size
        )
        report["inference"] = (
            {
                "model_id": args.model_id,
                "confidence": args.confidence,
                "min_box_area": args.min_box_area,
                "pad_size": args.pad_size,
                "deduplicate": True,
            }
            if args.infer
            else None
        )
        (args.output / "results.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f"포지 {report['pouch_count']}개, 재확인 {report['review_count']}개")
    return int(report["review_count"] > 0 or report["reference_mismatches"] > 0)


if __name__ == "__main__":
    sys.exit(main())
