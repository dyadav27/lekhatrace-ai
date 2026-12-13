"""Validation for private document storage placement."""

from pathlib import Path

from app.core.exceptions import ValidationError


def private_storage_root(upload_dir: str | Path, *, public_roots: tuple[str | Path, ...]) -> Path:
    """Resolve a private upload root and reject traversal, symlinks, and public overlap."""
    configured = Path(upload_dir).expanduser()
    if ".." in configured.parts:
        raise ValidationError("UPLOAD_DIR must not contain parent traversal.")

    absolute = configured if configured.is_absolute() else Path.cwd() / configured
    absolute = Path(absolute.anchor, *absolute.parts[1:]) if absolute.anchor else absolute

    cursor = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        cursor = cursor / part
        if cursor.is_symlink() or (hasattr(cursor, "is_junction") and cursor.is_junction()):
            raise ValidationError("UPLOAD_DIR must not contain symbolic links or junctions.")

    canonical_root = absolute.resolve(strict=False)
    for public_root in public_roots:
        public = Path(public_root).expanduser()
        if not public.is_absolute():
            public = Path.cwd() / public
        canonical_public = public.resolve(strict=False)
        if canonical_root == canonical_public or canonical_root.is_relative_to(canonical_public):
            raise ValidationError("UPLOAD_DIR must be outside all public static directories.")
    return canonical_root
