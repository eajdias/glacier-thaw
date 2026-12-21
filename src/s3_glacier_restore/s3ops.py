"""Pure S3 operations. Pagination is manual; no query projections."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Protocol

from .aws_factory import split_aws_error

ARCHIVED_CLASSES = frozenset({"DEEP_ARCHIVE", "GLACIER"})
FOLDER_MARKER = "FOLDER_MARKER"


class S3Like(Protocol):
    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]: ...
    def head_object(self, **kwargs: Any) -> dict[str, Any]: ...
    def restore_object(self, **kwargs: Any) -> dict[str, Any]: ...
    def copy_object(self, **kwargs: Any) -> dict[str, Any]: ...
    def delete_object(self, **kwargs: Any) -> dict[str, Any]: ...


class S3ListError(RuntimeError):
    """A ListObjectsV2 call failed; carries the AWS error code and message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def normalize_class(raw: str | None) -> str:
    """list-objects-v2 omits StorageClass for 0-byte folder markers."""
    return raw if raw else FOLDER_MARKER


def is_archived(storage_class: str) -> bool:
    return storage_class in ARCHIVED_CLASSES


@dataclass
class S3ObjectRef:
    key: str
    size: int
    storage_class: str


@dataclass
class ObjectPage:
    """One page of a listing plus the cap signal (no full-listing buffering)."""

    objects: list[S3ObjectRef] = field(default_factory=list)
    truncated: bool = False


def _ref_from_summary(obj: dict[str, Any]) -> S3ObjectRef:
    return S3ObjectRef(
        key=str(obj.get("Key", "")),
        size=int(obj.get("Size", 0) or 0),
        storage_class=normalize_class(obj.get("StorageClass")),
    )


def iter_object_pages(
    s3: S3Like,
    bucket: str,
    prefix: str,
    max_items: int = 0,
    exclude: tuple[str, ...] = (),
) -> Iterator[ObjectPage]:
    """Yield pages of a prefix lazily; memory stays bounded by one page.

    ``max_items=0`` means no cap. ``exclude`` drops keys under those prefixes
    (used by the split orchestrator to process root-level objects separately).
    A page is flagged ``truncated`` once the cap is reached (conservative: the
    caller must treat the listing as partial). Raises ``S3ListError`` when
    ListObjectsV2 fails.
    """
    token: str | None = None
    served = 0
    while True:
        params: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1000}
        if token:
            params["ContinuationToken"] = token
        try:
            page = s3.list_objects_v2(**params)
        except Exception as exc:
            code, msg = split_aws_error(exc)
            raise S3ListError(code, msg) from exc
        refs = [
            ref
            for ref in (
                _ref_from_summary(obj) for obj in (page.get("Contents") or []) if obj is not None
            )
            if not (exclude and any(ref.key.startswith(prefix_) for prefix_ in exclude))
        ]
        truncated = False
        if max_items:
            remaining = max_items - served
            if len(refs) >= remaining:
                refs = refs[:remaining]
                truncated = True
        served += len(refs)
        if refs or truncated:
            yield ObjectPage(objects=refs, truncated=truncated)
        if truncated:
            return
        token = page.get("NextContinuationToken")
        if not token:
            return


@dataclass
class Census:
    """Aggregate counters only - safe for prefixes with millions of keys."""

    scanned: int = 0
    bytes_total: int = 0
    by_class: dict[str, int] = field(default_factory=dict)
    archived: int = 0
    ok: bool = True
    error_code: str | None = None
    error_msg: str | None = None
    truncated: bool = False

    def add(self, ref: S3ObjectRef) -> None:
        self.scanned += 1
        self.bytes_total += ref.size
        self.by_class[ref.storage_class] = self.by_class.get(ref.storage_class, 0) + 1
        if is_archived(ref.storage_class):
            self.archived += 1


def run_census(
    s3: S3Like,
    bucket: str,
    prefix: str,
    max_items: int,
    on_page: Callable[[int], None] | None = None,
    exclude: tuple[str, ...] = (),
) -> Census:
    """List up to max_items keys, keeping only counters (streaming)."""
    census = Census()
    try:
        for page in iter_object_pages(s3, bucket, prefix, max_items, exclude):
            for ref in page.objects:
                census.add(ref)
            if on_page is not None:
                on_page(census.scanned)
            if page.truncated:
                census.truncated = True
                break
    except S3ListError as exc:
        census.ok = False
        census.error_code = exc.code
        census.error_msg = exc.message
    return census


def parse_restore_header(restore: str | None) -> str:
    """Map the S3 Restore header to restored|restoring|none."""
    if not restore:
        return "none"
    if 'ongoing-request="true"' in restore:
        return "restoring"
    if 'ongoing-request="false"' in restore:
        return "restored"
    return "none"


