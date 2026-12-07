"""Read-only session explorer. Keep recorded events, reward estimates and coverage
separate; do not invent data when history is incomplete or contradictory.
"""
from datetime import datetime, timedelta, timezone
from grid114.session_rates import reward_sessions, REWARD_JOURNAL_FAMILIES
from grid114.reward_summary import LABELS
import csv

COUNT_KINDS={'mission_completed':'completed','mission_failed':'failed','mission_unknown':'unknown','reconnect_completed':'reconnects','error':'errors'}


def parse_time(value):
    if not isinstance(value,str):return None
    try:
        t=datetime.fromisoformat(value.replace('Z','+00:00'))
        return t.astimezone(timezone.utc) if t.tzinfo is not None else None
    except (ValueError,TypeError,OverflowError):return None


def session_rows(events):
    events=[e for e in events if isinstance(e,dict) and isinstance(e.get('session'),str) and e['session']]
    rewards=reward_sessions(events);sessions={}
    for e in events:
        sid=e['session'];kind=e.get('kind')
        if not isinstance(kind,str):continue
        if kind not in COUNT_KINDS and kind not in ('session_started','session_finished','reward_estimate'):continue
        s=sessions.setdefault(sid,{'families':set(),'starts':set(),'ends':set(),'end_status':set(),'completed':0,'failed':0,'unknown':0,'reconnects':0,'errors':0})
        if isinstance(e.get('family'),str) and e['family']:s['families'].add(e['family'])
        if kind=='session_started':s['starts'].add(parse_time(e.get('time')))
        elif kind=='session_finished':
            s['ends'].add(parse_time(e.get('time')))
            s['end_status'].add(e.get('status') if e.get('status') in ('user_stopped','unexpected_end') else 'unknown')
        elif kind in COUNT_KINDS:s[COUNT_KINDS[kind]]+=1
    rows=[]
    for sid,s in sessions.items():
        family=next(iter(s['families'])) if len(s['families'])==1 else None
        start=next(iter(s['starts'])) if len(s['starts'])==1 else None
        end=next(iter(s['ends'])) if len(s['ends'])==1 else None
        conflict=(len(s['families'])>1 or len(s['starts'])>1 or len(s['ends'])>1 or len(s['end_status'])>1 or
                  None in s['starts'] or None in s['ends'] or (start is not None and end is not None and end<=start))
        seconds=(end-start).total_seconds() if start and end and not conflict and family else None
        quality='Conflicting records' if conflict else 'Complete' if seconds is not None else 'Incomplete history'
        reward=rewards.get(sid,{})
        if conflict: # cannot associate estimated amounts reliably with a conflicting session
            values={};coverage={};reviewed=reward.get('reviewed',0);conflicts=reward.get('conflicts',0)
        else:
            values=reward.get('totals',{});coverage=reward.get('coverage',{});reviewed=reward.get('reviewed',0);conflicts=reward.get('conflicts',0)
        rows.append(dict(id=sid,family=family,start=start,end=end,seconds=seconds,quality=quality,
                         status=next(iter(s['end_status'])) if len(s['end_status'])==1 else None,
                         completed=s['completed'],failed=s['failed'],unknown=s['unknown'],reconnects=s['reconnects'],errors=s['errors'],
                         estimates=values,coverage=coverage,reviewed=reviewed,conflicts=conflicts))
    return sorted(rows,key=lambda r:(r['start'] or r['end'] or datetime.min.replace(tzinfo=timezone.utc),r['id']),reverse=True)


def filter_rows(rows,*,family=None,days=None,complete_only=False,now=None):
    if days is not None and (type(days) is not int or not 1<=days<=3650):raise ValueError('Invalid date filter')
    now=datetime.now(timezone.utc) if now is None else now
    if days is not None and (not isinstance(now,datetime) or now.tzinfo is None):raise ValueError('Date filter requires time zone')
    cutoff=now-timedelta(days=days) if days is not None else None
    return [r for r in rows if (family is None or r['family']==family) and (not complete_only or r['quality']=='Complete') and (cutoff is None or r['start'] is not None and cutoff<=r['start']<=now)]


def aggregate(rows):
    """Recorded results across filtered rows; per-hour results only for valid closed sessions.
    Estimates summed only where present. Rate denominator includes all closed selected sessions,
    so partial coverage is explicit, not interpreted as complete earnings.
    """
    closed=[r for r in rows if r['seconds'] is not None]
    seconds=sum(r['seconds'] for r in closed);counts={k:sum(r[k] for r in rows) for k in COUNT_KINDS.values()}
    closed_completed=sum(r['completed'] for r in closed)
    totals={};coverage={};closed_totals={};closed_coverage={}
    for r in rows:
        for k,v in r['estimates'].items():
            totals[k]=totals.get(k,0)+v;coverage[k]=coverage.get(k,0)+r['coverage'].get(k,0)
            if r['seconds'] is not None:
                closed_totals[k]=closed_totals.get(k,0)+v;closed_coverage[k]=closed_coverage.get(k,0)+r['coverage'].get(k,0)
    return dict(sessions=len(rows),closed=len(closed),seconds=seconds,counts=counts,
                completion_rate=counts['completed']/(counts['completed']+counts['failed']) if counts['completed']+counts['failed'] else None,
                completed_per_hour=closed_completed*3600/seconds if seconds else None,
                estimates=totals,coverage=coverage,reviewed=sum(r['reviewed'] for r in rows),
                closed_reviewed=sum(r['reviewed'] for r in closed),closed_coverage=closed_coverage,
                reward_per_hour={k:v*3600/seconds for k,v in closed_totals.items()} if seconds else {})


def export_sessions(file,rows):
    """Anonymized CSV: no session IDs, times, custom filenames, preset names, raw
    messages, or arbitrary user-provided strings. Missing amounts are empty cells.
    """
    keys=list(LABELS);columns=['mode','history','duration_seconds','completed','failed','unknown','reconnects','errors','observer_reviewed','conflicting_estimates']
    columns += [part for k in keys for part in (k+'_estimate',k+'_observed_runs')]
    writer=csv.writer(file);writer.writerow(columns)
    for r in rows:
        mode=r['family'] if r['family'] in REWARD_JOURNAL_FAMILIES else 'Custom macro' if isinstance(r['family'],str) and r['family'].startswith('custom:') else 'Unknown'
        writer.writerow([mode,r['quality'],round(r['seconds'],3) if r['seconds'] is not None else '',r['completed'],r['failed'],r['unknown'],r['reconnects'],r['errors'],r['reviewed'],r['conflicts']]+[part for k in keys for part in (r['estimates'].get(k,''),r['coverage'].get(k,0))])
