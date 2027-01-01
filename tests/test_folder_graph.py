from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.folder_graph import _close_triangles, _expand_fullspan, as_audio_edge, graph_receipt, render_blocks, solve_folder
from engine.graph_solve import AudioEdge
from engine.timeline_graph import audio_edge as timeline_audio_edge
from engine.landmark_pairs import source_match
from engine.manual_sync import RATE, TICKS_PER_SAMPLE
from export.folder_sync import mark_review_media
from export.manual_timeline import TICKS, chronology_export


class FolderGraphTests(unittest.TestCase):
    fps = Fraction(60000, 1001)

    def edge(self, a, b, a_start, b_start, lag):
        rows = {k: dict(id=k, kind="video", camera=k, name=k, span=60000)
                for k in (a,b)}
        match = source_match(dict(origin_id=a, window_offset=a_start),
                             dict(origin_id=b, window_offset=b_start),
                             (lag, [(6000, 40000)], .5, 8))
        return as_audio_edge(match,rows,self.fps)

    def test_full_clip_start_from_later_item_window(self):
        # An 18.5 s lag at a 26 s item offset puts the item 7.5 s before the reference.
        e = self.edge("reference", "item", 0, 26, 18 * RATE + RATE // 2)
        self.assertEqual(e.offset_ticks, -(7 * RATE + RATE // 2) * TICKS_PER_SAMPLE)
        self.assertEqual(round(e.offset_ticks * self.fps / (RATE * TICKS_PER_SAMPLE)), -450)
        self.assertEqual(e.support_ticks[0][0], (26 * RATE + 6000) * TICKS_PER_SAMPLE)

    def test_full_clip_start_from_later_reference_window(self):
        e = self.edge("reference", "item", 34, 0, -(3 * RATE + RATE // 4))
        self.assertEqual(e.offset_ticks, (30 * RATE + 3 * RATE // 4) * TICKS_PER_SAMPLE)
        self.assertEqual(e.support_ticks[0][0], 6000 * TICKS_PER_SAMPLE)

    def test_folder_graph_keeps_short_independently_verified_pair_and_rejects_coarse(self):
        rows=[dict(id=k,kind="video",camera=k,name=k,span=175,lane=i) for i,k in enumerate("abc")]
        tick=254016000000
        match=dict(referenceId="a",itemId="b",relativeStartTicks=str(tick//4),
                   verifiedItemRanges=[["0",str(5*tick)]],score=.99,validWindows=5)
        rejected=dict(match,itemId="c",waveformEvidence={"mode":"full_range_coarse_fallback"})
        result=solve_folder(rows,[match,rejected],25,"a",{})
        self.assertEqual(result.positions,{"a":0,"b":6,"c":181})
        self.assertEqual(graph_receipt(result)["grades"],{"strong-single":1})
        blocks=render_blocks(rows,result,{})
        self.assertEqual([n for n,_ in blocks],[6,169,6,175])

    def test_project_evidence_has_one_ncc_floor_and_requires_unique_coarse_lag(self):
        rows=[dict(id=k,kind="video",camera=k,name=k,span=1800,lane=i) for i,k in enumerate("ab")]
        tick=254016000000
        detail=dict(mode="project_window_ncc",coarseWindows=5,competingWindows=0,
                    refinedSpanMs=10,refinedItemRanges=[[0,4*tick],[12*tick,16*tick],[22*tick,26*tick]])
        match=dict(referenceId="a",itemId="b",relativeStartTicks=str(tick),score=.084,validWindows=3,
                   waveformEvidence=detail)
        self.assertFalse(solve_folder(rows,[match],25,"a",{}).used)
        match["score"] = .085
        self.assertEqual(len(solve_folder(rows,[match],25,"a",{}).used),1)
        detail["competingWindows"] = 4
        self.assertFalse(solve_folder(rows,[match],25,"a",{}).used)

    def test_partitioned_evidence_keeps_graph_threshold_and_rejects_reused_windows(self):
        rows=[dict(id=k,kind="video",camera=k,name=k,span=750,lane=i) for i,k in enumerate("ab")]
        tick=254016000000
        match=dict(referenceId="a",itemId="b",relativeStartTicks="0",score=.39,validWindows=6,
                   waveformEvidence=dict(mode="channel_partitioned",discoveryWindows=3,holdoutWindows=3),
                   verifiedItemRanges=[[str(i*5*tick),str((i*5+1)*tick)] for i in range(6)])
        self.assertFalse(solve_folder(rows,[match],25,"a",{}).used)
        match["score"] = .4
        self.assertTrue(solve_folder(rows,[match],25,"a",{}).used)
        self.assertTrue(timeline_audio_edge(match, "local").repeat_checked)
        match["verifiedItemRanges"][1] = match["verifiedItemRanges"][0]
        self.assertIsNone(as_audio_edge(match,{row["id"]:row for row in rows},25))
        self.assertFalse(timeline_audio_edge(match, "local").repeat_checked)

    def test_unpartitioned_channel_match_is_review_only_without_corroboration(self):
        rows=[dict(id=k,kind="video",camera=k,name=k,span=750,lane=i) for i,k in enumerate("ab")]
        tick=254016000000
        match=dict(referenceId="a",itemId="b",relativeStartTicks=str(tick),score=.38,validWindows=5,
                   waveformEvidence=dict(mode="channel_windows",referenceChannel=0,itemChannel=1),
                   verifiedItemRanges=[["0",str(25*tick)]])
        result=solve_folder(rows,[match],25,"a",{})
        self.assertFalse(result.used)
        self.assertFalse(result.dropped)  # Missing per-window proof cannot become an edge.

    def test_short_channel_edge_requires_valid_nonoverlapping_consistent_probes(self):
        tick=254016000000
        rows=[dict(id=k,kind="video",camera=k,name=k,span=span,lane=i,
                   seed={"inPoint":"0"}) for i,(k,span) in enumerate((("a",350),("b",325)))]
        windows=[dict(reference=[str((p+1)*tick),str((p+2)*tick)],
                      item=[str(p*tick),str((p+1)*tick)],score=.33) for p in (4,7,10)]
        match=dict(referenceId="a",itemId="b",relativeStartTicks=str(tick),score=.33,validWindows=3,
                   waveformEvidence=dict(mode="channel_windows",referenceChannel=0,itemChannel=1,
                                         discoveryReferenceId="a",discoveryItemId="b",matchedWindows=windows),
                   verifiedItemRanges=[[str(4*tick),str(11*tick)]])
        self.assertEqual(len(solve_folder(rows,[match],25,"a",{}).used),1)
        windows[1]["item"]=windows[0]["item"]
        self.assertIsNone(as_audio_edge(match,{r["id"]:r for r in rows},25))

    def test_fullspan_nominates_by_clock_and_respects_shared_budget(self):
        def video(key, start, camera=None):
            return dict(id=key,kind="video",camera=camera or key,name=key,span=1500,
                        path=Path(key),capture=start,trim_seconds=0,disabled=False,info={"audio":True})
        rows = [video("a",0), video("b",2400), video("c",5000), video("d",1,"a")]
        clocks = {"a": 0, "b": 5}
        result = solve_folder(rows,[],25,"a",clocks)
        budget = dict(pairs=1,audioSeconds=120)
        receipt = {}
        with patch("engine.folder_graph.fullspan_matches",return_value=[]) as project:
            self.assertEqual(list(_expand_fullspan(rows,result,25,clocks,budget,receipt)),[])
            self.assertEqual(project.call_count,1)
            a, candidates = project.call_args.args
            self.assertEqual((a["id"],[b["id"] for b in candidates]),("a",["b"]))
            self.assertEqual(budget,dict(pairs=0,audioSeconds=0))
            self.assertEqual(receipt["searched"],1)

    def test_verified_fullspan_can_nominate_a_short_triangle_holdout(self):
        rows = {k: dict(id=k,kind="video",camera=k,span=1000,trim_seconds=0)
                for k in ("a","b","c")}
        ticks = 254016000000
        edges = [
            AudioEdge("a","b",ticks,((0,8*ticks),),.49,3,"landmark"),
            AudioEdge("b","c",ticks,((0,23*ticks),),.18,4,"fullspan-refined",True,3.),
        ]
        with patch("engine.folder_graph.read_audio",return_value=object()), \
                patch("engine.folder_graph.verify",return_value=(RATE,[(0,6*RATE)],.52,6)) as verify:
            holdouts = _close_triangles(rows,edges,25,{("a","b")},introduced={("b","c")})
            verify.assert_called_once()
        self.assertEqual([(e.a,e.b,e.offset_ticks) for e in holdouts],[("a","c",2*ticks)])

    def test_graph_export_uses_evidence_for_labels(self):
        with TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            seeds=[dict(id=k,kind="video",path=str(root/k/"shot.mp4"),status="pending",
                        inPoint="0",outPoint=str(7*TICKS),start=str(i*9*TICKS),end=str((i*9+7)*TICKS))
                   for i,k in enumerate("abc")]
            plan=dict(version=2,folderGraph=True,source=dict(scope="timeline",folderRecorderPolicy=True,
                      range=dict(timebase=str(TICKS//25)),items=seeds))
            match=dict(referenceId="a",itemId="b",relativeStartTicks=str(TICKS//4),
                       verifiedItemRanges=[["0",str(5*TICKS)]],score=.99,validWindows=6)
            info=dict(seconds=7,video=dict(avg_frame_rate="25/1",width=640,height=480),
                      audio=dict(channels=1,sample_rate=48000))
            dest=root/"layout.xml"
            receipt=chronology_export(plan,dest,probe=lambda _:info,
                       solve=lambda _: {"execution":{"anchorId":"a","matches":[]}},
                       local_solve=lambda *args:[match])
            self.assertEqual(receipt["graph_aligned_paths"],[r["path"] for r in seeds[:2]])
            self.assertEqual(mark_review_media(dest,receipt),[seeds[-1]["path"]])


if __name__ == "__main__":
    unittest.main()
