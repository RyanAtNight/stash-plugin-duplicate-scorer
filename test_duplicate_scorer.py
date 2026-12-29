import sys
import json
import tempfile
import types
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch


def _install_stashapi_stubs():
    stashapi_module = types.ModuleType("stashapi")
    log_module = types.ModuleType("stashapi.log")
    log_module.info = lambda *args, **kwargs: None
    log_module.error = lambda *args, **kwargs: None
    log_module.warning = lambda *args, **kwargs: None
    log_module.progress = lambda *args, **kwargs: None

    stashapp_module = types.ModuleType("stashapi.stashapp")

    class DummyStashInterface:
        def __init__(self, *args, **kwargs):
            pass

    stashapp_module.StashInterface = DummyStashInterface

    stashapi_module.log = log_module
    stashapi_module.stashapp = stashapp_module

    sys.modules.setdefault("stashapi", stashapi_module)
    sys.modules.setdefault("stashapi.log", log_module)
    sys.modules.setdefault("stashapi.stashapp", stashapp_module)


_install_stashapi_stubs()

import duplicate_scorer


def make_scene(scene_id, width, height, codec, bitrate_mbps, fps, duration_seconds, **scene_overrides):
    file_data = {
        "width": width,
        "height": height,
        "video_codec": codec,
        "bit_rate": int(bitrate_mbps * 1_000_000),
        "frame_rate": fps,
        "duration": duration_seconds,
    }
    file_data.update(scene_overrides.pop("file_overrides", {}))

    scene = {
        "id": scene_id,
        "files": [file_data],
        "tags": [],
        "performers": [],
        "galleries": [],
        "groups": [],
        "stash_ids": [],
        "urls": [],
    }
    scene.update(scene_overrides)
    return scene


def winner_id(*scenes):
    scored = duplicate_scorer.score_group(list(scenes), duplicate_scorer.DEFAULT_WEIGHTS)
    return scored[0][0]["id"], scored


