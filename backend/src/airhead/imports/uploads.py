"""Where uploaded calendars wait for the worker (docs/IMPORT-CONTRACT.md § Storage).

The browser posts each file straight to the bucket with a presigned form, so file bytes
never pass through API Gateway or a Lambda payload.

    imports/<householdId>/<importId>/<n>
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

# Long enough for five photos over a weak phone signal.
UPLOAD_EXPIRES_SECONDS = 900


def prefix_for(household_id: str, import_id: str) -> str:
    return f"imports/{household_id}/{import_id}/"


@dataclass(frozen=True, slots=True)
class UploadForm:
    url: str
    fields: dict[str, str]


class FileStore(Protocol):
    def presign(self, key: str, *, content_type: str, max_bytes: int) -> UploadForm:
        """A form the browser may post one file with: this key, type and size only."""
        ...

    def sizes(self, prefix: str) -> dict[str, int]:
        """Bytes per object key that has actually arrived under `prefix`."""
        ...

    def read(self, key: str) -> bytes: ...

    def delete_all(self, prefix: str) -> None: ...


class S3FileStore:
    def __init__(self, bucket: str, *, region: str, client: Any = None) -> None:
        self._bucket = bucket
        self._region = region
        self._client = client

    @property
    def client(self) -> Any:
        # Lazy, so only a request that handles an upload pays for the import.
        if self._client is None:
            import boto3
            from botocore.config import Config

            # The regional, virtual-hosted name: S3 answers a POST to the global one with
            # a redirect while a bucket is new, and a browser will not re-send the form.
            self._client = boto3.client(
                "s3",
                region_name=self._region,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"},
                    connect_timeout=2,
                    read_timeout=5,
                    retries={"total_max_attempts": 2},
                ),
            )
        return self._client

    def presign(self, key: str, *, content_type: str, max_bytes: int) -> UploadForm:
        form = self.client.generate_presigned_post(
            self._bucket,
            key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", 1, max_bytes]],
            ExpiresIn=UPLOAD_EXPIRES_SECONDS,
        )
        return UploadForm(url=form["url"], fields=form["fields"])

    def sizes(self, prefix: str) -> dict[str, int]:
        # A listing rather than a HEAD per key: the role may only list `imports/*`, a
        # condition a HEAD cannot satisfy, so a missing object would answer 403, not 404.
        response = self.client.list_objects_v2(Bucket=self._bucket, Prefix=prefix)
        return {o["Key"]: int(o["Size"]) for o in response.get("Contents", [])}

    def read(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self._bucket, Key=key)["Body"].read()

    def delete_all(self, prefix: str) -> None:
        keys = [{"Key": key} for key in self.sizes(prefix)]
        if not keys:
            return
        # One call however many files, so cleaning up fits in the worker's last seconds.
        response = self.client.delete_objects(Bucket=self._bucket, Delete={"Objects": keys})
        if response.get("Errors"):  # reported in the answer, not raised
            raise RuntimeError("some uploads were not deleted")


class InMemoryFileStore:
    """Tests and the dev server. `put` stands in for the browser's POST to S3."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    def presign(self, key: str, *, content_type: str, max_bytes: int) -> UploadForm:
        return UploadForm(
            url="https://uploads.invalid/", fields={"key": key, "Content-Type": content_type}
        )

    def sizes(self, prefix: str) -> dict[str, int]:
        return {k: len(v) for k, v in self.objects.items() if k.startswith(prefix)}

    def read(self, key: str) -> bytes:
        return self.objects[key]

    def delete_all(self, prefix: str) -> None:
        for key in self.sizes(prefix):
            del self.objects[key]
