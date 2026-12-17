"""Finite verification-only model; not OH-Goon runtime or native proof."""
from dataclasses import dataclass, replace
from itertools import product
import json

@dataclass(frozen=True)
class State:
    time: int = 0
    revoked: bool = False
    disclosed: bool = False

EVENTS = ('tick','revoke','release','read')

def step(s, event, secret, authorized, mutation=''):
    if event == 'tick': return replace(s,time=s.time+1), None
    if event == 'revoke': return replace(s,revoked=True), None
    if event == 'release':
        allowed = (authorized or mutation=='disclosure') and (not s.revoked or mutation=='revocation') and (s.time<2 or mutation=='expiry')
        return replace(s,disclosed=s.disclosed or allowed), None
    return s, secret if s.disclosed or mutation=='read' else None

def trace(events, secret, authorized, mutation=''):
    s=State(); observations=[]
    for e in events:
        s,out=step(s,e,secret,authorized,mutation)
        if e=='read': observations.append(out)
    return tuple(observations)

def oracle(events, secret, authorized):
    # Prefix history oracle: a read may reveal only after a valid release.
    result=[]
    for i,e in enumerate(events):
        if e!='read': continue
        released=any(authorized and x=='release' and 'revoke' not in events[:j] and events[:j].count('tick')<2 for j,x in enumerate(events[:i]))
        result.append(secret if released else None)
    return tuple(result)

def run():
    cases=pairs=0; mutations=dict.fromkeys(('disclosure','revocation','expiry','read'),0)
    for n in range(7):
        for events in product(EVENTS,repeat=n):
            for authorized in (False,True):
                for secret in (0,1):
                    expected=oracle(events,secret,authorized)
                    assert trace(events,secret,authorized)==expected
                    cases+=1
                    for m in mutations:
                        mutations[m]+=trace(events,secret,authorized,m)!=expected
                if all(x is None for x in oracle(events,0,authorized)):
                    assert trace(events,0,authorized)==trace(events,1,authorized)
                    pairs+=1
    assert all(mutations.values())
    assert trace(('release','revoke','read'),1,True)==(1,) # prior disclosure cannot be undone
    assert trace(('revoke','release','read'),1,True)==(None,)
    print(json.dumps(dict(cases=cases,noninterference_pairs=pairs,mutations=mutations),sort_keys=True))
if __name__=='__main__': run()
