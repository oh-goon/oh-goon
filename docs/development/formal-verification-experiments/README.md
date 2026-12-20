# Historical bounded-model research source

Each Python block preserves the source of one historical experiment from commit `6531052524760dd264f73e6e5137a90eab5d83a4`. Use the [recorded digests and reproduction instructions](../FORMAL_VERIFICATION_HANDOFF.md#reproduced-experimental-evidence) to check these listings independently of branch history. Native conformance remains outstanding.

## custody_model.py

Original Git blob: `a3cb1e4298e0e2520769361e5f8bf7e2b20f9661`.

```python
from itertools import product
from collections import Counter

# Abstract writer cut: each field is a separately observed predicate.
FIELDS = ('unclaimed', 'exact_lease', 'fresh_pid', 'fresh_session',
          'birth_known', 'live', 'not_cancelled', 'queued',
          'resource_matches', 'identity_stable')

def claim(observations, omit=None):
    return all(value for name, value in zip(FIELDS, observations) if name != omit)

def oracle(observations):
    return observations == (True,) * len(FIELDS)

def run():
    cases = list(product((False, True), repeat=len(FIELDS)))
    assert all(claim(c) == oracle(c) for c in cases)
    accepted = sum(map(claim, cases))
    assert accepted == 1
    mutations = {field: sum(claim(c, field) != oracle(c) for c in cases) for field in FIELDS}
    assert all(n == 1 for n in mutations.values())
    # After an accepted claim, original unclaimed/exact predecessor predicates are false.
    replay = (False, False) + (True,) * (len(FIELDS)-2)
    assert not claim(replay)
    assert not claim(replay, 'unclaimed')
    assert not claim(replay, 'exact_lease')
    print({'cases': len(cases), 'accepted': accepted, 'rejected': len(cases)-accepted,
           'mutations': mutations, 'replay_rejected': True})

if __name__ == '__main__':
    run()
```

## custody_state_model.py

Original Git blob: `80460bed33cf0985ed12eca182cb274605bcfbdf`.

```python
"""Bounded abstract custody experiment; not OH-Goon implementation conformance."""
from dataclasses import dataclass, replace
from itertools import product
import json

@dataclass(frozen=True)
class Owner:
    pid: int
    session: int
    birth: int

@dataclass(frozen=True)
class Lease:
    run: int
    token: int
    owner: Owner
    phase: str = 'unclaimed'
    cancelled: bool = False


def claim(current, ticket, worker, live, observed, omit=None):
    guards = {'exact': current == ticket, 'phase': current.phase == 'unclaimed',
              'cancel': not current.cancelled, 'pid': worker.pid != current.owner.pid,
              'session': worker.session != current.owner.session,
              'live': live is True, 'birth': worker.birth > 0,
              'stable': worker == observed}
    if all(v for k,v in guards.items() if k != omit):
        return replace(current, owner=worker, phase='worker')
    return None


def run():
    a=Owner(1,1,1)
    initial=Lease(1,1,a)
    workers=[Owner(*x) for x in product((1,2),(1,2),(0,1,2))]
    tickets=[initial,replace(initial,run=2),replace(initial,token=2),replace(initial,owner=Owner(1,1,2))]
    states=[replace(initial,phase=p,cancelled=c) for p,c in product(('unclaimed','worker','recovery'),(False,True))]
    cases=list(product(states,tickets,workers,(True,False,None),workers))
    accepted=0
    for s,t,w,l,o in cases:
        result=claim(s,t,w,l,o)
        if result is not None:
            accepted+=1
            assert s==initial and t==initial and w.pid==2 and w.session==2 and w.birth in (1,2) and l is True and o==w
            assert (result.run,result.token)==(s.run,s.token) and result.owner!=s.owner
            assert claim(result,t,w,l,o) is None
    assert accepted==2
    # Explicit independently specified witnesses for each omitted guard.
    b=Owner(2,2,1)
    witnesses={'exact':(initial,tickets[1],b,True,b),
      'phase':(states[2],states[2],b,True,b),
      'cancel':(states[1],states[1],b,True,b),
      'pid':(initial,initial,Owner(1,2,1),True,Owner(1,2,1)),
      'session':(initial,initial,Owner(2,1,1),True,Owner(2,1,1)),
      'live':(initial,initial,b,None,b),
      'birth':(initial,initial,Owner(2,2,0),True,Owner(2,2,0)),
      'stable':(initial,initial,b,True,Owner(2,2,2))}
    for guard,args in witnesses.items():
        assert claim(*args) is None and claim(*args,omit=guard) is not None,guard
    # Sequential linearization orders, not real concurrent transactions.
    pairs=0
    for first,second in product(workers,repeat=2):
        r=claim(initial,initial,first,True,first)
        q=claim(r or initial,initial,second,True,second)
        assert not (r is not None and q is not None)
        pairs+=1
    print(json.dumps(dict(cases=len(cases),accepted=accepted,rejected=len(cases)-accepted,mutation_witnesses=len(witnesses),ordered_claim_pairs=pairs),sort_keys=True))

if __name__=='__main__': run()
```

## step_isolation_model.py

Original Git blob: `1d23883546e2283963e301a942e1eac21ac3afcf`.

```python
"""Finite abstract Step isolation experiment; not native conformance or Lean proof."""
from itertools import product
import json

# Resource identities include run and kind; each step has its own secret/tool.
RES = ((0,'secret',0),(0,'secret',1),(0,'tool',0),(0,'tool',1),(1,'secret',0))
SETS = [frozenset(r for i,r in enumerate(RES) if mask & (1<<i)) for mask in range(32)]

def grant(run, inventory, permission, mutation=None):
    return frozenset(r for r in RES if (r[0]==run or mutation=='scope')
                     and (r in inventory or mutation=='inventory')
                     and (r in permission or mutation=='permission'))

def observe(allowed, values, mutation=None):
    return tuple((r,values[r]) for r in RES if r[1]=='secret' and (r in allowed or mutation=='observation'))

def run():
    cases=accepted=0
    mutations={k:0 for k in ('scope','inventory','permission')}
    for scope,inv,perm in product(range(2),SETS,SETS):
        expected=frozenset(r for r in inv.intersection(perm) if r[0]==scope)
        actual=grant(scope,inv,perm)
        assert actual==expected
        cases+=1; accepted+=bool(actual)
        for k in mutations:
            if grant(scope,inv,perm,k)-expected: mutations[k]+=1
    pairs=leaks=mutant_leaks=0
    secrets=[r for r in RES if r[1]=='secret']
    for allowed in SETS:
        for a,b in product(product(range(2),repeat=3),repeat=2):
            x=dict(zip(secrets,a)); y=dict(zip(secrets,b))
            if any(x[r]!=y[r] for r in secrets if r in allowed): continue
            pairs+=1
            leaks+=observe(allowed,x)!=observe(allowed,y)
            mutant_leaks+=observe(allowed,x,'observation')!=observe(allowed,y,'observation')
    assert leaks==0 and mutant_leaks>0 and all(mutations.values())
    assert grant(0,frozenset(RES),frozenset({RES[0],RES[2]}))==frozenset({RES[0],RES[2]})
    print(json.dumps(dict(grant_cases=cases,nonempty_grants=accepted,mutation_counterexamples=mutations,observation_pairs=pairs,leaks=leaks,observation_mutant_leaks=mutant_leaks),sort_keys=True))
if __name__=='__main__': run()
```

## temporal_isolation_model.py

Original Git blob: `75417a1f7231cc807a0d15b3f47bf352a724811e`.

```python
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
```

## transitive_isolation_model.py

Original Git blob: `53db7eebce603fe4d31e448fed3a08b2b11ca6fa`.

```python
"""Bounded verification-only information propagation; synthetic policy, not OH-Goon."""
from itertools import product
import json

# A may disclose to B; B may send public data to C, not A's secret.
EVENTS = ('ab', 'bc', 'ac', 'public_b', 'read_c')

def trace(events, secret, allow_c=False, mutation=''):
    b = set(); c = set(); observations = []
    for event in events:
        if event == 'ab':
            b.add(('secret', secret))
        elif event == 'public_b':
            b.add(('public', 7))
        elif event == 'bc':
            c.update((label, value) for label, value in b
                     if label == 'public' or allow_c or mutation == 'hop_only')
        elif event == 'ac' and (allow_c or mutation == 'direct'):
            c.add(('secret', secret))
        elif event == 'read_c':
            observations.append(tuple(sorted(c)))
        if mutation == 'strip_label' and event == 'ab':
            b = {('public', value) for _, value in b}
    return tuple(observations)

def oracle(events, secret, allow_c):
    observations = []
    for i, event in enumerate(events):
        if event != 'read_c':
            continue
        prefix = events[:i]
        public = any(e == 'bc' and 'public_b' in prefix[:j] for j,e in enumerate(prefix))
        private = allow_c and ('ac' in prefix or any(e == 'bc' and 'ab' in prefix[:j] for j,e in enumerate(prefix)))
        observations.append(tuple(([('public', 7)] if public else []) + ([('secret', secret)] if private else [])))
    return tuple(observations)

def run():
    cases = pairs = 0
    mutations = dict.fromkeys(('hop_only','direct','strip_label'), 0)
    leaks = dict.fromkeys(mutations, 0)
    for n in range(7):
        for events in product(EVENTS, repeat=n):
            for allow_c in (False, True):
                for secret in (0,1):
                    expected = oracle(events, secret, allow_c)
                    assert trace(events, secret, allow_c) == expected
                    cases += 1
                    for m in mutations:
                        mutations[m] += trace(events, secret, allow_c, m) != expected
                if not allow_c:
                    assert trace(events, 0) == trace(events, 1)
                    pairs += 1
                    for m in mutations:
                        leaks[m] += trace(events,0,False,m) != trace(events,1,False,m)
    assert all(mutations.values()) and all(leaks.values())
    assert trace(('ab','bc','read_c'),1) == ((),)
    assert trace(('public_b','bc','read_c'),1) == ((('public',7),),)
    assert trace(('ab','bc','read_c'),1,True) == ((('secret',1),),)
    print(json.dumps(dict(cases=cases,noninterference_pairs=pairs,oracle_counterexamples=mutations,leaking_pairs=leaks),sort_keys=True))
if __name__ == '__main__':
    run()
```
