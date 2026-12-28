from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import boto3
import structlog
from botocore.client import Config
from botocore.exceptions import ClientError

from app.platform.config import settings

if TYPE_CHECKING:
    # Stub-only package (boto3-stubs[s3], a dev dependency): never imported at runtime.
    from mypy_boto3_s3 import S3Client

logger = structlog.get_logger()


def get_s3_client() -> S3Client:
    """Return a boto3 S3 client configured for MinIO."""
    return boto3.client(
        "s3",
        endpoint_url=f"{'https' if settings.MINIO_USE_SSL else 'http'}://{settings.MINIO_ENDPOINT}",
        aws_access_key_id=settings.MINIO_ACCESS_KEY,
        aws_secret_access_key=settings.MINIO_SECRET_KEY,
        config=Config(signature_version="s3v4"),
        region_name="us-east-1",
    )


def ensure_bucket_exists() -> None:
    """Create the bucket if it doesn't exist."""
    client = get_s3_client()
    try:
        client.head_bucket(Bucket=settings.MINIO_BUCKET_NAME)
        logger.info("bucket_exists", bucket=settings.MINIO_BUCKET_NAME)
    except ClientError as e:
        error_code = e.response["Error"]["Code"]
        if error_code in ("404", "NoSuchBucket"):
            client.create_bucket(Bucket=settings.MINIO_BUCKET_NAME)
            logger.info("bucket_created", bucket=settings.MINIO_BUCKET_NAME)
        else:
            raise


def upload_file(file_bytes: bytes, object_key: str, content_type: str = "application/pdf") -> str:
    """Upload bytes to object storage. Returns the object key."""
    client = get_s3_client()
    client.put_object(
        Bucket=settings.MINIO_BUCKET_NAME,
        Key=object_key,
        Body=file_bytes,
        ContentType=content_type,
    )
    logger.info("file_uploaded", key=object_key, size=len(file_bytes))
    return object_key


def download_file(object_key: str) -> bytes:
    """Download bytes from object storage."""
    client = get_s3_client()
    response = client.get_object(Bucket=settings.MINIO_BUCKET_NAME, Key=object_key)
    return response["Body"].read()


def copy_file(source_key: str, object_key: str) -> str:
    """Copy a stored object to ``object_key`` inside the bucket (server side: the bytes never
    pass through this process). Overwrites an object already at ``object_key``, so a retried
    copy is harmless. Returns the new key; a missing source raises ``ClientError`` (NoSuchKey)."""
    client = get_s3_client()
    client.copy_object(
        Bucket=settings.MINIO_BUCKET_NAME,
        Key=object_key,
        CopySource={"Bucket": settings.MINIO_BUCKET_NAME, "Key": source_key},
    )
    logger.info("file_copied", key=object_key)
    return object_key


# What S3 and MinIO answer for a key that is not stored (GetObject: NoSuchKey; HeadObject: 404).
MISSING_KEY_CODES = frozenset({"NoSuchKey", "404"})


def download_file_if_stored(object_key: str) -> bytes | None:
    """:func:`download_file`, or ``None`` when no object has this key. Any other storage error
    is raised."""
    try:
        return download_file(object_key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in MISSING_KEY_CODES:
            return None
        raise


def delete_file(object_key: str) -> None:
    """Delete an object from storage."""
    client = get_s3_client()
    client.delete_object(Bucket=settings.MINIO_BUCKET_NAME, Key=object_key)
    logger.info("file_deleted", key=object_key)


def list_objects(prefix: str = "") -> dict[str, datetime]:
    """Every object in the bucket whose key starts with ``prefix`` (all pages): key -> when it
    was last modified (timezone-aware)."""
    client = get_s3_client()
    objects: dict[str, datetime] = {}
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=settings.MINIO_BUCKET_NAME, Prefix=prefix
    ):
        for obj in page.get("Contents", []):
            if "Key" in obj and "LastModified" in obj:
                objects[obj["Key"]] = obj["LastModified"]
    return objects


def get_presigned_url(object_key: str, expires_in: int = 3600) -> str:
    """Generate a pre-signed URL for temporary file access."""
    client = get_s3_client()
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.MINIO_BUCKET_NAME, "Key": object_key},
        ExpiresIn=expires_in,
    )
