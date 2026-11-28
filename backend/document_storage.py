from collections.abc import Iterator
from io import BytesIO
from uuid import UUID
from xml.etree.ElementTree import ParseError

from minio import Minio
from minio.error import MinioException, S3Error
from urllib3 import PoolManager, Timeout
from urllib3.exceptions import HTTPError

from document_settings import IngestionSettings


class DocumentStorageError(Exception):
    pass


class OriginalPdfNotFound(DocumentStorageError):
    pass


class DocumentStorage:
    def __init__(self, settings: IngestionSettings) -> None:
        self._bucket = settings.minio_bucket
        self._client = Minio(
            f"{settings.minio_host}:{settings.minio_port}",
            access_key=settings.minio_user,
            secret_key=settings.minio_password.get_secret_value(),
            secure=settings.minio_secure,
            http_client=PoolManager(timeout=Timeout(connect=3, read=5), retries=False),
        )

    def list_keys(self) -> Iterator[str]:
        try:
            if self._client.bucket_exists(self._bucket):
                for obj in self._client.list_objects(self._bucket, recursive=True):
                    yield obj.object_name
        except (MinioException, HTTPError, OSError, ParseError, ValueError) as exc:
            raise DocumentStorageError("Could not list stored originals.") from exc

    def save(self, document_id: UUID, data: bytes) -> None:
        try:
            if not self._client.bucket_exists(self._bucket):
                try:
                    self._client.make_bucket(self._bucket)
                except S3Error as exc:
                    if exc.code != "BucketAlreadyOwnedByYou":
                        raise
            self._client.put_object(
                self._bucket,
                f"{document_id}.pdf",
                BytesIO(data),
                len(data),
                content_type="application/pdf",
            )
        except (MinioException, HTTPError, OSError) as exc:
            raise DocumentStorageError("Could not store the original PDF.") from exc

    def remove_original(self, document_id: UUID) -> None:
        try:
            self._client.remove_object(self._bucket, f"{document_id}.pdf")
        except (MinioException, HTTPError, OSError, ParseError, ValueError) as exc:
            if isinstance(exc, S3Error) and exc.code in {"NoSuchKey", "NoSuchBucket"}:
                return
            raise DocumentStorageError("Could not remove the original PDF.") from exc

    def has_original(self, document_id: UUID, byte_size: int) -> bool:
        try:
            original = self._client.stat_object(self._bucket, f"{document_id}.pdf")
        except (MinioException, HTTPError, OSError) as exc:
            if isinstance(exc, S3Error) and exc.code in {"NoSuchKey", "NoSuchBucket"}:
                return False
            raise DocumentStorageError("Could not check the original PDF.") from exc
        if original.size != byte_size:
            raise DocumentStorageError("Stored PDF size differs from the upload.")
        return True

    def load(self, document_id: UUID, byte_size: int) -> bytes:
        try:
            response = self._client.get_object(self._bucket, f"{document_id}.pdf")
            try:
                data = response.read(byte_size + 1)
            finally:
                response.close()
                response.release_conn()
        except (MinioException, HTTPError, OSError) as exc:
            if isinstance(exc, S3Error) and exc.code in {"NoSuchKey", "NoSuchBucket"}:
                raise OriginalPdfNotFound("Original PDF not found.") from exc
            raise DocumentStorageError("Could not read the original PDF.") from exc
        if len(data) != byte_size:
            raise DocumentStorageError("Stored PDF size differs from the upload.")
        return data
