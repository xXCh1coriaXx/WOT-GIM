"""Recoverable replacement of the files managed by a TankPort profile."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir, NamedTemporaryFile
import json
import msvcrt
import os
from zipfile import ZIP_STORED, ZipFile

from shadows.build import PROFILE_STATE, write_atomic

ROLLBACK_GUARDS = "rollback-guards.json"


@contextmanager
def profile_lock(client: Path):
    key = sha256(str(client).casefold().encode()).hexdigest()
    path = Path(gettempdir()) / f"shadow-port-{key}.lock"
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError("Another TankPort profile operation is running") from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def read_file(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(contents: bytes | None) -> str | None:
    return sha256(contents).hexdigest() if contents is not None else None


class ProfileTransaction:
    def __init__(self, client: Path, managed: set[Path], *, pending_name: str = "pending.zip"):
        self.client = client
        self.managed = {path.as_posix() for path in managed}
        state = client / PROFILE_STATE
        self.pending = state / pending_name
        self.previous = state / "previous.zip"
        for path in (*managed, state.relative_to(client), self.pending.relative_to(client), self.previous.relative_to(client)):
            target = client / path
            if target.resolve() != target:
                raise ValueError(f"Profile path must stay within the client: {target}")

    def _read_snapshot(self, path: Path) -> tuple[dict[Path, bytes | None], dict[Path, str | None]]:
        with ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or not manifest or not self.managed.issuperset(manifest):
                raise ValueError(f"Unexpected profile snapshot paths in {path}")
            expected = {"manifest.json", *(name for name, digest in manifest.items() if digest is not None)}
            names = archive.namelist()
            guards = {}
            if ROLLBACK_GUARDS in names:
                expected.add(ROLLBACK_GUARDS)
                guards = json.loads(archive.read(ROLLBACK_GUARDS))
                if not isinstance(guards, dict) or not manifest.keys() >= guards.keys() or any(
                    digest is not None and (not isinstance(digest, str) or len(digest) != 64)
                    for digest in guards.values()
                ):
                    raise ValueError(f"Unexpected profile snapshot rollback guards in {path}")
            if len(names) != len(expected) or set(names) != expected:
                raise ValueError(f"Unexpected profile snapshot members in {path}")
            contents = {}
            for name, digest in manifest.items():
                data = archive.read(name) if digest is not None else None
                if _digest(data) != digest:
                    raise ValueError(f"Profile snapshot checksum mismatch: {name}")
                contents[Path(name)] = data
        return contents, {Path(name): digest for name, digest in guards.items()}

    def _save_pending(self, files: dict[Path, bytes | None], guards: dict[Path, str | None]) -> None:
        self.pending.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.pending.parent, delete=False, suffix=".tmp") as handle:
            temp = Path(handle.name)
        try:
            manifest = {}
            with ZipFile(temp, "w", compression=ZIP_STORED) as archive:
                for relative, data in files.items():
                    name = relative.as_posix()
                    manifest[name] = _digest(data)
                    if data is not None:
                        archive.writestr(name, data)
                archive.writestr("manifest.json", json.dumps(manifest))
                if guards:
                    archive.writestr(ROLLBACK_GUARDS, json.dumps({path.as_posix(): digest for path, digest in guards.items()}))
            with temp.open("r+b") as handle:
                os.fsync(handle.fileno())
            if self._read_snapshot(temp) != (files, guards):
                raise ValueError("Could not verify the profile backup")
            temp.replace(self.pending)
        finally:
            temp.unlink(missing_ok=True)

    def _write_files(
        self, files: dict[Path, bytes | None], *, expected: dict[Path, bytes | None] | None = None,
    ) -> None:
        for relative, data in files.items():
            path = self.client / relative
            current = read_file(path)
            if expected is not None and relative in expected and current != expected[relative]:
                raise RuntimeError(f"{relative} changed while applying the profile. Run the operation again.")
            if current == data:
                continue
            if data is None:
                path.unlink(missing_ok=True)
            else:
                write_atomic(path, data)
            if read_file(path) != data:
                raise OSError(f"Could not verify {path}")

    def recover(self) -> bool:
        if not self.pending.is_file():
            return False
        previous, guards = self._read_snapshot(self.pending)
        expected = {}
        for relative, digest in guards.items():
            current = read_file(self.client / relative)
            # A value outside the transaction's before/after pair is an outside edit.
            if current != previous[relative] and _digest(current) != digest:
                del previous[relative]
            else:
                expected[relative] = current
        self._write_files(previous, expected=expected)
        self.pending.unlink()
        return True

    def _check_expected(self, expected: dict[Path, bytes | None] | None) -> None:
        for relative, contents in (expected or {}).items():
            if read_file(self.client / relative) != contents:
                raise RuntimeError(f"{relative} changed while preparing the profile. Run the operation again.")

    def apply(
        self, desired: dict[Path, bytes | None], *, expected: dict[Path, bytes | None] | None = None,
    ) -> list[Path]:
        self._check_expected(expected)
        before = {}
        for relative, data in desired.items():
            if relative.as_posix() not in self.managed:
                raise ValueError(f"Unexpected managed profile file: {relative}")
            current = read_file(self.client / relative)
            if current != data:
                before[relative] = current
        if not before:
            return []
        if self.pending.exists():
            raise RuntimeError("A pending profile change must be recovered first")
        guards = {path: _digest(desired[path]) for path in (expected or {}) if path in before}
        self._save_pending(before, guards)
        try:
            self._check_expected(expected)
            self._write_files({relative: desired[relative] for relative in before}, expected=expected)
            self.pending.replace(self.previous)
        except BaseException as error:
            try:
                self.recover()
            except Exception as recovery_error:
                raise RuntimeError(
                    f"Profile switch failed ({error}). Recovery is pending in {self.pending}: {recovery_error}"
                ) from recovery_error
            raise
        return list(before)

    @contextmanager
    def temporary(
        self, desired: dict[Path, bytes | None], *, expected: dict[Path, bytes | None] | None = None,
    ):
        """Apply temporary settings under the caller's profile lock, then recover them."""
        if self.pending.exists():
            raise RuntimeError("A pending profile change must be recovered first")
        if any(path.as_posix() not in self.managed for path in desired):
            raise ValueError("Temporary settings include unmanaged profile files")
        expected = expected or {}
        before = {path: expected[path] if path in expected else read_file(self.client / path) for path in desired}
        self._check_expected(expected)
        self._save_pending(before, {path: _digest(value) for path, value in desired.items()})
        try:
            self._write_files(desired, expected=before)
            yield
        finally:
            try:
                self.recover()
            except Exception as error:
                raise RuntimeError(f"Temporary profile restore failed. Recovery is pending in {self.pending}: {error}") from error

    def read_previous(self) -> dict[Path, bytes | None]:
        if not self.previous.is_file():
            raise ValueError("There is no previous profile snapshot for this client")
        return self._read_snapshot(self.previous)[0]
