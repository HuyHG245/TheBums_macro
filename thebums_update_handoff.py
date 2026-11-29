"""Local updater process handoff; no network and no executable replacement here."""
import os
import base64
import hashlib
import re
import ntpath
import sys
import subprocess
import time
from pathlib import Path


class HandoffError(RuntimeError):
    pass


class HandoffEarlyExit(HandoffError):
    pass


class HandoffIntegrityError(HandoffError):
    pass


class HandoffTimeout(HandoffError):
    pass


class HandoffCancelled(HandoffError):
    pass


class HandoffUncertain(HandoffError):
    pass


READY_TIMEOUT = 60.0


def diagnostic(log_path, message):
    """Write parent-side evidence even when PowerShell never runs."""
    try:
        with open(log_path, 'ab', buffering=0) as out:
            out.write((time.strftime('%Y-%m-%d %H:%M:%S') + ' [launcher] ' +
                       str(message) + '\n').encode('utf-8', errors='replace'))
    except OSError:
        pass


def verify_staged(staged, digest, size=None, cancel=None):
    if not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
        raise HandoffIntegrityError('Invalid staged update digest')
    sha = hashlib.sha256()
    length = 0
    with open(staged, 'rb') as stream:
        if stream.read(2) != b'MZ':
            raise HandoffIntegrityError('Staged update is not a Windows executable')
        stream.seek(0)
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            if cancel is not None and cancel.is_set():
                raise HandoffCancelled('Update preparation cancelled')
            sha.update(block)
            length += len(block)
    if (size is not None and size != length) or sha.hexdigest() != digest[7:].lower():
        raise HandoffIntegrityError('Staged update changed; download again from the official release')


def encoded_file_arguments(argv):
    """Alternate quoting route to the SAME local script, not remote code."""
    if len(argv) < 2 or argv[0] != '-File' or len(argv[2:]) % 2:
        raise ValueError('Unexpected local helper arguments')
    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"
    pairs = []
    for key, value in zip(argv[2::2], argv[3::2]):
        if not re.fullmatch(r'-[A-Za-z]+', key):
            raise ValueError('Unexpected local helper parameter')
        pairs.append(key[1:] + '=' + quote(value))
    command = ("$ErrorActionPreference='Stop'; Write-Output 'Alternate launcher entered'; "
               '$params=@{' + ';'.join(pairs) + '}; & ' + quote(argv[1]) + ' @params')
    return ['-EncodedCommand', base64.b64encode(command.encode('utf-16le')).decode('ascii')]


def clean_child_environment(environ, bundle=None):
    """A restarted one-file app must not reuse the exiting bootloader's state."""
    env = {k: v for k, v in environ.items()
           if not k.upper().startswith('_PYI_') and
           k.upper() not in ('_MEIPASS2', 'PYINSTALLER_RESET_ENVIRONMENT',
                             'THEBUMS_UPDATE_HEALTH')}
    if bundle:
        root = ntpath.normcase(ntpath.normpath(str(bundle)))
        for key in env:
            if key.upper() != 'PATH':
                continue
            # Some runtime hooks prepend bundled DLL directories to PATH.
            def external(entry):
                try:
                    candidate = ntpath.normcase(ntpath.normpath(entry.strip('"')))
                    return ntpath.commonpath([root, candidate]) != root
                except ValueError:
                    return True
            env[key] = ';'.join(p for p in env[key].split(';') if external(p))
    return env