class DuplicateScorerRegressionTests(unittest.TestCase):
    def assert_winner(self, expected_id, *scenes):
        actual_id, scored = winner_id(*scenes)
        self.assertEqual(expected_id, actual_id, msg=f"Unexpected winner from scores: {scored}")

    def test_1080p_bonus_beats_typical_720p_bitrate_density_advantage(self):
        self.assert_winner(
            "1080-hevc",
            make_scene("720-hevc", 1280, 720, "hevc", 1.14, 59.92, 2907.07),
            make_scene("1080-hevc", 1920, 1080, "hevc", 1.73, 59.92, 2907.08),
        )

    def test_1080p_bonus_beats_strong_720p_bitrate_density_advantage(self):
        self.assert_winner(
            "1080-hevc",
            make_scene("720-h264", 1280, 720, "h264", 2.13, 29.97, 3705.99),
            make_scene("1080-hevc", 1920, 1080, "hevc", 1.92, 29.97, 3706.03),
        )

    def test_quality_gated_1080p_tier_beats_overkill_4k_bitrate(self):
        self.assert_winner(
            "1080-h264",
            make_scene("2160-h264", 3840, 2160, "h264", 79.58, 25.0, 45 * 60),
            make_scene("1080-h264", 1920, 1080, "h264", 8.00, 25.0, 45 * 60),
            make_scene("1080-hevc", 1920, 1080, "hevc", 1.43, 25.0, 45 * 60),
        )

    def test_zero_quality_floor_disables_1080p_tier_preference(self):
        scored = duplicate_scorer.score_group(
            [
                make_scene("2160-h264", 3840, 2160, "h264", 79.58, 25.0, 45 * 60),
                make_scene("1080-h264", 1920, 1080, "h264", 8.00, 25.0, 45 * 60),
            ],
            duplicate_scorer.DEFAULT_WEIGHTS,
            preferred_1080p_min_bitrate_density=0,
        )
        self.assertEqual("2160-h264", scored[0][0]["id"])

    def test_higher_bitrate_density_can_beat_lower_resolution_hevc(self):
        self.assert_winner(
            "2160-h264",
            make_scene("1080-hevc", 1920, 1080, "hevc", 3.36, 59.94, 33 * 60 + 19),
            make_scene("2160-h264", 3840, 2160, "h264", 18.12, 59.94, 33 * 60 + 19),
        )

    def test_2160p_h264_can_beat_720p_h264_at_same_frame_rate(self):
        self.assert_winner(
            "2160-h264",
            make_scene("720-h264", 1280, 720, "h264", 2.12, 25.0, 34 * 60 + 20),
            make_scene("2160-h264", 3840, 2160, "h264", 14.28, 25.0, 34 * 60 + 20),
        )

    def test_higher_resolution_can_overcome_stronger_720p_bitrate_density(self):
        self.assert_winner(
            "2160-h264",
            make_scene("720-h264", 1280, 720, "h264", 5.33, 29.97, 41 * 60 + 51),
            make_scene("2160-h264", 3840, 2160, "h264", 14.32, 29.97, 41 * 60 + 51),
        )

    def test_2160p_hevc_can_beat_1080p_h264_when_codec_advantage_matters(self):
        self.assert_winner(
            "2160-hevc",
            make_scene("1080-h264", 1920, 1080, "h264", 6.10, 30.0, 30 * 60 + 44),
            make_scene("2160-hevc", 3840, 2160, "hevc", 9.10, 25.0, 30 * 60 + 40),
        )

    def test_much_higher_resolution_hevc_breaks_close_score_ties(self):
        self.assert_winner(
            "7680-hevc",
            make_scene("3840-h264", 3840, 1920, "h264", 24.98, 59.94, 58 * 60 + 27),
            make_scene("7680-hevc", 7680, 3840, "hevc", 42.79, 59.94, 58 * 60 + 27),
        )

    def test_60fps_copy_beats_30fps_copy_in_mixed_frame_rate_group(self):
        self.assert_winner(
            "2160-60fps",
            make_scene("1080-30fps", 1920, 1080, "h264", 4.48, 29.96, 42 * 60 + 12),
            make_scene("2160-60fps", 3840, 2160, "h264", 19.12, 59.94, 42 * 60 + 8),
        )


class DuplicateScorerSettingsTests(unittest.TestCase):
    def test_load_scan_settings_reads_1080p_quality_floor(self):
        class FakeStash:
            def find_plugin_config(self, _plugin_id):
                return {"preferred1080pMinBitrateDensity": "4.25"}

        settings = duplicate_scorer.load_scan_settings(FakeStash())

        self.assertEqual(4.25, settings["preferred_1080p_min_bitrate_density"])


class DuplicateScorerMergePlanTests(unittest.TestCase):
    def test_prepare_merge_values_includes_winner_id_for_scene_update_input(self):
        winner = make_scene("101", 3840, 2160, "h264", 19.12, 59.94, 42 * 60 + 8)
        loser = make_scene("202", 1920, 1080, "h264", 4.48, 29.96, 42 * 60 + 12)

        merge_values = duplicate_scorer.prepare_merge_values(winner, loser, delete_tag_id=999)

        self.assertEqual(101, merge_values["id"])

    def test_prepare_merge_values_keeps_one_stash_id_per_endpoint(self):
        winner = make_scene(
            "101",
            3840,
            2160,
            "h264",
            19.12,
            59.94,
            42 * 60 + 8,
            stash_ids=[
                {"endpoint": "https://stashdb.org/graphql", "stash_id": "winner-stashdb"},
                {"endpoint": "https://theporndb.net/graphql?type=Scene", "stash_id": "winner-porndb"},
            ],
        )
        loser = make_scene(
            "202",
            1920,
            1080,
            "h264",
            4.48,
            29.96,
            42 * 60 + 12,
            stash_ids=[
                {"endpoint": "https://stashdb.org/graphql", "stash_id": "loser-stashdb"},
                {"endpoint": "https://pmvstash.org/graphql", "stash_id": "loser-pmvstash"},
            ],
        )

        merge_values = duplicate_scorer.prepare_merge_values(winner, loser, delete_tag_id=999)

        self.assertEqual(
            {
                "https://stashdb.org/graphql": "winner-stashdb",
                "https://theporndb.net/graphql?type=Scene": "winner-porndb",
                "https://pmvstash.org/graphql": "loser-pmvstash",
            },
            {item["endpoint"]: item["stash_id"] for item in merge_values["stash_ids"]},
        )


