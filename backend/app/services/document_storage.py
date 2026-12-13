"""Bounded local storage for company-scoped invoice source documents."""

from dataclasses import dataclass
import hashlib
import logging
import multiprocessing
import os
from pathlib import Path
import re
from typing import BinaryIO
from uuid import UUID, uuid4

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.services.upload_controls import parser_slot

CHUNK_SIZE = 64 * 1024
logger = logging.getLogger(__name__)
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_OBJECT_NAME = re.compile(r"^[0-9a-f]{32}\.(?:pdf|png|jpe?g)$")


def _valid_company_id(company_id: str) -> bool:
    try:
        return str(UUID(company_id)) == company_id.lower()
    except (ValueError, AttributeError):
        return False


@dataclass(frozen=True)
class StagedDocument:
    """A validated upload staged on disk but not yet committed to the database."""

    staging_path: Path
    storage_key: str
    sha256_hash: str
    file_size_bytes: int
    mime_type: str
    original_filename: str
    page_count: int


def safe_original_filename(filename: str | None) -> str:
    """Keep the submitted basename as metadata while removing path/control data."""
    cleaned = (filename or "").replace("\\", "/").split("/")[-1]
    cleaned = _CONTROL_CHARS.sub("", cleaned).strip().strip(".")
    if not cleaned:
        raise ValidationError("A valid original filename is required.")
    return cleaned[:255]


