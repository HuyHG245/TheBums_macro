"""Conservative recovery of abandoned update reservations; never replace a running EXE."""
import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path


def digest_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def journal_path(exe):
    return Path(str(exe) + '.update-journal.json')


def write_journal(exe, owner, phase, **fields):
    path = journal_path(exe)
    payload = dict(schema=1, owner=owner, phase=phase, **fields)
    fd, tmp = tempfile.mkstemp(prefix=path.name+'.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def windows_process_dead(pid):
    """True only with positive OS evidence; access denied/PID reuse => not dead."""
    if type(pid) is not int or not 0 < pid <= 0xffffffff or os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER: no such PID
    try:
        return k.WaitForSingleObject(handle, 0) == 0  # WAIT_OBJECT_0
    finally:
        k.CloseHandle(handle)


@contextlib.contextmanager
def reservation_gate(exe):
    """Persistent sidecar byte lock, released by Windows even after process death."""
    import msvcrt
    with open(str(exe)+'.update-gate', 'a+b') as f:
        f.seek(0, 2)
        if f.tell() == 0:
            f.write(b'0'); f.flush()
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            f.seek(0); msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def recover_abandoned(exe, *, dead=windows_process_dead):
    """Call under reservation_gate. Preserve backup/staged bytes; only clear a proven stale lock.

    Legacy reservations lack a helper PID/journal and must remain blocked. A pre-authorization
    helper cannot replace the EXE; an authorized helper must be confirmed dead and the original
    or fully verified replacement must still be present. Unknown integrity fails closed.
    """
    lock = Path(str(exe)+'.updating')
    try:
        owner = int(lock.read_text(encoding='ascii').strip())
        j = json.loads(journal_path(exe).read_text(encoding='utf-8'))
        if not isinstance(j, dict) or j.get('schema') != 1 or j.get('owner') != owner or not dead(owner):
            return False
        phase = j.get('phase')
        if phase == 'authorized':
            helper = j.get('helper')
            if type(helper) is not int or not dead(helper):
                return False
            old, new = j.get('original'), j.get('target')
            if not all(isinstance(x, str) and re.fullmatch('[0-9a-f]{64}', x) for x in (old,new)):
                return False
            actual = digest_file(exe)
            # Do not bless a replacement without a verified rollback asset.
            if actual != old and (actual != new or digest_file(str(exe)+'.rollback') != old):
                return False
        elif phase != 'reserved':
            return False
        if lock.read_text(encoding='ascii').strip() != str(owner):
            return False
        lock.unlink()
        return True
    except (OSError, ValueError, TypeError, OverflowError):
        return False


def require_space(exe, download_size=0, *, usage=shutil.disk_usage):
    """Reserve space for download (if needed), verified backup and rollback copy."""
    path = Path(exe)
    need = max(0, int(download_size)) + 2*path.stat().st_size + 16*1024*1024
    if usage(path.parent).free < need:
        raise OSError('Not enough disk space for safe update and rollback')
    return need
