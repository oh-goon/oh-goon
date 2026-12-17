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
