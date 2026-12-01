"""Local descriptive benchmark; do not rank incomplete recordings or infer rewards."""
from collections import Counter
from .session_rates import reward_sessions, custom_family
from .reward_summary import LABELS

def summarize(events,rewards=None):
    rewards=reward_sessions(events) if rewards is None else rewards
    sessions={}
    for e in events:
        if not isinstance(e,dict) or not e.get('session'):continue
        row=sessions.setdefault(e['session'],{'starts':[],'ends':[],'outcomes':Counter()})
        if e.get('kind')=='session_started':row['starts'].append(e)
        if e.get('kind')=='session_finished':row['ends'].append(e)
        if e.get('kind') in ('mission_completed','mission_failed'):
            row['outcomes'][(e.get('family'),e['kind'])]+=1
    groups={}
    for ident,s in sessions.items():
        r=rewards.get(ident)
        if not r or not r['seconds'] or r['time_conflict'] or r['conflicts'] or len(s['starts'])!=1 or len(s['ends'])!=1:continue
        start=s['starts'][0]; fam=start.get('family'); digest=start.get('macro_digest')
        if not custom_family(fam) or not isinstance(digest,str) or len(digest)!=64:continue
        if r['family']!=fam or s['ends'][0].get('family')!=fam:continue
        if any(k[0]!=fam for k in s['outcomes']):continue
        g=groups.setdefault((fam,digest),dict(sessions=0,seconds=0.,completed=0,failed=0,reviewed=0,totals=Counter(),coverage=Counter()))
        g['sessions']+=1;g['seconds']+=r['seconds'];g['completed']+=s['outcomes'][(fam,'mission_completed')];g['failed']+=s['outcomes'][(fam,'mission_failed')]
        g['reviewed']+=r['reviewed'];g['totals'].update(r['totals']);g['coverage'].update(r['coverage'])
    return groups

def format_rows(groups):
    if not groups:return 'No finished, versioned Custom Macro sessions yet.'
    lines=[]
    for (fam,digest),g in sorted(groups.items())[:20]:
        n=g['completed']+g['failed'];h=g['seconds']/3600
        lines.append(f"{fam[7:]} · {digest[:8]} · {g['sessions']} sessions · {h:.2f}h")
        lines.append(f"Completed {g['completed']} / {n} · {g['completed']/h:.1f} completed/h"+(f" · {g['completed']/n*100:.1f}% success" if n else ''))
        lines.append(' · '.join(f"{label}: ~{g['totals'][k]/h:,.1f}/h ({g['coverage'][k]}/{n} results)" if k in g['totals'] else f'{label}: ?' for k,label in LABELS.items()))
    return '\n\n'.join(lines)