class DuplicateScorerMetadataGroupingTests(unittest.TestCase):
    def test_unique_title_date_pairs_skip_duration_checks_across_pages(self):
        rows = [{"id": str(i), "title": f"Title {i}", "date": "2026-01-01",
                 "files": [{"duration": 60}]} for i in range(100)]
        other_date = dict(rows[0], id="100", date="2026-01-02")
        match = dict(rows[0], id="101", title="  TITLE 0 ")
        stash = Mock()
        stash.call_GQL.side_effect = [
            {"findScenes": {"count": 102, "scenes": page}}
            for page in (rows, [other_date, match])
        ]
        with patch.object(duplicate_scorer, "_scene_duration",
                          wraps=duplicate_scorer._scene_duration) as duration:
            groups = duplicate_scorer.find_duplicates_metadata(
                stash, {"metadata_duration_threshold": 15, "min_title_length": 3})
        self.assertEqual(groups, [[rows[0], match]])
        self.assertEqual({call.args[0]["id"] for call in duration.call_args_list}, {"0", "101"})

    def groups(self, durations):
        scenes = [make_scene(str(i), 1920, 1080, "h264", 8, 30, duration,
                             title="Same title", date="2026-01-01")
                  for i, duration in enumerate(durations)]
        stash = Mock()
        stash.call_GQL.return_value = {"findScenes": {"count": len(scenes), "scenes": scenes}}
        groups = duplicate_scorer.find_duplicates_metadata(
            stash, {"metadata_duration_threshold": 15, "min_title_length": 3})
        return [[duplicate_scorer._scene_duration(scene) for scene in group] for group in groups]

    def test_matching_pair_does_not_include_longer_unrelated_scene(self):
        self.assertEqual([[600, 610]], self.groups([600, 610, 3600]))

    def test_separate_duration_clusters_are_retained(self):
        self.assertEqual([[600, 610], [3600, 3615]], self.groups([3615, 610, 3600, 600]))

    def test_adjacent_matches_cannot_chain_beyond_threshold(self):
        self.assertEqual([[600, 610]], self.groups([600, 610, 620]))

    def test_unknown_and_invalid_durations_do_not_match(self):
        self.assertEqual([[600, 615]], self.groups([0, None, float("nan"), float("inf"), -1, 600, 615]))