def is_downloadable(storage_class: str, restore_state: str) -> bool:
    """An archived object only allows GET after a completed restore.

    HEAD on Deep Archive returns 200 even when the object is unreadable,
    so the storage class (not just the Restore header) decides.
    """
    return not is_archived(storage_class) or restore_state == "restored"


def head_restore_state(
    s3: S3Like, bucket: str, key: str
) -> tuple[str, dict[str, Any] | None, tuple[str, str] | None]:
    """Return (state, head, error). State is restored|restoring|none|error."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except Exception as exc:
        code, msg = split_aws_error(exc)
        return "error", None, (code, msg)
    return parse_restore_header(head.get("Restore")), head, None


@dataclass
class StatusCounts:
    """Aggregate restore state across archived objects."""

    restored: int = 0
    restoring: int = 0
    not_requested: int = 0
    failed: int = 0
    total: int = 0

    @property
    def complete(self) -> bool:
        return (
            self.total > 0 and self.restoring == 0 and self.not_requested == 0 and self.failed == 0
        )

    def summary(self) -> str:
        return (
            f"restaurados={self.restored} em_andamento={self.restoring} "
            f"nao_solicitados={self.not_requested} falhas={self.failed} de {self.total}"
        )

    def merged(self, other: StatusCounts) -> StatusCounts:
        """Combine counts from another page/scan (streaming aggregation)."""
        return StatusCounts(
            restored=self.restored + other.restored,
            restoring=self.restoring + other.restoring,
            not_requested=self.not_requested + other.not_requested,
            failed=self.failed + other.failed,
            total=self.total + other.total,
        )


def collect_status(
    s3: S3Like,
    bucket: str,
    refs: list[S3ObjectRef],
    workers: int = 8,
    on_result: Callable[[S3ObjectRef, str, str | None, str | None], None] | None = None,
) -> StatusCounts:
    """HEAD every archived key and aggregate the result (thread-safe counters)."""
    counts = StatusCounts(total=len(refs))

    def record(ref: S3ObjectRef, state: str, code: str | None, msg: str | None) -> None:
        if state == "error":
            counts.failed += 1
        elif state == "restored":
            counts.restored += 1
        elif state == "restoring":
            counts.restoring += 1
        else:
            counts.not_requested += 1
        if on_result is not None:
            on_result(ref, state, code, msg)

    def head(ref: S3ObjectRef) -> tuple[S3ObjectRef, str, str | None, str | None]:
        state, _, err = head_restore_state(s3, bucket, ref.key)
        if err is not None:
            return (ref, "error", err[0], err[1])
        return (ref, state, None, None)

    if workers <= 1:
        for ref in refs:
            record(*head(ref))
    else:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="status") as ex:
            for fut in as_completed([ex.submit(head, ref) for ref in refs]):
                record(*fut.result())
    return counts


@dataclass
class StatusScan:
    """Result of a streaming status pass over a whole prefix."""

    counts: StatusCounts = field(default_factory=StatusCounts)
    census: Census = field(default_factory=Census)
    truncated: bool = False
    error: tuple[str, str] | None = None


def scan_status(
    s3: S3Like,
    bucket: str,
    prefix: str,
    max_items: int,
    workers: int = 8,
    on_result: Callable[[S3ObjectRef, str, str | None, str | None], None] | None = None,
    exclude: tuple[str, ...] = (),
) -> StatusScan:
    """HEAD every archived object page by page; bounded memory."""
    scan = StatusScan()
    try:
        for page in iter_object_pages(s3, bucket, prefix, max_items, exclude):
            for ref in page.objects:
                scan.census.add(ref)
            refs = [ref for ref in page.objects if is_archived(ref.storage_class)]
            if refs:
                scan.counts = scan.counts.merged(
                    collect_status(s3, bucket, refs, workers, on_result)
                )
            if page.truncated:
                scan.truncated = True
                break
    except S3ListError as exc:
        scan.error = (exc.code, exc.message)
    return scan


def dst_key_for(src_key: str, src_prefix: str, dst_prefix: str) -> str:
    if src_key.startswith(src_prefix):
        return dst_prefix + src_key[len(src_prefix) :]
    return dst_prefix + src_key


def timed(fn: Any, *args: Any, **kwargs: Any) -> tuple[Any, int, tuple[str, str] | None]:
    """Run fn, return (result, duration_ms, error)."""
    start = time.perf_counter()
    try:
        result = fn(*args, **kwargs)
    except Exception as exc:
        duration = int((time.perf_counter() - start) * 1000)
        code, msg = split_aws_error(exc)
        return None, duration, (code, msg)
    duration = int((time.perf_counter() - start) * 1000)
    return result, duration, None
