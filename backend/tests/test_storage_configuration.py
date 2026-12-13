"""Private upload-root startup validation tests."""

import asyncio
from pathlib import Path

import pytest

from app.core.config import settings
from app.core.exceptions import ValidationError
from app.main import FRONTEND_DIST, app, lifespan
from app.services.storage_configuration import private_storage_root


def test_private_upload_root_rejects_static_root_and_nested_paths(tmp_path):
    public = tmp_path / "frontend" / "dist"
    public.mkdir(parents=True)
    with pytest.raises(ValidationError):
        private_storage_root(public, public_roots=(public,))
    with pytest.raises(ValidationError):
        private_storage_root(public / "uploads", public_roots=(public,))


def test_private_upload_root_accepts_external_storage_and_rejects_parent_traversal(tmp_path):
    public = tmp_path / "frontend" / "dist"
    public.mkdir(parents=True)
    external = tmp_path / "private" / "uploads"
    assert private_storage_root(external, public_roots=(public,)) == external.resolve()
    with pytest.raises(ValidationError):
        private_storage_root(tmp_path / "private" / ".." / "frontend" / "dist" / "uploads", public_roots=(public,))


def test_private_upload_root_rejects_symlink_component_when_supported(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    target = tmp_path / "external"
    target.mkdir()
    link = tmp_path / "upload-link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation is unavailable on this host")
    with pytest.raises(ValidationError):
        private_storage_root(link / "uploads", public_roots=(public,))


def test_application_lifespan_rejects_static_upload_root(monkeypatch):
    monkeypatch.setattr(settings, "upload_dir", str(FRONTEND_DIST))

    async def start_app():
        async with lifespan(app):
            pass

    with pytest.raises(ValidationError, match="outside all public static directories"):
        asyncio.run(start_app())