class DuplicateScorerSequentialMergeTests(unittest.TestCase):
    def setUp(self):
        self.winner = make_scene("101", 1920, 1080, "h264", 10, 30, 600,
                                 tags=[{"id": "1"}], details="")
        self.losers = [make_scene(str(i), 1920, 1080, "h264", 5, 30, 600,
                                 tags=[{"id": str(i)}, {"id": "999"}],
                                 performers=[{"id": str(i)}], galleries=[{"id": str(i)}],
                                 urls=[f"https://example.com/{i}"], details=f"Details from {i}")
                       for i in (202, 303)]
        self.settings = {"preferred_1080p_min_bitrate_density": 3.5}

        self.plan = {"method": "phash", "settings": dict(self.settings),
                     "groups": [{"keep_id": "101", "delete_ids": ["202", "303"]}]}

    def run_merges(self, stash):
        stash.find_tag.return_value = {"id": "999"}
        with patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=self.losers), \
                patch.object(duplicate_scorer, "load_scan_plan", return_value=self.plan), \
                patch.object(duplicate_scorer, "find_duplicates_phash", return_value=[[self.winner] + self.losers]), \
                patch.object(duplicate_scorer, "winner_file_exists", return_value=True):
            duplicate_scorer.merge_and_delete(stash, duplicate_scorer.DEFAULT_WEIGHTS, self.settings)

    def test_multiple_merges_preserve_metadata_from_every_loser(self):
        current = deepcopy(self.winner)
        mutations = []
        def graphql(query, variables):
            if "query MergeWinner" in query:
                return {"findScene": deepcopy(current)}
            values = variables["input"]["values"]
            mutations.append(deepcopy(variables["input"]))
            for field, output in [("tag_ids", "tags"), ("performer_ids", "performers"), ("gallery_ids", "galleries")]:
                if field in values:
                    current[output] = [{"id": i} for i in values[field]]
            for field in ("urls", "details"):
                if field in values:
                    current[field] = values[field]
            return {"sceneMerge": {"id": "101"}}
        stash = Mock()
        stash.call_GQL.side_effect = graphql
        self.run_merges(stash)
        self.assertEqual(2, len(mutations))
        self.assertEqual({"1", "202", "303"}, {tag["id"] for tag in current["tags"]})
        self.assertEqual({"202", "303"}, {p["id"] for p in current["performers"]})
        self.assertEqual({"202", "303"}, {g["id"] for g in current["galleries"]})
        self.assertEqual({"https://example.com/202", "https://example.com/303"}, set(current["urls"]))
        self.assertEqual("Details from 202", current["details"])
        self.assertTrue(all(m["play_history"] and m["o_history"] for m in mutations))

    def test_failed_refresh_never_falls_back_to_stale_metadata(self):
        stash = Mock()
        stash.call_GQL.side_effect = RuntimeError("offline")
        self.run_merges(stash)
        self.assertEqual(2, stash.call_GQL.call_count)
        self.assertTrue(all("query MergeWinner" in call.args[0] for call in stash.call_GQL.call_args_list))

    def test_missing_or_newly_tagged_winner_is_not_merged(self):
        for winner in (None, dict(self.winner, tags=[{"id": "999"}])):
            with self.subTest(winner=winner):
                stash = Mock()
                stash.call_GQL.return_value = {"findScene": winner}
                self.run_merges(stash)
                self.assertTrue(all("query MergeWinner" in call.args[0] for call in stash.call_GQL.call_args_list))

    def test_metadata_plan_uses_metadata_matching_and_saved_settings(self):
        self.plan["method"] = "metadata"
        self.plan["settings"]["metadata_duration_threshold"] = 15
        stash = Mock()
        stash.call_GQL.return_value = {"findScene": self.winner, "sceneMerge": {"id": "101"}}
        with patch.object(duplicate_scorer, "find_duplicates_metadata", return_value=[[self.winner] + self.losers]) as detector:
            self.run_merges(stash)
        detector.assert_called_once_with(stash, self.plan["settings"])
        mutations = [call for call in stash.call_GQL.call_args_list if "mutation" in call.args[0]]
        self.assertEqual(2, len(mutations))
        self.assertTrue(all(call.args[1]["input"]["destination"] == 101 for call in mutations))

    def test_unavailable_saved_winner_does_not_select_an_alternative(self):
        self.plan["groups"][0]["keep_id"] = "404"
        stash = Mock()
        self.run_merges(stash)
        stash.call_GQL.assert_not_called()

    def test_tag_not_in_saved_plan_is_not_merged(self):
        self.plan["groups"] = []
        stash = Mock()
        self.run_merges(stash)
        stash.call_GQL.assert_not_called()

    def test_missing_plan_prevents_merges(self):
        stash = Mock()
        stash.find_tag.return_value = {"id": "999"}
        with patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=self.losers):
            duplicate_scorer.merge_and_delete(stash, duplicate_scorer.DEFAULT_WEIGHTS, self.settings)
        stash.call_GQL.assert_not_called()


