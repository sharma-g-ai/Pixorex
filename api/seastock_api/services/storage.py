"""Delivery note files in S3-compatible object storage. Credentials come from the host's standard
AWS settings (environment, profile or instance role), never from this repository."""

import logging
from datetime import UTC, datetime, timedelta

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from ..config import settings
from ..core import Problem, not_configured

log = logging.getLogger("seastock")


def unavailable() -> Problem:
    return Problem(502, "storage-unavailable", "Document storage did not answer")


class DocumentStore:
    def __init__(self, bucket: str, endpoint: str | None, region: str | None, link_seconds: int):
        self.bucket, self.link_seconds = bucket, link_seconds
        self.s3 = boto3.client("s3", endpoint_url=endpoint, region_name=region)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        except (BotoCoreError, ClientError) as error:
            log.warning("Storing %s failed: %s", key, error)
            raise unavailable() from error

    def link(self, key: str) -> dict:
        """A short-lived download link (DocumentLink in contracts/common.yaml)."""
        try:
            url = self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": key},
                                                 ExpiresIn=self.link_seconds)
        except (BotoCoreError, ClientError) as error:
            log.warning("Linking %s failed: %s", key, error)
            raise unavailable() from error
        return {"url": url, "expires_at": datetime.now(UTC) + timedelta(seconds=self.link_seconds)}


def provide_storage() -> DocumentStore:
    s = settings()
    if not s.storage_bucket:
        raise not_configured("storage")
    return DocumentStore(s.storage_bucket, s.storage_endpoint, s.storage_region, s.link_seconds)
