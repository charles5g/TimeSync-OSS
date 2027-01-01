import unittest

from engine.audit import fresh_positions
from engine.cache import RATE,WIDTH,centers
from engine.review import describe_spans,unused
from engine.solve import VALIDATION


class ReviewChecks(unittest.TestCase):
    def test_disjoint_windows(self):
        for seconds in [90, 120, 212, 470, 1155, 1449]:
            n=seconds*RATE
            row=dict(audio=[None]*4+[n])
            history=centers(row)+fresh_positions(row)+[round(f*n)-WIDTH//2 for f in VALIDATION]
            for start in unused(row):
                self.assertTrue(0<=start<=n-WIDTH)
                self.assertTrue(all(abs(start-x)>=WIDTH for x in history))
                history.append(start)

    def test_union_does_not_bridge_camera_gaps(self):
        r=describe_spans([(-5,11),(10,20),(30,70),(70,110)],100)
        self.assertEqual(r['uncovered_samples'],[[20,30]])
        self.assertAlmostEqual(r['overlap_fraction'],.9)
        self.assertEqual(describe_spans([],100)['uncovered_samples'],[[0,100]])