class DuplicateScorerTagHookTests(unittest.TestCase):
    def test_tag_add_and_remove_mark_only_tag_mutations(self):
        for helper in (duplicate_scorer.tag_scenes, duplicate_scorer.remove_tag_from_scenes):
            stash = Mock()
            helper(stash, "999", ["123"])
            values = stash.call_GQL.call_args.args[1]["input"]
            self.assertEqual("DuplicateScorer:tag-only", values["clientMutationId"])
            self.assertEqual({"ids", "tag_ids", "clientMutationId"}, set(values))

    def test_whisparr_guard_preserves_normal_edits_and_merges(self):
        snippet = (Path(__file__).parent / "scripts" / "whisparr-tag-guard.txt").read_text()
        namespace = {"log": Mock()}
        exec("def guarded(hook):\n" + snippet + "\n    return 'normal update'\n", namespace)
        base = {"type": "Scene.Update.Post", "inputFields": ["ids", "tag_ids", "clientMutationId"],
                "input": {"clientMutationId": "DuplicateScorer:tag-only"}}
        self.assertIsNone(namespace["guarded"](base))
        for hook in ({}, dict(base, input={}), dict(base, type="Scene.Create.Post"),
                     dict(base, inputFields=base["inputFields"] + ["title"]),
                     dict(base, inputFields=[])):
            self.assertEqual("normal update", namespace["guarded"](hook))


