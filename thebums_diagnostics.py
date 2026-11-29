"""Shareable diagnostics: only known event categories and numeric metrics, never raw log text."""
import json
import platform
import re
from pathlib import Path

EVENTS = (
    ('Network interrupted', 'network_retry'), ('Update downloaded and verified', 'download_verified'),
    ('Ready accepted', 'ready_accepted'), ('Helper PID=', 'helper_spawned'),
    ('Attempt=standard', 'standard_attempt'), ('Attempt=alternate', 'alternate_attempt'),
    ('Not enough disk space', 'disk_space_low'), ('Insufficient disk space', 'disk_space_low'),
    ('Access is denied', 'access_denied'), ('PermissionError', 'access_denied'),
    ('Windows PowerShell was not found', 'powershell_missing'),
    ('Rollback backup verification failed', 'backup_integrity_failure'), ('did not acknowledge readiness', 'ready_timeout'),
    ('exited before ready', 'helper_early_exit'), ('Alternate launcher entered', 'alternate_entered'),
    ('started; validating transaction', 'helper_entered'), ('Write probe passed', 'write_probe_ok'),
    ('Installation authorized', 'authorized'), ('Install authorized', 'authorized'),
    ('Installation passed startup health check', 'installed'), ('SHA-256 mismatch', 'integrity_failure'),
    ('Could not recover previous EXE', 'rollback_failed'), ('Updater failed:', 'helper_error'),
    ('Could not launch updater', 'handoff_failed'), ('fresh Ready reverified', 'heatwave_recovered'),
    ('cooldown CONFIRMED', 'heatwave_confirmed'), ('observation interrupted', 'heatwave_interrupted'),
    ('Colossal Shift CONFIRMED', 'shift_confirmed'), ('Raid cutscene:', 'cutscene'),
)


def classify(lines):
    out = []
    for line in lines:
        text = str(line)[:4096]
        match = re.search(r'Female Raid (Shift|combat) scan gap (\d{1,6})ms', text)
        if match:
            out.append({'event': match[1].lower()+'_scan_gap', 'ms': int(match[2])})
            continue
        for marker, category in EVENTS:
            if marker.lower() in text.lower():
                entry = {'event': category}
                elapsed = re.search(r'elapsed=(\d{1,6}(?:\.\d{1,3})?)s', text)
                if elapsed: entry['elapsed_s'] = float(elapsed[1])
                code = re.search(r'exit code (-?\d{1,10})', text)
                if code: entry['exit_code'] = int(code[1])
                out.append(entry)
                break
    return out[-200:]


def make_report(folder, version, recent, checks):
    # Never attach raw logs, config, screenshots, account names or file paths.
    folder = Path(folder)
    handoffs = []
    try:
        paths = sorted(folder.glob('update_handoff_*.log'), key=lambda p:p.stat().st_mtime, reverse=True)[:5]
        for p in paths:
            try:
                with p.open('rb') as f:
                    f.seek(max(0, p.stat().st_size-128*1024))
                    raw = f.read(128*1024)
                handoffs.append(classify(raw.decode('utf-8', 'replace').splitlines()))
            except OSError:
                handoffs.append([])
    except OSError:
        pass
    return {'schema':1, 'version':version, 'os':platform.system(),
            'os_release':platform.release(), 'architecture':platform.machine(),
            'checks':checks, 'recent_events':classify(recent), 'handoff_events':handoffs,
            'privacy':'No raw logs, usernames, paths, settings, screenshots or credentials.'}


def save_report(path, report):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=2, ensure_ascii=True)
