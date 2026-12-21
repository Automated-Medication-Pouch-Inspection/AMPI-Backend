from base64 import b64decode
from binascii import Error as Base64Error
from io import BytesIO

from fastapi import HTTPException
from PIL import Image

from app.schemas.inspection import MAX_CAMERA_IMAGE_BYTES

MAX_CAMERA_PIXELS = 4_000_000
MAX_STORED_IMAGE_BYTES = 2 * 1024 * 1024


def encode_camera_image(encoded: str) -> bytes:
    try:
        content = b64decode(encoded, validate=True)
    except (Base64Error, ValueError):
        raise HTTPException(status_code=422, detail="invalid_capture_image") from None
    if len(content) > MAX_CAMERA_IMAGE_BYTES:
        raise HTTPException(status_code=422, detail="capture_image_too_large")

    try:
        with Image.open(BytesIO(content), formats=("JPEG", "PNG")) as source:
            if source.width * source.height > MAX_CAMERA_PIXELS:
                raise HTTPException(status_code=422, detail="capture_image_too_large")
            if getattr(source, "n_frames", 1) != 1:
                raise HTTPException(status_code=422, detail="invalid_capture_image")
            with (
                source.convert("RGBA") as rgba,
                Image.new("RGB", source.size) as pixels,
                BytesIO() as output,
            ):
                opaque = rgba.getchannel("A").point([0] * 255 + [255])
                pixels.paste(rgba, mask=opaque)
                pixels.save(output, format="PNG")
                if output.tell() > MAX_STORED_IMAGE_BYTES:
                    raise HTTPException(status_code=422, detail="capture_image_too_large")
                return output.getvalue()
    except Image.DecompressionBombError:
        raise HTTPException(status_code=422, detail="capture_image_too_large") from None
    except (OSError, SyntaxError, ValueError):
        raise HTTPException(status_code=422, detail="invalid_capture_image") from None
