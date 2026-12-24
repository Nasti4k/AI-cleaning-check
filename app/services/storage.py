"""Сохранение и выдача фото: локальный volume или Yandex Object Storage (S3)."""

import uuid
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from app.config import get_settings

register_heif_opener()

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_SIDE = 1600
THUMB_SIDE = 400
JPEG_QUALITY = 82
THUMB_QUALITY = 80


class StorageError(ValueError):
    """Файл не прошёл проверку или не найден в хранилище."""


@dataclass(frozen=True)
class SavedImage:
    storage_key: str
    thumb_key: str
    mime: str
    size: int
    width: int
    height: int


def _process_image(data: bytes) -> tuple[bytes, bytes, int, int]:
    if not data:
        raise StorageError("Файл пустой.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise StorageError("Фото больше 15 МБ — выберите другое или сожмите.")
    try:
        with Image.open(BytesIO(data)) as probe:
            probe.verify()
        with Image.open(BytesIO(data)) as image:
            image = ImageOps.exif_transpose(image)
            if image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            width, height = image.size
            main = BytesIO()
            image.save(main, format="JPEG", quality=JPEG_QUALITY, optimize=True)

            thumb_image = image.copy()
            thumb_image.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
            thumb = BytesIO()
            thumb_image.save(thumb, format="JPEG", quality=THUMB_QUALITY, optimize=True)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise StorageError("Не удалось открыть изображение.") from exc
    return main.getvalue(), thumb.getvalue(), width, height


def _s3_client():
    import boto3

    settings = get_settings()
    if not settings.s3_bucket or not settings.s3_access_key_id or not settings.s3_secret_access_key:
        raise StorageError("Object Storage не настроен.")
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        region_name="ru-central1",
    )


def put_file(key: str, data: bytes, content_type: str = "image/jpeg") -> None:
    settings = get_settings()
    if settings.storage_backend == "s3":
        try:
            _s3_client().put_object(
                Bucket=settings.s3_bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        except Exception as exc:  # boto3/botocore errors
            raise StorageError("Не удалось сохранить фото в хранилище.") from exc
        return
    path = Path(settings.upload_dir) / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def get_file(key: str) -> bytes:
    settings = get_settings()
    if settings.storage_backend == "s3":
        try:
            response = _s3_client().get_object(Bucket=settings.s3_bucket, Key=key)
            return response["Body"].read()
        except Exception as exc:
            raise StorageError("Фото не найдено.") from exc
    path = Path(settings.upload_dir) / key
    try:
        return path.read_bytes()
    except OSError as exc:
        raise StorageError("Фото не найдено.") from exc


def delete_file(key: str) -> None:
    """Удаляет файл из хранилища; ошибки удаления не прерывают операцию."""
    settings = get_settings()
    if settings.storage_backend == "s3":
        try:
            _s3_client().delete_object(Bucket=settings.s3_bucket, Key=key)
        except Exception:  # boto3/botocore errors
            return
        return
    path = Path(settings.upload_dir) / key
    try:
        path.unlink()
    except OSError:
        return


def save_image(data: bytes, workspace_id: uuid.UUID) -> SavedImage:
    main, thumb, width, height = _process_image(data)
    base = f"{workspace_id}/{uuid.uuid4().hex}"
    storage_key = f"{base}.jpg"
    thumb_key = f"{base}_thumb.jpg"
    put_file(storage_key, main)
    put_file(thumb_key, thumb)
    return SavedImage(
        storage_key=storage_key,
        thumb_key=thumb_key,
        mime="image/jpeg",
        size=len(main),
        width=width,
        height=height,
    )
