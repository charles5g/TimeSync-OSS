import random
import unittest
from fractions import Fraction

from engine.settle import join_cuts, settle

FPS = Fraction(25)


def clip(camera, start, span, file=None, ip=0, clock=None, kind="video"):
    return dict(camera=camera, start=start, span=span, file=file or f"{camera}{start}", ip=ip, clock=clock, kind=kind)


def clashes(clips, at):
    out, last = 0, {}
    for k in sorted((k for k in clips if clips[k]["kind"] == "video"), key=lambda k: at[k]):
        camera = clips[k]["camera"]
        out += last.get(camera, at[k]) > at[k]
        last[camera] = max(last.get(camera, 0), at[k] + clips[k]["span"])
    return out


class SettleTests(unittest.TestCase):
    def test_a_later_group_waits_for_the_camera_to_be_free(self):
        # The second group starts too early on the other camera. Its last take must wait.
        clips = dict(first=clip("s", 0, 400), second=clip("s", 400, 200),
                     third=clip("s", 600, 500), last=clip("s", 1300, 300),
                     side1=clip("w", 200, 180), side2=clip("w", 380, 240))
        at = settle(clips, [dict(first=0, side1=250), dict(side2=0, last=75)], FPS)
        self.assertEqual(0, clashes(clips, at))
        self.assertEqual(sorted(at, key=at.get)[:1], ["first"])
        self.assertLess(at["third"], at["last"])
        self.assertEqual(75, at["last"] - at["side2"])
        self.assertEqual(250, at["side1"] - at["first"])

    def test_clocks_order_clips_of_different_cameras(self):
        clips = dict(a1=clip("a", 0, 100, clock=0.), a2=clip("a", 100, 100, clock=10.), b1=clip("b", 0, 50, clock=5.),
                     b2=clip("b", 50, 50, clock=20.))
        clips.update(x=clip("a", 200, 30, clock=30.), y=clip("b", 100, 30, clock=30.))
        at = settle(clips, [dict(x=0, y=0)], FPS)
        self.assertEqual(dict(a1=0, b1=100, a2=150, b2=250, x=300, y=300), at)

    def test_empty_stretches_and_an_untouched_timeline_stay(self):
        clips = dict(a=clip("a", 0, 100), b=clip("a", 100, 50), c=clip("a", 400, 50), d=clip("b", 300, 50))
        self.assertEqual({k: c["start"] for k, c in clips.items()}, settle(clips, [], FPS))

    def test_cuts_of_one_file_keep_their_spacing(self):
        clips = dict(p1=clip("s", 6735, 435, "f", 0), p2=clip("s", 7170, 186, "f", 435), p3=clip("s", 7356, 204, "f", 621),
                     w=clip("w", 6672, 638))
        groups = join_cuts(clips, [dict(p3=466, w=0)])
        self.assertEqual([dict(p3=466, w=0, p1=-155, p2=280)], groups)
        at = settle(clips, groups, FPS)
        self.assertEqual((435, 621), (at["p2"] - at["p1"], at["p3"] - at["p1"]))
        # Nothing of the file was measured, or one piece used twice: hands off.
        self.assertEqual([], join_cuts(clips, []))
        clips["again"] = clip("s", 9000, 204, "f", 621)
        self.assertNotIn("again", join_cuts(clips, [dict(p3=466, w=0)])[0])

    def test_one_frame_of_rounding_is_not_an_overlap(self):
        clips = dict(a=clip("a", 0, 100), b=clip("a", 100, 100), w=clip("w", 0, 200))
        self.assertEqual(100, settle(clips, [dict(a=0, b=99, w=0)], FPS)["b"])

    def test_sound_follows_its_group_and_never_pushes_a_camera(self):
        clips = dict(a=clip("a", 0, 100), b=clip("a", 100, 100), r=clip("r", 9000, 5000, kind="audio"),
                     x=clip("r", 50, 100, kind="audio"))
        at = settle(clips, [dict(a=200, r=0)], FPS)
        self.assertEqual(dict(r=0, a=200, b=300, x=50), at)

    def test_no_camera_ever_overlaps_itself(self):
        # Random shoots, laid out in order or shuffled, some pairs measured, some orders contradictory.
        for seed in range(150):
            rng, clips, truth = random.Random(seed), {}, {}
            for camera in "abc"[:rng.randint(2, 3)]:
                t = rng.randint(0, 300)
                for n in range(rng.randint(3, 25)):
                    span = rng.randint(10, 400)
                    truth[camera + str(n)] = t
                    clips[camera + str(n)] = clip(camera, t, span, clock=t / 25)
                    t += span + rng.randint(0, 300)
            keys = list(clips)
            if seed % 2:
                rng.shuffle(keys)
            lay = 0
            for k in keys:
                clips[k]["start"], lay = lay, lay + clips[k]["span"]
                if seed % 3 == 0:
                    clips[k]["clock"] = None
            pool, groups = list(keys), []
            rng.shuffle(pool)
            while len(pool) > 6:
                members = [pool.pop() for _ in range(rng.randint(2, 4))]
                groups.append({k: truth[k] for k in members})
            at = settle(clips, groups, FPS)
            if not groups:
                continue
            self.assertEqual(0, clashes(clips, at), seed)
            self.assertGreaterEqual(min(at.values()), 0)
            for g in groups:
                self.assertEqual(1, len({at[k] - v for k, v in g.items()}), seed)
            if seed % 3:                             # clocks known: every camera runs in shooting order
                for camera in "abc":
                    order = sorted((k for k in clips if k[0] == camera), key=truth.get)
                    self.assertEqual(order, sorted(order, key=at.get), seed)


if __name__ == "__main__":
    unittest.main()
