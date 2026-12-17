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
