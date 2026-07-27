#!/usr/bin/env python3
"""Nightly: recipient name matching survives Russian case endings (the 'Very' bug,
cp-v0.18.0). Unit-level on registry.resolve_recipient_by_name -- no Gemini, no side
effects. A caregiver saying 'для Very' must still reach the ward named 'Vera'."""
import sys
sys.path.insert(0, '/app')
import registry


def rec(cid, ok, detail=''):
    print('%s\t%s\t%s' % ('PASS' if ok else 'FAIL', cid, detail), flush=True)


R = [{'name': 'Vera'}, {'name': 'Матвей (тест)'}]


def who(s, recips=R):
    p, st = registry.resolve_recipient_by_name(recips, s)
    return (p['name'] if p else None), st


for cid, spoken, exp in [
        ('NM1', 'Very', 'Vera'), ('NM2', 'Veru', 'Vera'), ('NM3', 'Veroy', 'Vera'),
        ('NM4', 'Vere', 'Vera'), ('NM5', 'тёте Vere', 'Vera'),
        ('NM6', 'Матвею', 'Матвей (тест)'), ('NM7', 'Матвея', 'Матвей (тест)')]:
    nm, st = who(spoken)
    rec(cid, nm == exp, '%r -> %s/%s (want %s)' % (spoken, nm, st, exp))

nm, st = who('Маше')
rec('NM8', nm is None and st == 'none', 'unrelated Маше -> %s/%s (want none)' % (nm, st))

nm, st = who('Very', [{'name': 'Vera'}, {'name': 'Vera'}])
rec('NM9', st == 'ambiguous', 'two wards both Vera, spoken Very -> %s (want ambiguous, never a guess)' % st)
