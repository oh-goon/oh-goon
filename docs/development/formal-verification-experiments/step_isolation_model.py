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
