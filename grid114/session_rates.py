"""Read-only beta reward analytics over the existing local session journal."""
from datetime import datetime, timezone
from math import isfinite
from .reward_summary import LABELS

# Optional runtime analytics: built-in families and explicitly profiled custom scripts.
REWARD_JOURNAL_FAMILIES = frozenset((
    'Female Raid', 'Shiki', 'Universal', 'Blood Awakening', 'Outskirts Fritz',
    'Attack Titan Raid', 'Attack Titan Raid Blood Awakening',
    'Attack Titan Raid Blood Awakening Optimized',
))


def custom_family(value):
    return isinstance(value,str) and value.startswith('custom:') and len(value)>7


def reward_family_allowed(family,profile_family=None):
    return family in REWARD_JOURNAL_FAMILIES or (custom_family(family) and profile_family in ('Universal','Female Raid','Attack Titan Raid'))


def _time(value):
    try:
        t = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return t if t.tzinfo is not None else None
    except (AttributeError, ValueError, TypeError, OverflowError):
        return None


def clean_values(values):
    return {k: v for k, v in values.items()
            if k in LABELS and type(v) is int and 0 <= v <= 10**15}


def reward_sessions(events):
    sessions = {}
    for e in events:
        if not isinstance(e, dict) or not isinstance(e.get('session'), str) or not e['session']:
            continue
        kind = e.get('kind')
        if kind not in ('session_started', 'session_finished', 'reward_estimate', 'mission_completed', 'mission_failed'):
            continue
        s = sessions.setdefault(e['session'], {'start': None, 'end': None, 'ended_recorded': False, 'runs': {}, 'conflicts': set(), 'families': set(), 'run_families': {}, 'outcomes': [], 'start_times': set(), 'end_times': set(), 'profiles': set()})
        if kind == 'session_started':
            s['start'] = _time(e.get('time'))
            s['start_times'].add(s['start'])
            if isinstance(e.get('family'), str):
                s['families'].add(e['family'])
        elif kind == 'session_finished':
            s['end'] = _time(e.get('time'))
            s['end_times'].add(s['end'])
            s['ended_recorded'] = True
        elif kind in ('mission_completed', 'mission_failed'):
            if isinstance(e.get('family'),str) and (e['family'] in REWARD_JOURNAL_FAMILIES or custom_family(e['family'])):
                s['outcomes'].append(e['family'])
        elif isinstance(e.get('family'), str) and reward_family_allowed(e['family'],e.get('profile_family')):
            run = e.get('mission')
            if type(run) is not int or run <= 0:
                continue
            vals = clean_values(e)
            profile=e.get('profile_family') if custom_family(e['family']) else e['family']
            s['profiles'].add(profile)
            if profile != 'Female Raid':vals.pop('female_serum',None)
            s['run_families'].setdefault(run, set()).add(e['family'])
            if run in s['runs'] and s['runs'][run] != vals:
                s['conflicts'].add(run)
            else:
                s['runs'][run] = vals
    result = {}
    for ident, s in sessions.items():
        totals, coverage = {}, {}
        for run, families in s['run_families'].items():
            if len(families) != 1 or (s['families'] and families != s['families']):
                s['conflicts'].add(run)
        if any(custom_family(x) for x in s['families']) and len(s['profiles'])>1:
            s['conflicts'].update(s['runs'])
        for run, vals in s['runs'].items():
            if run in s['conflicts']:
                continue
            for k,v in vals.items():
                totals[k] = totals.get(k, 0) + v
                coverage[k] = coverage.get(k, 0) + 1
        seconds = (s['end'] - s['start']).total_seconds() if s['start'] and s['end'] else None
        time_conflict = len(s['start_times'])>1 or len(s['end_times'])>1 or len(s['families'])>1
        if time_conflict or (seconds is not None and (not isfinite(seconds) or seconds <= 0)):
            seconds = None
        rates = {k: v * 3600 / seconds for k,v in totals.items()} if seconds else {}
        result[ident] = dict(totals=totals, coverage=coverage, rates=rates,
                             reviewed=len(s['runs']), conflicts=len(s['conflicts']), seconds=seconds,
                             outcomes=sum(not s['families'] or s['families']=={family} for family in s['outcomes']),
                             time_conflict=time_conflict,
                             start=s['start'], end=s['end'], ended_recorded=s['ended_recorded'],
                             family=next(iter(s['families'])) if len(s['families'])==1 else None,
                             profile_family=next(iter(s['profiles'])) if len(s['profiles'])==1 else None)
    return result


def live_reward_view(row, *, active=False, now=None):
    """Recalculate only an explicitly active session; never grow abandoned history."""
    if not row or not active or row['ended_recorded'] or row.get('time_conflict') or not row['start']:
        return row
    now = datetime.now(timezone.utc) if now is None else now
    if not isinstance(now, datetime) or now.tzinfo is None:
        return row
    seconds = (now - row['start']).total_seconds()
    if not isfinite(seconds) or seconds <= 0:
        return row
    # Very short sessions produce misleading extrapolations. Show totals immediately.
    rates = {k: v * 3600 / seconds for k,v in row['totals'].items()} if seconds >= 60 else {}
    return dict(row, seconds=seconds, rates=rates, live=True)


def format_session_rewards(row):
    if not row:
        return 'No reward estimates recorded. Enable Reward Analytics before Start.'
    lines = [f"Recorded outcomes: {row.get('outcomes',0)}  ·  Observer reviewed: {row['reviewed']}  ·  Conflicts excluded: {row['conflicts']}"]
    if not row['reviewed']:
        lines.append('No reward estimates recorded. Check whether Reward Analytics was enabled before Start.')
    if row.get('time_conflict'):
        lines.append('Conflicting session timestamps or families; hourly rates unavailable.')
    for k,name in LABELS.items():
        if k=='female_serum' and row.get('family') not in (None,'Female Raid') and row.get('profile_family')!='Female Raid':continue
        total = f"~{row['totals'][k]:,}" if k in row['totals'] else '?'
        rate = f"~{row['rates'][k]:,.1f}/h" if k in row['rates'] else '?/h'
        lines.append(f"{name}: {total}  ·  {rate}  ·  {row['coverage'].get(k,0)}/{row['reviewed']} reviewed")
    if row.get('live'):
        lines.insert(0, f"LIVE · {int(row['seconds']) // 60}m {int(row['seconds']) % 60:02d}s elapsed")
        lines.append('Beta estimates only. Live rates begin after 60 seconds, including pauses and reconnects; missing rewards remain unknown.')
    else:
        lines.append('Beta estimates only. Rates use the full recorded session (including pauses); unavailable without a valid end. Outcome and observer counts are separate; missing journal records may affect both.')
    return '\n'.join(lines)
