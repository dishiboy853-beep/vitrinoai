"""Fayl saqlash qatlami.

Hozir lokal fayl tizimi. S3-mos saqlashga o'tish uchun `Storage` interfeysini amalga oshiring
(FFmpeg lokal fayl talab qilgani uchun `local_path()` ko'zda tutilgan — S3 variantida keshga
yuklab beradi). Barcha yo'llar faqat ID lardan yasaladi; foydalanuvchi fayl nomi hech qachon yo'lga kirmaydi.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from .config import settings
from .security import ID_RE


class StorageError(Exception):
    pass


def _check_id(value: str) -> str:
    if not ID_RE.match(value or ""):
        raise StorageError("Noto'g'ri identifikator")
    return value


def _safe(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    root_resolved = root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise StorageError("Yo'l ruxsat etilgan papkadan tashqarida")
    return resolved


class LocalStorage:
    def root(self) -> Path:
        return settings().users_dir

    def user_dir(self, user_id: str) -> Path:
        return _safe(self.root() / _check_id(user_id), self.root())

    def asset_dir(self, user_id: str, asset_id: str) -> Path:
        d = self.user_dir(user_id) / "assets" / _check_id(asset_id)
        return _safe(d, self.root())

    def project_dir(self, user_id: str, project_id: str) -> Path:
        d = self.user_dir(user_id) / "projects" / _check_id(project_id)
        return _safe(d, self.root())

    def render_dir(self, user_id: str, project_id: str, job_id: str) -> Path:
        return _safe(self.project_dir(user_id, project_id) / "renders" / _check_id(job_id), self.root())

    def avatar_path(self, user_id: str) -> Path:
        return _safe(self.user_dir(user_id) / "avatar.jpg", self.root())

    def original_path(self, user_id: str, asset_id: str, ext: str) -> Path:
        ext = ext.lower().lstrip(".")
        if not ext.isalnum() or len(ext) > 5:
            raise StorageError("Noto'g'ri kengaytma")
        return self.asset_dir(user_id, asset_id) / f"original.{ext}"

    def ensure(self, path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        return path

    def remove_tree(self, path: Path) -> None:
        _safe(path, self.root())
        shutil.rmtree(path, ignore_errors=True)

    def usage_bytes(self, user_id: str) -> int:
        base = self.user_dir(user_id)
        if not base.exists():
            return 0
        total = 0
        for p in base.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                continue
        return total

    def relative(self, path: Path) -> str:
        return str(_safe(path, self.root()).relative_to(self.root().resolve()))

    def from_relative(self, rel: str) -> Path:
        if rel.startswith("/") or ".." in Path(rel).parts:
            raise StorageError("Noto'g'ri nisbiy yo'l")
        return _safe(self.root() / rel, self.root())


storage = LocalStorage()
