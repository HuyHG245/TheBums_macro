"""Local, observational comparison of recorded session-start configurations.
No gameplay changes or inference of in-game modifier state from preferences.
"""
from hashlib import sha256
import json
import re
from .session_rates import REWARD_JOURNAL_FAMILIES, reward_sessions
from .reward_summary import LABELS

MODIFIERS = ('oddball', 'injury_prone', 'chronic_injuries', 'fog', 'time_trial')
# Only gameplay-related keys; do not read account IDs, Discord credentials,
# private server codes, window geometry, paths, or full reconnect settings.
PROFILE_KEYS = ('family', 'timings', 'keybinds', 'move_shifted', 'fix_loot',
                'adaptive_resolution', 'performance_mode', 'recognition_mode')


def configured_modifiers(settings):
    family = settings.get('family')
    if not isinstance(family,str) or family not in REWARD_JOURNAL_FAMILIES:
        return 'unknown'
    mode = 'female' if family == 'Female Raid' else 'attack' if family.startswith('Attack Titan Raid') else 'mission'
    rc = settings.get('reconnect')
    if not isinstance(rc, dict) or rc.get('enabled') is not True:
        return 'disabled'
    profiles = rc.get('modifier_profiles')
    profile = profiles.get(mode) if isinstance(profiles, dict) else None
    if not isinstance(profile, dict) or profile.get('enabled') is not True:
        return 'disabled'
    selected = profile.get('selected')
    if not isinstance(selected, list):
        return 'unknown'
    return ','.join(k for k in MODIFIERS if k in selected and (mode == 'mission' or k != 'oddball')) or 'none_selected'


def profile_signature(settings):
    snapshot = {k: settings.get(k) for k in PROFILE_KEYS}
    if settings.get('move_shifted_repeat') is True:
        snapshot['move_shifted_repeat'] = True  # preserve old signatures when disabled
        interval = settings.get('move_shifted_interval', 1.0)
        if isinstance(interval, (int, float)) and not isinstance(interval, bool) and .1 <= interval <= 60. and interval != 1.:
            snapshot['move_shifted_interval'] = float(interval)  # preserve old 1s signatures
    snapshot['configured_modifiers'] = configured_modifiers(settings)
    try:
        data = json.dumps(snapshot, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    except (ValueError, TypeError):
        return None
    return sha256(data).hexdigest()[:16]


def session_profile(settings, applied=None):
    sig = profile_signature(settings)
    family = settings.get('family')
    if sig is None or not isinstance(family,str) or family not in REWARD_JOURNAL_FAMILIES:
        return {}
    name = ''
    if isinstance(applied, tuple) and len(applied) == 2 and applied[1] == sig:
        candidate = applied[0]
        if isinstance(candidate, str) and 0 < len(candidate) <= 48 and candidate.isprintable():
            name = candidate
    return dict(analytics_enabled=settings.get('reward_analytics') is True,
                profile_signature=sig, preset_name=name,
                configured_modifiers=configured_modifiers(settings))


def comparisons(events, data=None):
    """Two independent groupings; whole-session weighted rates, not drop rates.
    Only recorded, finished, valid-duration sessions opted in at Start qualify.
    Old or conflicting metadata is never silently assigned to a current preset.
    """
    data = reward_sessions(events) if data is None else data
    starts = {}
    ambiguous = set()
    for e in events:
        if not isinstance(e, dict) or e.get('kind') != 'session_started':
            continue
        sid = e.get('session')
        if not isinstance(sid, str) or not sid:
            continue
        if sid in starts and starts[sid] != e:
            ambiguous.add(sid)
        else:
            starts[sid] = e
    result = {'presets': {}, 'modifiers': {}}
    for sid, e in starts.items():
        r = data.get(sid)
        family, signature = e.get('family'), e.get('profile_signature')
        name, mods = e.get('preset_name'), e.get('configured_modifiers')
        if (sid in ambiguous or not r or not r.get('seconds') or e.get('analytics_enabled') is not True
                or not isinstance(family,str) or family not in REWARD_JOURNAL_FAMILIES or not isinstance(signature, str)
                or re.fullmatch(r'[a-f0-9]{16}', signature) is None
                or not isinstance(name, str) or len(name) > 48 or (name and not name.isprintable())
                or not isinstance(mods, str)):
            continue
        if mods not in ('disabled', 'none_selected', 'unknown') and (not mods or any(k not in MODIFIERS for k in mods.split(','))):
            continue
        for kind, key in (('presets', (family, name or 'Custom settings', signature)), ('modifiers', (family, mods))):
            g = result[kind].setdefault(key, dict(sessions=0, seconds=0., reviewed=0, outcomes=0, totals={}, coverage={}))
            g['sessions'] += 1; g['seconds'] += r['seconds']; g['reviewed'] += r['reviewed']; g['outcomes'] += r.get('outcomes',0)
            for k, v in r['totals'].items():
                g['totals'][k] = g['totals'].get(k, 0) + v
                g['coverage'][k] = g['coverage'].get(k, 0) + r['coverage'].get(k, 0)
    for groups in result.values():
        for g in groups.values():
            g['rates'] = {k: v * 3600 / g['seconds'] for k,v in g['totals'].items()}
    return result


def format_comparisons(groups, limit=6):
    lines = []
    for kind, heading in (('presets','PRESET / GAMEPLAY CONFIGURATION AT START'),
                          ('modifiers','CONFIGURED RECONNECT MODIFIERS AT START')):
        lines.append(heading)
        ordered = sorted(groups[kind].items(), key=lambda item: (-item[1]['seconds'], item[0]))
        if not ordered:
            lines.append('No completed sessions with recorded configuration yet.')
        for key, g in ordered[:limit]:
            family, label, *version = key
            if kind == 'modifiers':
                label = label.replace('_', ' ').replace(',', ', ')
            elif version:
                label += ' [' + version[0][:8] + ']'
            lines.append(f"{family} · {label} · {g['sessions']} sessions · {g['seconds']/3600:.2f}h · {g['reviewed']} reviewed · {g['outcomes']} recorded outcomes")
            rates = [f"{name}: ~{g['rates'][k]:,.1f}/h ({g['coverage'][k]}/{g['reviewed']})" if k in g['rates'] else f'{name}: ?' for k,name in LABELS.items() if k != 'female_serum' or family=='Female Raid']
            lines.append('  ·  '.join(rates))
        if len(ordered) > limit:
            lines.append(f'{len(ordered)-limit} additional groups not shown.')
        lines.append('')
    lines.append('Local beta estimates; weighted by full session time. Configured modifiers are not proof of actual in-game modifiers. Coverage can be incomplete; not a causal comparison.')
    return '\n'.join(lines)