class DuplicateScorerScanTests(unittest.TestCase):
    def setUp(self):
        self.stash = Mock()
        self.stash.find_tag.return_value = {"id": "999"}
        self.settings = {"preferred_1080p_min_bitrate_density": 3.5}
        self.winner = make_scene("101", 1920, 1080, "h264", 10, 30, 600)
        self.loser = make_scene("202", 1920, 1080, "h264", 5, 30, 600)

    def scan(self, groups, previous_ids=(), dry_run=False, exists=True):
        with tempfile.TemporaryDirectory() as directory:
            report_path = Path(directory) / "assets" / "results.json"
            report_path.parent.mkdir()
            report_path.write_text('{"old_report": true}')
            with patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=[{"id": i} for i in previous_ids]), \
                    patch.object(duplicate_scorer, "winner_file_exists", return_value=exists), \
                    patch.object(duplicate_scorer, "remove_tag_from_scenes") as remove, \
                    patch.object(duplicate_scorer, "tag_scenes") as add:
                duplicate_scorer.process_scan(
                    self.stash, groups, duplicate_scorer.DEFAULT_WEIGHTS, self.settings,
                    dry_run=dry_run, plugin_dir=directory, request_id="test-run",
                )
                return json.loads(report_path.read_text()), remove.call_args_list, add.call_args_list

    def test_empty_dry_run_replaces_old_report_without_changing_tags(self):
        report, removed, added = self.scan([], ["101"], dry_run=True)
        self.assertEqual([], report["groups"])
        self.assertEqual(0, report["total_tagged"])
        self.assertEqual("test-run", report["request_id"])
        self.assertEqual(["101"], report["stale_tagged_ids"])
        self.assertEqual([], removed)
        self.assertEqual([], added)

    def test_scan_reaches_full_progress_only_after_tags_and_report(self):
        events = []
        with patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=[]), \
                patch.object(duplicate_scorer, "winner_file_exists", return_value=True), \
                patch.object(duplicate_scorer.log, "progress", side_effect=lambda value: events.append(value)), \
                patch.object(duplicate_scorer, "tag_scenes", side_effect=lambda *args: events.append("tags")), \
                patch.object(duplicate_scorer, "write_results_json", side_effect=lambda *args: events.append("report")):
            duplicate_scorer.process_scan(self.stash, [[self.winner, self.loser]],
                duplicate_scorer.DEFAULT_WEIGHTS, self.settings, plugin_dir="unused")
        self.assertEqual(["tags", "report", 1], events[-3:])
        self.assertNotIn(1, events[:-1])

    def test_empty_real_scan_clears_obsolete_tags(self):
        report, removed, added = self.scan([], ["101", "202"])
        self.assertEqual(["101", "202"], removed[0].args[2])
        self.assertEqual([], added)
        self.assertEqual([], report["groups"])

    def test_new_winner_and_unmatched_scene_lose_old_tags(self):
        report, removed, added = self.scan([[self.winner, self.loser]], ["101", "303"])
        self.assertEqual(["101", "303"], removed[0].args[2])
        self.assertEqual(["202"], added[0].args[2])
        self.assertEqual(1, report["total_tagged"])

    def test_current_loser_tags_are_not_removed_or_reapplied(self):
        _, removed, added = self.scan([[self.winner, self.loser]], ["202"])
        self.assertEqual([], removed)
        self.assertEqual([], added)

    def test_missing_winner_does_not_leave_losers_tagged(self):
        _, removed, added = self.scan([[self.winner, self.loser]], ["202"], exists=False)
        self.assertEqual(["202"], removed[0].args[2])
        self.assertEqual([], added)

    def test_dry_run_reports_stale_winner_without_any_tag_changes(self):
        report, removed, added = self.scan([[self.winner, self.loser]], ["101"], dry_run=True)
        self.assertEqual(["101"], report["stale_tagged_ids"])
        self.assertEqual([], removed)
        self.assertEqual([], added)

    def test_cover_uses_first_organized_scene_in_original_group_order(self):
        self.loser.update(organized=True, paths={"screenshot": "/cover/202.jpg"})
        self.winner.update(organized=True, paths={"screenshot": "/cover/101.jpg"})
        report, _, _ = self.scan([[self.loser, self.winner]], dry_run=True)
        self.assertEqual("101", report["groups"][0]["keep"]["id"])
        self.assertEqual({"scene_id": "202", "url": "/cover/202.jpg"}, report["groups"][0]["cover"])

    def test_cover_is_absent_when_no_scene_is_organized(self):
        report, _, _ = self.scan([[self.winner, self.loser]], dry_run=True)
        self.assertIsNone(report["groups"][0]["cover"])

    def test_failed_tag_removal_does_not_add_new_tags_or_publish_success(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=[{"id": "101"}]), \
                patch.object(duplicate_scorer, "winner_file_exists", return_value=True), \
                patch.object(duplicate_scorer, "remove_tag_from_scenes", side_effect=RuntimeError("offline")), \
                patch.object(duplicate_scorer, "tag_scenes") as add:
            with self.assertRaisesRegex(RuntimeError, "offline"):
                duplicate_scorer.process_scan(self.stash, [[self.winner, self.loser]],
                                             duplicate_scorer.DEFAULT_WEIGHTS, self.settings, plugin_dir=directory)
            add.assert_not_called()
            self.assertFalse((Path(directory) / "assets" / "results.json").exists())

    def test_metadata_scan_saves_pairs_and_preview_does_not_replace_them(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(duplicate_scorer, "find_scenes_with_tag", return_value=[]), \
                patch.object(duplicate_scorer, "winner_file_exists", return_value=True), \
                patch.object(duplicate_scorer, "tag_scenes"):
            duplicate_scorer.process_scan(self.stash, [[self.winner, self.loser]],
                duplicate_scorer.DEFAULT_WEIGHTS, self.settings, plugin_dir=directory, scan_method="metadata")
            saved = duplicate_scorer.load_scan_plan(directory)
            self.assertEqual("metadata", saved["method"])
            self.assertEqual([{"keep_id": "101", "delete_ids": ["202"]}], saved["groups"])
            duplicate_scorer.process_scan(self.stash, [], duplicate_scorer.DEFAULT_WEIGHTS,
                self.settings, dry_run=True, plugin_dir=directory, scan_method="phash")
            self.assertEqual(saved, duplicate_scorer.load_scan_plan(directory))
            report = json.loads((Path(directory) / "assets" / "results.json").read_text())
            self.assertEqual("phash", report["scan_method"])


if __name__ == "__main__":
    unittest.main()
