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