class LocalDocumentStorage:
    """Store generated object keys below an external-to-web local upload root."""

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or settings.upload_dir).expanduser().resolve()

    def _company_dir(self, company_id: str) -> Path:
        # Company IDs originate from the database/JWT membership, never from a path.
        if not _valid_company_id(company_id):
            raise ValidationError("Invalid company storage scope.")
        candidate = self.root / company_id
        if candidate.is_symlink():
            raise ValidationError("Company storage directory must not be a symbolic link.")
        directory = candidate.resolve()
        if not directory.is_relative_to(self.root):
            raise ValidationError("Invalid company storage scope.")
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValidationError("Company storage directory must not be a symbolic link.")
        return directory

    def stage(
        self,
        *,
        company_id: str,
        source: BinaryIO,
        filename: str | None,
        declared_content_type: str | None,
        max_bytes: int,
    ) -> StagedDocument:
        """Validate and hash a file in bounded chunks into an exclusive staging file."""
        original_filename = safe_original_filename(filename)
        extension = Path(original_filename).suffix.lower()
        expected_type = CONTENT_TYPES.get(extension)
        if expected_type is None:
            raise ValidationError("Unsupported file format. Upload a PDF, PNG, or JPEG file.")

        declared = (declared_content_type or "").split(";", 1)[0].strip().lower()
        if declared != expected_type:
            raise ValidationError("The file MIME type does not match its extension.")

        source.seek(0)
        header = source.read(1024)
        if not header:
            raise ValidationError("Empty files cannot be uploaded.")
        detected = self._detect_type(header)
        if detected != expected_type:
            raise ValidationError("The file content does not match its extension and MIME type.")
        source.seek(0)

        company_dir = self._company_dir(company_id)
        suffix = Path(original_filename).suffix.lower()
        object_id = uuid4().hex
        staging_path = company_dir / f".staging-{object_id}"
        storage_key = f"{company_id}/{object_id}{suffix}"
        digest = hashlib.sha256()
        size = 0
        tail = b""
        page_count = 1
        try:
            with staging_path.open("xb") as target:
                while True:
                    chunk = source.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValidationError(f"File exceeds the {max_bytes}-byte upload limit.")
                    digest.update(chunk)
                    target.write(chunk)
                    tail = (tail + chunk)[-1024:]
                target.flush()
                os.fsync(target.fileno())
            if size == 0:
                raise ValidationError("Empty files cannot be uploaded.")
            if expected_type == "application/pdf" and b"%%EOF" not in tail:
                raise ValidationError("The PDF file is incomplete or invalid.")
            page_count = self._validate_readable_content(staging_path, expected_type)
        except Exception:
            try:
                staging_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                logger.warning("Could not remove a rejected staging object: %s", type(cleanup_error).__name__)
            raise

        return StagedDocument(
            staging_path=staging_path,
            storage_key=storage_key,
            sha256_hash=digest.hexdigest(),
            file_size_bytes=size,
            mime_type=expected_type,
            original_filename=original_filename,
            page_count=page_count,
        )

    @staticmethod
    def _validate_readable_content(path: Path, mime_type: str) -> int:
        """Parse in a killable process with explicit time and allocation bounds."""
        with parser_slot():
            context = multiprocessing.get_context("spawn")
            receive, send = context.Pipe(duplex=False)
            process = context.Process(
                target=_validate_content_worker,
                args=(str(path), mime_type, settings.max_pdf_pages, settings.max_image_width,
                      settings.max_image_height, 25_000_000, settings.parser_memory_limit_bytes,
                      settings.parser_cpu_limit_seconds, send),
                daemon=True,
            )
            try:
                process.start()
            except Exception as exc:
                receive.close()
                send.close()
                raise ValidationError("The document could not be safely validated.") from exc
            send.close()
            try:
                if not receive.poll(settings.pdf_parse_timeout_seconds):
                    _terminate_parser(process)
                    raise ValidationError("Document validation exceeded the processing time limit.")
                result = receive.recv()
                process.join(timeout=1)
                if not result[0]:
                    raise ValidationError(result[1])
                return int(result[1])
            except (EOFError, OSError) as exc:
                raise ValidationError("The document could not be safely validated.") from exc
            finally:
                receive.close()
                if process.is_alive():
                    _terminate_parser(process)

    @staticmethod
    def _detect_type(header: bytes) -> str | None:
        if header.startswith(b"%PDF-"):
            return "application/pdf"
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if header.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        return None

    def promote(self, staged: StagedDocument) -> str:
        """Idempotently publish without overwrite; retain the recoverable staging copy."""
        company_id = staged.storage_key.split("/", 1)[0]
        destination = self.resolve_key(staged.storage_key, company_id=company_id, must_exist=False)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink():
            raise ValidationError("Published document path must not be a symbolic link.")
        try:
            os.link(staged.staging_path, destination)
        except FileExistsError:
            if _sha256_file(destination) != staged.sha256_hash:
                raise ValidationError("Upload object key is already occupied by different content.")
        except OSError:
            # Windows often denies hard links in managed/restricted folders. Its
            # same-volume rename is atomic and fails rather than replacing a target.
            if os.name != "nt" or destination.exists():
                if destination.exists() and _sha256_file(destination) == staged.sha256_hash:
                    return staged.storage_key
                raise
            try:
                os.rename(staged.staging_path, destination)
                return staged.storage_key
            except OSError:
                if destination.exists() and _sha256_file(destination) == staged.sha256_hash:
                    return staged.storage_key
                raise
        # The database operation row is durable before publication. Keep staging
        # until the document and operation commit so a crash can be retried.
        return staged.storage_key

    def resolve_key(
        self,
        storage_key: str,
        *,
        company_id: str | None = None,
        must_exist: bool = True,
    ) -> Path:
        """Resolve a stored relative key, rejecting traversal and escaping symlinks."""
        key_path = Path(storage_key)
        if key_path.is_absolute() or ".." in key_path.parts or len(key_path.parts) != 2:
            raise ValidationError("Invalid document storage reference.")
        if not _valid_company_id(key_path.parts[0]) or not _OBJECT_NAME.fullmatch(key_path.parts[1]):
            raise ValidationError("Invalid document storage reference.")
        if company_id is not None and key_path.parts[0] != company_id:
            raise ValidationError("Invalid document storage reference.")
        if company_id is not None and (self.root / company_id).is_symlink():
            raise ValidationError("Invalid document storage reference.")
        company_dir = self.root / key_path.parts[0]
        object_path = self.root / key_path
        if company_dir.is_symlink() or object_path.is_symlink():
            raise ValidationError("Invalid document storage reference.")
        resolved = object_path.resolve(strict=must_exist)
        if not resolved.is_relative_to(self.root):
            raise ValidationError("Invalid document storage reference.")
        if company_id is not None and resolved.parent != (self.root / company_id).resolve():
            raise ValidationError("Invalid document storage reference.")
        if must_exist and (not resolved.is_file()):
            raise FileNotFoundError("Stored document is unavailable.")
        return resolved

    def discard(self, staged: StagedDocument) -> None:
        try:
            staged.staging_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not remove a staging file; reconciliation will retry: %s", type(exc).__name__)

    def remove_verified_object(
        self, storage_key: str, *, company_id: str, expected_sha256: str, expected_size: int
    ) -> bool:
        """Remove one confined object only if its bytes still match the reviewed identity."""
        try:
            path = self.resolve_key(storage_key, company_id=company_id, must_exist=True)
        except FileNotFoundError:
            return False
        if path.stat().st_size != expected_size or _sha256_file(path) != expected_sha256:
            raise ValidationError("Published storage object no longer matches its recorded identity.")
        path.unlink()
        return True

    def remove_verified_staging(
        self, company_id: str, staging_name: str, *, expected_sha256: str, expected_size: int
    ) -> bool:
        """Remove a generated staging object only when its content matches the operation."""
        if not _valid_company_id(company_id) or not re.fullmatch(r"\.staging-[0-9a-f]{32}", staging_name):
            raise ValidationError("Invalid staging object reference.")
        company_dir = self.root / company_id
        path = company_dir / staging_name
        if company_dir.is_symlink() or (hasattr(company_dir, "is_junction") and company_dir.is_junction()):
            raise ValidationError("Invalid staging object reference.")
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValidationError("Invalid staging object reference.")
        if not path.exists():
            return False
        if not path.is_file() or path.stat().st_size != expected_size or _sha256_file(path) != expected_sha256:
            raise ValidationError("Staging object no longer matches its recorded identity.")
        path.unlink()
        return True

    def delete_key(self, storage_key: str) -> None:
        """Remove an object created by this request after a database failure."""
        try:
            self.resolve_key(storage_key).unlink(missing_ok=True)
        except (FileNotFoundError, ValidationError):
            pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_content_worker(
    path: str, mime_type: str, max_pages: int, max_width: int, max_height: int,
    max_pixels: int, memory_limit_bytes: int, cpu_limit_seconds: int, connection,
) -> None:
    """Child process entry point; never logs or returns document content."""
    try:
        _apply_parser_resource_limits(memory_limit_bytes, cpu_limit_seconds)
        if mime_type == "application/pdf":
            import pymupdf
            with pymupdf.open(path) as pdf:
                if pdf.is_encrypted or pdf.page_count < 1:
                    raise ValueError
                if pdf.page_count > max_pages:
                    connection.send((False, f"PDF exceeds the {max_pages}-page limit."))
                    return
                connection.send((True, pdf.page_count))
                return

        import warnings
        from PIL import Image
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                expected_format = "PNG" if mime_type == "image/png" else "JPEG"
                if image.format != expected_format or image.width < 1 or image.height < 1:
                    raise ValueError
                if image.width > max_width or image.height > max_height or image.width * image.height > max_pixels:
                    connection.send((False, "Image dimensions exceed the supported limit."))
                    return
                image.verify()
        connection.send((True, 1))
    except Exception:
        connection.send((False, "The file is not a readable document."))
    finally:
        connection.close()


def _terminate_parser(process) -> None:
    """Terminate and reap a parser worker, escalating to a hard kill if necessary."""
    if process.is_alive():
        process.terminate()
        process.join(timeout=1)
    if process.is_alive():
        process.kill()
        process.join(timeout=1)
    if process.is_alive():
        raise RuntimeError("Parser worker did not terminate after forced shutdown.")


def _apply_parser_resource_limits(memory_limit_bytes: int, cpu_limit_seconds: int) -> None:
    """Apply hard process limits with POSIX rlimits or a Windows Job Object."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            raise OSError("Unable to create parser resource job.")
        try:
            limits = ExtendedLimit()
            limits.BasicLimitInformation.LimitFlags = 0x0002 | 0x0100  # process CPU time + process memory
            limits.BasicLimitInformation.PerProcessUserTimeLimit = cpu_limit_seconds * 10_000_000
            limits.ProcessMemoryLimit = memory_limit_bytes
            if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise OSError("Unable to configure parser resource job.")
            if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
                raise OSError("Unable to assign parser to resource job.")
        finally:
            kernel.CloseHandle(job)
        return

    import resource
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit_bytes, memory_limit_bytes))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit_seconds, cpu_limit_seconds + 1))
