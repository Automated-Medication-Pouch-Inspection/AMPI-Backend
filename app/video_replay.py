import argparse
import base64
import json
import math
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field


class InferenceConfigurationError(RuntimeError):
    pass


class LowConfidenceError(RuntimeError):
    pass


class PouchSample(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]+$")
    at_seconds: float = Field(ge=0, allow_inf_nan=False)
    crop: tuple[int, int, int, int]
    visible_count: int | None = Field(ge=0)
    clockwise_rotation: Literal[0, 90, 180, 270] = 0


class ReplayManifest(BaseModel):
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    samples: list[PouchSample] = Field(min_length=1)

    def ordered_samples(self) -> list[PouchSample]:
        if len({sample.id for sample in self.samples}) != len(self.samples):
            raise ValueError("샘플 ID가 중복되었습니다.")
        for sample in self.samples:
            left, top, right, bottom = sample.crop
            if not (0 <= left < right <= self.width and 0 <= top < bottom <= self.height):
                raise ValueError(f"{sample.id}: 영상 크기를 벗어난 자르기 영역입니다.")
        return sorted(self.samples, key=lambda sample: sample.at_seconds)


def extract_samples(
    video_path: Path,
    manifest: ReplayManifest,
    output: Path,
    pad_size: int = 0,
    *,
    fit_pad: bool = False,
) -> Iterator[tuple[PouchSample, Path, float]]:
    import av
    from PIL import Image

    rotations = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    pending = iter(manifest.ordered_samples())
    sample = next(pending)
    with av.open(str(video_path)) as video:
        track = next(iter(video.streams.video), None)
        if track is None:
            raise ValueError("영상 트랙을 찾을 수 없습니다.")
        if (track.width, track.height) != (manifest.width, manifest.height):
            raise ValueError("영상 크기가 샘플 설정과 다릅니다.")
        track.thread_type = "AUTO"
        previous = None
        first_time = None
        for frame in video.decode(track):
            if frame.time is None:
                continue
            if first_time is None:
                first_time = frame.time
            current_time = frame.time - first_time
            while sample.at_seconds <= current_time:
                selected_frame, selected_time = frame, current_time
                if previous is not None:
                    earlier_frame, earlier_time = previous
                    if sample.at_seconds - earlier_time <= current_time - sample.at_seconds:
                        selected_frame, selected_time = earlier_frame, earlier_time
                crop_path = output / f"{sample.id}.jpg"
                crop = selected_frame.to_image().crop(sample.crop)
                if sample.clockwise_rotation:
                    crop = crop.transpose(rotations[sample.clockwise_rotation])
                if pad_size:
                    if fit_pad:
                        crop.thumbnail((pad_size, pad_size), Image.Resampling.LANCZOS)
                    if pad_size < max(crop.size):
                        raise ValueError(f"{sample.id}: 패딩 크기가 자르기 영역보다 작습니다.")
                    canvas = Image.new("RGB", (pad_size, pad_size), (135, 135, 135))
                    canvas.paste(
                        crop, ((pad_size - crop.width) // 2, (pad_size - crop.height) // 2)
                    )
                    crop = canvas
                crop.save(crop_path, quality=93)
                yield sample, crop_path, selected_time
                sample = next(pending, None)
                if sample is None:
                    return
            previous = frame, current_time
    raise ValueError(f"{sample.id}: 영상에서 지정한 시각의 프레임을 찾을 수 없습니다.")


def select_pills(
    predictions: list[dict],
    minimum_box_area: int = 0,
    *,
    deduplicate: bool = False,
) -> list[dict]:
    pills = [item for item in predictions if item["class"].casefold() == "pills"]
    if minimum_box_area or deduplicate:
        for pill in pills:
            if any(
                not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0
                for size in (pill.get("width"), pill.get("height"))
            ):
                raise RuntimeError("검출 결과의 바운딩 박스 크기가 올바르지 않습니다.")
        pills = [pill for pill in pills if pill["width"] * pill["height"] >= minimum_box_area]
    if not deduplicate:
        return pills

    for pill in pills:
        if any(
            not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in (pill.get("x"), pill.get("y"), pill.get("confidence"))
        ):
            raise RuntimeError("검출 결과의 바운딩 박스 위치 또는 신뢰도가 올바르지 않습니다.")
    selected = []
    for pill in sorted(pills, key=lambda item: item["confidence"], reverse=True):
        if not any(duplicate_boxes(pill, kept) for kept in selected):
            selected.append(pill)
    return selected


def duplicate_boxes(first: dict, second: dict) -> bool:
    def overlap(axis: str, size: str) -> float:
        right = min(first[axis] + first[size] / 2, second[axis] + second[size] / 2)
        left = max(first[axis] - first[size] / 2, second[axis] - second[size] / 2)
        return max(0, right - left)

    intersection = overlap("x", "width") * overlap("y", "height")
    first_area = first["width"] * first["height"]
    second_area = second["width"] * second["height"]
    union = first_area + second_area - intersection
    width = max(first["width"], second["width"])
    height = max(first["height"], second["height"])
    near_same_center = (
        abs(first["x"] - second["x"]) <= 0.18 * width
        and abs(first["y"] - second["y"]) <= 0.18 * height
    )
    return intersection / union >= 0.47 or (
        near_same_center and intersection / min(first_area, second_area) >= 0.84
    )


def count_pills(
    predictions: list[dict],
    minimum_box_area: int = 0,
    *,
    deduplicate: bool = False,
    minimum_peak_confidence: float = 0.0,
) -> int:
    pills = select_pills(predictions, minimum_box_area, deduplicate=deduplicate)
    if (
        minimum_peak_confidence
        and pills
        and all(item["confidence"] < minimum_peak_confidence for item in pills)
    ):
        raise LowConfidenceError("이 프레임에서 검출한 알약의 신뢰도가 낮습니다.")
    return len(pills)


def infer_count(
    image: Path,
    model_id: str,
    key: str,
    confidence: int,
    minimum_box_area: int = 0,
    *,
    deduplicate: bool = False,
    minimum_peak_confidence: float = 0.0,
) -> int:
    query = urlencode({"api_key": key, "confidence": confidence})
    request = Request(
        f"https://serverless.roboflow.com/{model_id}?{query}",
        data=base64.b64encode(image.read_bytes()),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            payload = json.load(response)
    except HTTPError as error:
        if error.code in (401, 403, 404):
            raise InferenceConfigurationError(
                f"Roboflow 인증 또는 모델 설정을 확인하세요 (HTTP {error.code})."
            ) from None
        raise RuntimeError(f"Roboflow 추론 요청이 실패했습니다(HTTP {error.code}).") from None
    except (URLError, TimeoutError):
        raise RuntimeError("Roboflow 추론 서비스에 연결하지 못했습니다.") from None

    predictions = payload.get("predictions") if isinstance(payload, dict) else None
    if not isinstance(predictions, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("class"), str) for item in predictions
    ):
        raise RuntimeError("Roboflow 응답에 검출 결과가 없습니다.")
    return count_pills(
        predictions,
        minimum_box_area,
        deduplicate=deduplicate,
        minimum_peak_confidence=minimum_peak_confidence,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="약포지 영상의 샘플을 추출하고 알약 개수를 검증합니다."
    )
    parser.add_argument("video", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--infer", action="store_true", help="추출한 영역을 Roboflow에 전송합니다.")
    parser.add_argument("--model-id", default="pill-counter-v7/6")
    parser.add_argument(
        "--pad-size", type=int, default=0, help="정사각형 배경을 추가할 경우 한 변의 픽셀 수"
    )
    parser.add_argument(
        "--min-box-area", type=int, default=0, help="검출 박스의 최소 면적(픽셀 제곱)"
    )
    parser.add_argument(
        "--confidence", type=int, default=40, choices=range(1, 101), metavar="1~100"
    )
    args = parser.parse_args()

    key = os.environ.get("ROBOFLOW_API_KEY", "").strip()
    if args.infer and not key:
        parser.error("--infer를 사용하려면 ROBOFLOW_API_KEY를 환경 변수에 설정하세요.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+", args.model_id):
        parser.error("모델 ID는 프로젝트/버전 또는 워크스페이스/모델 형식이어야 합니다.")
    if args.pad_size < 0:
        parser.error("패딩 크기는 0 이상이어야 합니다.")
    if args.min_box_area < 0:
        parser.error("검출 박스의 최소 면적은 0 이상이어야 합니다.")

    try:
        manifest = ReplayManifest.model_validate_json(args.manifest.read_text(encoding="utf-8"))
        args.output.mkdir(parents=True, exist_ok=True)
        results = []
        for sample, crop, timestamp in extract_samples(
            args.video, manifest, args.output, args.pad_size
        ):
            count = (
                infer_count(crop, args.model_id, key, args.confidence, args.min_box_area)
                if args.infer
                else None
            )
            results.append(
                {
                    "id": sample.id,
                    "timestamp": round(timestamp, 3),
                    "image": crop.name,
                    "visible_count": sample.visible_count,
                    "detected_count": count,
                    "matches": (
                        count == sample.visible_count
                        if args.infer and sample.visible_count is not None
                        else None
                    ),
                }
            )
        report = {
            "model_id": args.model_id if args.infer else None,
            "confidence": args.confidence if args.infer else None,
            "pad_size": args.pad_size,
            "min_box_area": args.min_box_area if args.infer else None,
            "samples": results,
        }
        (args.output / "results.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
    except ImportError:
        print("영상 의존성을 설치하세요: python -m pip install -e '.[video]'", file=sys.stderr)
        return 2
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2

    if not args.infer:
        print(f"검수용 이미지 {len(results)}장 추출 완료")
        return 0
    matches = sum(result["matches"] is True for result in results)
    labeled = sum(result["matches"] is not None for result in results)
    print(f"검출 수량과 기준 수량 일치: {matches}/{labeled}")
    return 0 if matches == labeled else 1


if __name__ == "__main__":
    sys.exit(main())