def start_windows_helper(argv, log_path, *, cwd, alternate=False):
    """Launch the system PowerShell outside PyInstaller's modified DLL search path."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    kernel.GetSystemDirectoryW.restype = wintypes.UINT
    kernel.GetDllDirectoryW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    kernel.GetDllDirectoryW.restype = wintypes.DWORD
    kernel.SetDllDirectoryW.argtypes = [wintypes.LPCWSTR]
    kernel.SetDllDirectoryW.restype = wintypes.BOOL
    system = ctypes.create_unicode_buffer(32768)
    size = kernel.GetSystemDirectoryW(system, len(system))
    if not size or size >= len(system):
        raise ctypes.WinError(ctypes.get_last_error())
    powershell = Path(system.value) / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    if not powershell.is_file():
        raise HandoffError('Windows PowerShell was not found in the system directory')
    diagnostic(log_path, f'PowerShell={powershell}; mode={"alternate" if alternate else "file"}; parent={os.getpid()}')
    if alternate:
        argv = encoded_file_arguments(argv)
    previous = ctypes.create_unicode_buffer(32768)
    size = kernel.GetDllDirectoryW(len(previous), previous)
    if size >= len(previous):
        raise HandoffError('DLL search path too long')
    if not kernel.SetDllDirectoryW(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with open(log_path, 'ab', buffering=0) as output:
            return subprocess.Popen([str(powershell), '-NoProfile', '-NonInteractive',
                                     '-ExecutionPolicy', 'Bypass', *argv],
                                    cwd=str(powershell.parent), env=clean_child_environment(os.environ, getattr(sys, '_MEIPASS', None)),
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                    creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
    finally:
        if not kernel.SetDllDirectoryW(previous.value if size else None):
            diagnostic(log_path, f'Warning: DLL search path restoration failed ({ctypes.get_last_error()})')


def wait_until_ready(process, ready_file, *, timeout=READY_TIMEOUT, clock=time.monotonic,
                     sleep=time.sleep, cancel=None):
    """Only a fresh, per-transaction marker from the actual helper can authorize exit."""
    deadline = clock() + timeout
    marker = Path(ready_file)
    while clock() < deadline:
        if cancel is not None and cancel.is_set():
            raise HandoffCancelled('Update preparation cancelled')
        code = process.poll()
        if code is not None:
            raise HandoffEarlyExit(f'Updater exited before ready (exit code {code})')
        try:
            if marker.read_text(encoding='utf-8-sig').strip() == str(process.pid):
                if process.poll() is None:
                    return
                raise HandoffEarlyExit('Updater exited immediately after ready')
        except (OSError, UnicodeError):
            pass
        sleep(.05)
    raise HandoffTimeout('Updater did not acknowledge readiness before timeout')


def authorize_install(process, commit_file):
    """The helper will never replace the executable unless this marker is published."""
    if process.poll() is not None:
        raise HandoffError('Updater exited before install authorization')
    marker = Path(commit_file)
    with marker.open('x', encoding='ascii') as f:
        f.write(str(process.pid))
    if process.poll() is not None:
        raise HandoffError('Updater exited during install authorization')


def cancel_uncommitted(process, commit_file):
    """Revoke consent then stop only the helper we created; never kill another process."""
    try:
        Path(commit_file).unlink(missing_ok=True)
    except OSError:
        pass
    if process is None:
        return True
    try:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        return process.poll() is not None
    except (OSError, subprocess.TimeoutExpired):
        return False


def prepare_helper(make_attempt, log_path, *, cwd, cancel, status=lambda msg: None,
                   launch=start_windows_helper, wait=wait_until_ready, stop=cancel_uncommitted):
    """Retry a silent timeout or early exit once, only after the exact helper is confirmed dead.

    make_attempt returns (argv, ready, commit, cleanup_paths) for a fresh transaction.
    The caller still owns final safe-idle authorization and the update reservation.
    """
    for alternate in (False, True):
        if cancel.is_set():
            raise HandoffCancelled('Update preparation cancelled')
        argv, ready, commit, cleanup = make_attempt()
        process = None
        started = time.monotonic()
        mode = 'alternate' if alternate else 'standard'
        try:
            status(f'Update: preparing installer ({mode}); waiting up to {READY_TIMEOUT:.0f}s')
            diagnostic(log_path, f'Attempt={mode}; ready={ready}; commit={commit}')
            process = launch(argv, log_path, cwd=cwd, alternate=alternate)
            diagnostic(log_path, f'Helper PID={process.pid}; spawn elapsed={time.monotonic()-started:.3f}s')
            wait(process, ready, timeout=READY_TIMEOUT, cancel=cancel)
            diagnostic(log_path, f'Ready accepted; PID={process.pid}; elapsed={time.monotonic()-started:.3f}s')
            return process, commit, cleanup
        except Exception as exc:
            diagnostic(log_path, f'{mode} failed after {time.monotonic()-started:.3f}s: {type(exc).__name__}: {exc}')
            if not stop(process, commit):
                raise HandoffUncertain('Could not confirm the previous installer stopped; no retry is safe') from exc
            for path in cleanup:
                try: Path(path).unlink(missing_ok=True)
                except OSError: pass
            if not alternate and isinstance(exc, (HandoffTimeout, HandoffEarlyExit)) and not cancel.is_set():
                status('Update: installer did not become ready; trying an alternate local launch')
                continue
            raise
    raise HandoffError('Installer preparation failed')
