import unittest
from dataclasses import replace
from fractions import Fraction

from engine.graph_solve import AudioEdge, Pair, TICKS_PER_SECOND, solve


FPS = 25
FRAME = TICKS_PER_SECOND // FPS


def row(item, camera=None, name=None, span=1700, **fields):
    return dict(id=item, kind="video", camera=camera or item,
                name=name or item + ".MP4", span=span, **fields)


def edge(a, b, frames, *, windows=8, ncc=.6, seconds=23, repeated_gate=True):
    return AudioEdge(a, b, Fraction(frames) * FRAME,
                     ((0, seconds * TICKS_PER_SECOND),), ncc, windows, "landmark", repeated_gate)


class GraphSolverTests(unittest.TestCase):
    def test_channel_evidence_scales_continuously_across_short_overlap_boundary(self):
        for seconds in (8, 13, 19.9, 20, 20.1, 30, 60):
            with self.subTest(seconds=seconds):
                windows=min(6,max(3,__import__('math').ceil(seconds/10)))
                span=min(20,.45*seconds)+.2
                proof=AudioEdge('a','b',0,((0,round(span*TICKS_PER_SECOND)),),
                                .3,windows,'channel_windows',True,4.,seconds)
                self.assertTrue(Pair('a','b',0,(proof,)).strong)
                for change in (dict(repeat_checked=False),dict(refined_max_residual_ms=5.01),
                               dict(windows=windows-1),dict(ncc=.219)):
                    self.assertFalse(Pair('a','b',0,(replace(proof,**change),)).strong)
    def test_consistent_triangle_solves_signed_offsets_and_anchor(self):
        rows = [row(i) for i in "abc"]
        result = solve(rows, [edge("a", "b", 30), edge("b", "c", -45),
                              edge("c", "a", 15)], FPS, anchor="b")
        self.assertEqual(result.positions, {"a": 15, "b": 45, "c": 0})
        self.assertEqual(set(result.component_by_item.values()), {result.main_component})
        self.assertEqual({e.grade for e in result.used}, {"corroborated"})
        self.assertFalse(result.dropped)

    def test_triangle_drops_edge_off_by_50_frames(self):
        result = solve([row(i) for i in "abc"], [
            edge("a", "b", 10), edge("b", "c", 20), edge("a", "c", 80, ncc=.4)
        ], FPS)
        self.assertEqual(result.positions, {"a": 0, "b": 10, "c": 30})
        self.assertEqual([(e.a, e.b, e.reason) for e in result.dropped],
                         [("a", "c", "inconsistent_triangle")])
        self.assertEqual({e.grade for e in result.used}, {"strong-single"})

    def test_triangle_votes_remove_strong_outlier_before_weaker_correct_edges(self):
        good = [edge("a", "c", 10, ncc=.41), edge("c", "b", 20, ncc=.41),
                edge("a", "d", 15, ncc=.41), edge("d", "b", 15, ncc=.41)]
        result = solve([row(i) for i in "abcd"], [*good, edge("a", "b", 80, windows=20)], FPS)
        self.assertEqual([(d.a, d.b) for d in result.dropped], [("a", "b")])
        self.assertEqual(len(result.used), 4)
        self.assertEqual(result.positions, {"a": 0, "b": 30, "c": 10, "d": 15})

    def test_contradictory_signed_observations_drop_entire_pair(self):
        result = solve([row("a"), row("b")], [
            edge("a", "b", 8), edge("b", "a", Fraction(-17, 2)), edge("a", "b", 24)
        ], FPS)
        self.assertFalse(result.used)
        self.assertEqual([(e.reason, len(e.observations)) for e in result.dropped], [("conflicted", 3)])

    def test_median_keeps_subframe_offsets_and_quantizes_once(self):
        result = solve([row("a"), row("b")], [
            edge("a", "b", Fraction(21, 4)), edge("b", "a", Fraction(-23, 4))
        ], FPS)
        self.assertEqual(result.used[0].pair.offset_frames, Fraction(11, 2))
        self.assertEqual(result.positions["b"], 6)

    def test_same_camera_overlap_discards_weakest_implicated_edge(self):
        result = solve([row("a", "camera1"), row("b"), row("c", "camera1")], [
            edge("a", "b", 90), edge("b", "c", 80, ncc=.42)
        ], FPS)
        self.assertEqual([(d.a, d.b, d.reason) for d in result.dropped],
                         [("b", "c", "camera_overlap")])
        self.assertNotEqual(result.component_by_item["a"], result.component_by_item["c"])
        self.assertEqual(result.positions["b"] - result.positions["a"], 90)

    def test_contiguous_file_numbers_cannot_be_reversed(self):
        result = solve([row("a", "1", "C001.MP4"), row("b"), row("c", "1", "C002.MP4")], [
            edge("a", "b", -1000), edge("b", "c", -1000, ncc=.41)
        ], FPS)
        self.assertEqual(result.dropped[0].reason, "camera_source_order")
        self.assertGreaterEqual(result.positions["c"], result.positions["a"] + 1700)

    def test_chain_propagates_and_disjoint_groups_keep_separate_intervals(self):
        result = solve([row(i) for i in "abcde"], [
            edge("a", "b", -20), edge("b", "c", 5), edge("d", "e", 12)
        ], FPS, trusted_clocks={"a": 60, "d": 1}, anchor="a")
        p = result.positions
        self.assertEqual((p["b"] - p["a"], p["c"] - p["a"], p["e"] - p["d"]), (-20, -15, 12))
        self.assertEqual([c.items for c in result.components], [("d", "e"), ("a", "b", "c")])
        self.assertEqual(result.components[0].end_frame, result.components[1].start_frame)
        self.assertEqual(result.main_component, 1)

    def test_strong_single_requires_all_gates_on_same_observation(self):
        result = solve([row("a"), row("b")], [
            edge("a", "b", 6, repeated_gate=False),
            edge("a", "b", 6, windows=5),
            edge("a", "b", 6, ncc=.39),
            edge("a", "b", 6, seconds=19),
        ], FPS)
        self.assertEqual(result.dropped[0].reason, "insufficient_independent_evidence")
        self.assertFalse(result.used)

    def test_refined_fullspan_strong_single_uses_refinement_gates(self):
        refined = replace(edge("a", "b", 6, windows=3, seconds=20, ncc=.15),
                          method="fullspan-refined", refined_max_residual_ms=8.)
        rows = [row("a"), row("b")]
        self.assertEqual(solve(rows, [refined], FPS).used[0].grade, "strong-single")
        for change in (dict(repeat_checked=False), dict(windows=2),
                       dict(refined_max_residual_ms=8.01), dict(refined_max_residual_ms=None),
                       dict(support_ticks=((0, 19*TICKS_PER_SECOND),))):
            with self.subTest(change=change):
                self.assertFalse(solve(rows, [replace(refined, **change)], FPS).used)

    def test_sparse_solve_rejects_inconsistent_long_loop(self):
        ids = [f"v{i:02}" for i in range(34)]
        edges = [edge(a, b, 2) for a, b in zip(ids, ids[1:])]
        edges.append(edge(ids[0], ids[-1], 116, ncc=.41))
        result = solve([row(i) for i in ids], edges, FPS)
        self.assertEqual(result.dropped[0].reason, "residual_exceeds_frame")
        self.assertEqual(result.dropped[0].b, ids[-1])
        self.assertEqual(result.positions[ids[-1]], 66)

    def test_cross_component_source_cycle_is_split(self):
        rows = [row("a", "cam1", "C001.MP4"), row("b", "cam1", "C002.MP4"),
                row("c", "cam2", "R001.MP4"), row("d", "cam2", "R002.MP4")]
        result = solve(rows, [edge("a", "d", 0), edge("b", "c", 5, ncc=.42)], FPS)
        self.assertEqual(result.dropped[0].reason, "component_source_order_cycle")
        self.assertEqual(result.dropped[0].a, "b")
        self.assertLess(result.positions["a"], result.positions["b"])
        self.assertLess(result.positions["c"], result.positions["d"])

    def test_timeline_can_keep_unresolved_clip_between_matched_same_camera_takes(self):
        rows = [row("a", "cam", "C001.MP4"), row("b", "cam", "C002.MP4"),
                row("c", "cam", "C003.MP4"), row("ref", "other", span=4000)]
        observations = [edge("ref", "a", 0), edge("ref", "c", 2000)]
        result = solve(rows, observations, FPS, pack_source_order=False)
        self.assertEqual(len(result.used), 2)
        self.assertEqual(result.positions["c"]-result.positions["a"], 2000)
        self.assertNotEqual(result.component_by_item["b"], result.component_by_item["a"])
        self.assertFalse(result.deferred_component_order)

    def test_packed_layout_never_reverses_numbering_even_if_it_must_split_a_component(self):
        # Numbering is a hard rule: b (C002) has no room between a and c, so the weakest link
        # between them is dropped rather than letting b land after c.
        rows = [row("a", "cam", "C001.MP4"), row("b", "cam", "C002.MP4"),
                row("c", "cam", "C003.MP4"), row("ref", "other", span=4000)]
        result = solve(rows, [edge("ref", "a", 0), edge("ref", "c", 2000)], FPS)
        self.assertEqual(len(result.used), 1)
        self.assertTrue(result.positions["a"] + 1700 <= result.positions["b"])
        self.assertTrue(result.positions["b"] + 1700 <= result.positions["c"])
        self.assertEqual([d.reason for d in result.dropped], ["camera_source_order"])

    def test_disjoint_takes_cannot_be_both_marked_placed_by_one_edge(self):
        result = solve([row("a"), row("b")], [edge("a", "b", 1800)], FPS)
        self.assertEqual(result.dropped[0].reason, "no_picture_overlap")
        self.assertFalse(result.used)

    def test_interleaved_clip_stays_between_its_own_cameras_neighbours(self):
        # Formerly the main component was protected and the clip landed after it (numbering
        # reversed). Numbering wins now: the weakest main link is dropped to make room.
        rows = [row("a", "1", "C010.MP4", 1000), row("b", "1", "C050.MP4", 1000),
                row("x", "2", "R005.MP4", 1000), row("y", "2", "R060.MP4", 1000),
                row("f", "1", "C030.MP4", 1000), row("g", "3", "T001.MP4", 1000)]
        main = [edge("a", "x", 500), edge("x", "b", 700), edge("b", "y", 500)]
        for anchor in (None, "a"):
            result = solve(rows, [*main, edge("f", "g", 0, windows=30)], FPS, anchor=anchor)
            p = result.positions
            self.assertLessEqual(p["a"] + 1000, p["f"])
            self.assertLessEqual(p["f"] + 1000, p["b"])
            self.assertLess(p["x"], p["y"])
            self.assertEqual(len(result.used), 2)
            self.assertEqual([(d.a, d.b) for d in result.camera_rejections["camera_source_order"]], [("a", "x")])

    def test_lone_clip_floats_into_the_gap_between_its_cameras_neighbours(self):
        # Two aligned takes leave room for the intervening take without splitting the group.
        rows = [row("first", "A", "A0010.MP4", 1200), row("middle", "A", "A0011.MP4", 500),
                row("last", "A", "A0040.MP4", 1300), row("ref", "B", "B0001.MP4", 8000)]
        edges = [edge("ref", "first", 400, ncc=.5), edge("ref", "last", 3300, ncc=.5)]
        for anchor in (None, "ref"):
            result = solve(rows, edges, FPS, anchor=anchor)
            p = result.positions
            self.assertEqual(p["last"] - p["first"], 2900)
            self.assertEqual(p["middle"], p["first"] + 1200)
            self.assertLessEqual(p["middle"] + 500, p["last"])
            self.assertEqual(len(result.used), 2)
            self.assertFalse(result.dropped)

    def test_three_window_single_edge_is_left_to_the_dense_retest_not_cut_by_ncc(self):
        # 19d refused these by NCC < 0.15, which also refused correct edges (and kept a wrong
        # one at 0.13). The solver is pure again: NCC does not decide; engine.dense_retest
        # re-measures such edges (tests/test_dense_retest.py) before they are accepted.
        rows = [row("a"), row("b")]
        weak = replace(edge("a", "b", 2.5, windows=3, ncc=.10, seconds=30),
                       method="fullspan-refined", refined_max_residual_ms=1.)
        result = solve(rows, [weak], FPS)
        self.assertEqual(["strong-single"], [u.grade for u in result.used])
        two = replace(weak, windows=2)
        self.assertFalse(solve(rows, [two], FPS).used)                       # fewer than three windows: still no

    def test_direct_pair_keeps_its_own_rounding_with_or_without_a_recorder(self):
        rows = [row("a", "A"), row("b", "B"), dict(id="rec", kind="audio", camera="rec", name="Z.WAV", span=20000)]
        direct = replace(edge("a", "b", Fraction(3001, 10), windows=9, ncc=.7), method="fullspan-refined",
                         refined_max_residual_ms=1.)
        # The recorder's far microphone puts b a frame later than the direct edge does.
        recorder = [replace(edge("rec", "a", Fraction(50045, 100), windows=3, ncc=.3), method="anchor-refined",
                            refined_max_residual_ms=1.),
                    replace(edge("rec", "b", Fraction(80099, 100), windows=3, ncc=.3), method="anchor-refined",
                            refined_max_residual_ms=1.)]
        plain = solve(rows[:2], [direct], FPS)
        joint = solve(rows, [direct, *recorder], FPS, anchor="rec")
        self.assertEqual(plain.positions["b"] - plain.positions["a"], 300)
        self.assertEqual(joint.positions["b"] - joint.positions["a"], 300)
        self.assertEqual(len(joint.used), 3)


if __name__ == "__main__":
    unittest.main()
