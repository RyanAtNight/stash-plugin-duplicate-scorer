#!/usr/bin/env python3
"""
DuplicateScorer — Stash plugin for score-based duplicate detection and merging.

Finds duplicate scenes via phash or metadata matching, scores each copy using
weighted factors, and auto-merges metadata/history into the best copy.
"""

import json
import math
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone

import stashapi.log as log
from stashapi.stashapp import StashInterface

# =============================================================================
# Constants
# =============================================================================

PLUGIN_ID = "DuplicateScorer"
TAG_DELETE = "DupScorer:Delete"
BITRATE_FACTOR_KEY = "bitrate_per_mp_at_30fps"
RESOLUTION_FACTOR_KEY = "resolution"
CODEC_FACTOR_KEY = "codec"

# Default weights (used if plugin settings are not configured)
DEFAULT_WEIGHTS = {
    BITRATE_FACTOR_KEY: 60,
    "codec": 10,
    RESOLUTION_FACTOR_KEY: 45,
    "frame_rate": 26,
    "duration": 5,
}

RESOLUTION_2160P_THRESHOLD_MP = 7.5
RESOLUTION_1080P_THRESHOLD_MP = 1.8
RESOLUTION_2160P_BONUS_VS_SUB_1080P = 1.0
RESOLUTION_2160P_BONUS_VS_1080P = 0.051
RESOLUTION_1080P_BONUS_VS_SUB_1080P = 0.60
DEFAULT_PREFERRED_1080P_MIN_BITRATE_DENSITY = 3.5
HEVC_2160P_CODEC_MULTIPLIER = 2.9
HEVC_1080P_CODEC_MULTIPLIER = 1.15
FRAME_RATE_60FPS_THRESHOLD = 50
FRAME_RATE_30FPS_THRESHOLD = 35

# Codec efficiency ranking (higher = better compression efficiency)
CODEC_RANK = {
    "av1": 6,
    "hevc": 4, "h265": 4,
    "vp9": 3,
    "h264": 1, "avc": 1,
    "mpeg4": 2, "vp8": 2,
    "wmv3": 1, "wmv": 1, "mpeg2video": 1, "mpeg2": 1,
}

CODEC_BASELINE_SCORE = CODEC_RANK["h264"]
CODEC_BONUS_DIVISOR = CODEC_RANK["hevc"] - CODEC_BASELINE_SCORE

# GraphQL fragment for scene data needed by the scorer
SCENE_FRAGMENT = """
    id
    title
    code
    details
    director
    date
    rating100
    organized
    paths { screenshot }
    play_count
    o_counter
    urls
    studio { id name }
    tags { id name }
    performers { id name }
    galleries { id }
    groups { group { id name } scene_index }
    stash_ids { endpoint stash_id }
    scene_markers { id title seconds primary_tag { id } tags { id } }
    files { id path width height duration size video_codec bit_rate frame_rate }
"""

# =============================================================================
# Scoring Engine
# =============================================================================


def extract_factors(scene):
    """Extract raw scoring factors from a scene's file metadata."""
    files = scene.get("files", [])
    f = files[0] if files else {}

    width = f.get("width", 0) or 0
    height = f.get("height", 0) or 0
    megapixels = (width * height) / 1_000_000 if width and height else 0
    bitrate = f.get("bit_rate", 0) or 0
    frame_rate = f.get("frame_rate", 0) or 0
    codec_str = (f.get("video_codec") or "").lower()

    # Normalize bitrate density by frame rate so higher-FPS files need
    # proportionally more bitrate to score the same as lower-FPS copies.
    bitrate_per_mp = (bitrate / 1_000_000) / megapixels if megapixels > 0 else 0
    bitrate_per_mp_at_30fps = bitrate_per_mp * (30 / frame_rate) if frame_rate > 0 else bitrate_per_mp
    return {
        BITRATE_FACTOR_KEY: bitrate_per_mp_at_30fps,
        CODEC_FACTOR_KEY: _codec_score(codec_str, megapixels),
        RESOLUTION_FACTOR_KEY: megapixels,
        "frame_rate": frame_rate,
        "duration": f.get("duration", 0) or 0,
    }


def _codec_score(codec_str, megapixels):
    """Return codec preference, with extra HEVC credit at higher resolutions."""
    base_score = CODEC_RANK.get(codec_str, 0)
    if codec_str not in {"hevc", "h265"}:
        return base_score
    if megapixels >= RESOLUTION_2160P_THRESHOLD_MP:
        return base_score * HEVC_2160P_CODEC_MULTIPLIER
    if megapixels >= RESOLUTION_1080P_THRESHOLD_MP:
        return base_score * HEVC_1080P_CODEC_MULTIPLIER
    return base_score


def _normalize_codec_score(codec_score):
    """Convert codec score into an absolute bonus where H.264 is the baseline."""
    if CODEC_BONUS_DIVISOR <= 0:
        return 0.0
    return max(0.0, (codec_score - CODEC_BASELINE_SCORE) / CODEC_BONUS_DIVISOR)


def score_group(
    scenes,
    weights,
    preferred_1080p_min_bitrate_density=DEFAULT_PREFERRED_1080P_MIN_BITRATE_DENSITY,
):
    """
    Score a group of duplicate scenes.

    Each factor is ratio-normalized within the group (value / max), then
    multiplied by its weight. Returns list of (scene, score) sorted by score
    descending.
    """
    factor_keys = list(weights.keys())
    raw = [(s, extract_factors(s)) for s in scenes]

    # Ratio-normalize each factor across the group (value / max)
    # This preserves proportional differences — e.g. 4.04 vs 5.94 becomes
    # 0.68 vs 1.0 instead of min-max's 0.0 vs 1.0
    for key in factor_keys:
        values = [f[key] for _, f in raw]
        if key == CODEC_FACTOR_KEY:
            for _, f in raw:
                f[key + "_norm"] = _normalize_codec_score(f[key])
            continue

        if key == RESOLUTION_FACTOR_KEY:
            max_mp = max(values)
            other_mps = [v for v in values if v < max_mp]
            second_mp = max(other_mps) if other_mps else 0

            if max_mp >= RESOLUTION_2160P_THRESHOLD_MP:
                uhd_bonus = RESOLUTION_2160P_BONUS_VS_1080P if second_mp >= RESOLUTION_1080P_THRESHOLD_MP else RESOLUTION_2160P_BONUS_VS_SUB_1080P
                for _, f in raw:
                    f[key + "_norm"] = uhd_bonus if f[key] >= RESOLUTION_2160P_THRESHOLD_MP else 0.0
            elif max_mp >= RESOLUTION_1080P_THRESHOLD_MP:
                for _, f in raw:
                    f[key + "_norm"] = RESOLUTION_1080P_BONUS_VS_SUB_1080P if f[key] >= RESOLUTION_1080P_THRESHOLD_MP else 0.0
            else:
                for _, f in raw:
                    f[key + "_norm"] = 0.0
            continue

        if key == "frame_rate":
            has_high_fps = any(v >= FRAME_RATE_60FPS_THRESHOLD for v in values)
            has_low_fps = any(v <= FRAME_RATE_30FPS_THRESHOLD for v in values)
            if has_high_fps and has_low_fps:
                for _, f in raw:
                    f[key + "_norm"] = 1.0 if f[key] >= FRAME_RATE_60FPS_THRESHOLD else 0.0
                continue

        max_v = max(values)
        for _, f in raw:
            f[key + "_norm"] = f[key] / max_v if max_v > 0 else 1.0

    # Weighted sum
    total_weight = sum(weights.get(k, 0) for k in factor_keys)
    results = []
    for scene, factors in raw:
        if total_weight == 0:
            composite = 0
        else:
            composite = sum(
                factors[k + "_norm"] * weights.get(k, 0)
                for k in factor_keys
            ) / total_weight
        results.append((scene, round(composite * 100, 2)))

    scored = sorted(results, key=lambda x: -x[1])
    if preferred_1080p_min_bitrate_density <= 0:
        return scored

    has_4k = any(
        factors[RESOLUTION_FACTOR_KEY] >= RESOLUTION_2160P_THRESHOLD_MP
        for _, factors in raw
    )
    qualifying_1080p_ids = {
        scene["id"]
        for scene, factors in raw
        if (
            RESOLUTION_1080P_THRESHOLD_MP <= factors[RESOLUTION_FACTOR_KEY] < RESOLUTION_2160P_THRESHOLD_MP
            and factors[BITRATE_FACTOR_KEY] >= preferred_1080p_min_bitrate_density
        )
    }
    if not has_4k or not qualifying_1080p_ids:
        return scored

    return sorted(
        scored,
        key=lambda item: (item[0]["id"] not in qualifying_1080p_ids, -item[1]),
    )


def format_scene_info(scene):
    """Format a one-line summary of a scene for logging."""
    files = scene.get("files", [])
    f = files[0] if files else {}
    width = f.get("width", 0) or 0
    height = f.get("height", 0) or 0
    codec = (f.get("video_codec") or "?").upper()
    bitrate = (f.get("bit_rate", 0) or 0) / 1_000_000
    size_gb = (f.get("size", 0) or 0) / (1024 ** 3)
    fps = f.get("frame_rate", 0) or 0
    return f"ID:{scene['id']} {width}x{height} {codec} {bitrate:.1f}Mbps {fps:.0f}fps {size_gb:.2f}GB"


def winner_file_exists(scene):
    """Return True when the winner's primary file path still exists on disk."""
    files = scene.get("files", [])
    file_path = (files[0] if files else {}).get("path") or ""
    return bool(file_path) and os.path.exists(file_path)


# =============================================================================
# Plugin Settings
# =============================================================================


def load_weights(stash):
    """Load scoring weights from plugin settings, falling back to defaults."""
    config = stash.find_plugin_config(PLUGIN_ID)
    if not config:
        config = {}

    return {
        # Keep the existing plugin setting key for backward compatibility with
        # already-saved Stash config, but use a clearer internal factor name.
        BITRATE_FACTOR_KEY: _num(config.get("weightBitratePerMP"), DEFAULT_WEIGHTS[BITRATE_FACTOR_KEY]),
        "codec": _num(config.get("weightCodec"), DEFAULT_WEIGHTS["codec"]),
        RESOLUTION_FACTOR_KEY: _num(config.get("weightResolution"), DEFAULT_WEIGHTS[RESOLUTION_FACTOR_KEY]),
        "frame_rate": _num(config.get("weightFrameRate"), DEFAULT_WEIGHTS["frame_rate"]),
        "duration": _num(config.get("weightDuration"), DEFAULT_WEIGHTS["duration"]),
    }


def load_scan_settings(stash):
    """Load scan-related settings from plugin config."""
    config = stash.find_plugin_config(PLUGIN_ID)
    if not config:
        config = {}

    return {
        "phash_distance": int(_num(config.get("phashDistance"), 0)),
        "duration_diff": _num(config.get("durationDiffSeconds"), 10),
        "metadata_duration_threshold": _num(config.get("metadataDurationThreshold"), 15),
        "min_title_length": int(_num(config.get("minTitleLength"), 3)),
        "preferred_1080p_min_bitrate_density": _num(
            config.get("preferred1080pMinBitrateDensity"),
            DEFAULT_PREFERRED_1080P_MIN_BITRATE_DENSITY,
        ),
    }


def _num(val, default):
    """Safely parse a numeric value from plugin config."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


# =============================================================================
# Tag Management
# =============================================================================


def get_or_create_tag(stash, tag_name):
    """Find or create a tag by name. Returns the tag dict."""
    tag = stash.find_tag(tag_name, create=True)
    return tag


def find_scenes_with_tag(stash, tag_id):
    """Find all scenes that have a specific tag."""
    query = """
        query FindScenes($filter: FindFilterType, $scene_filter: SceneFilterType) {
            findScenes(filter: $filter, scene_filter: $scene_filter) {
                count
                scenes {
                    FRAGMENT
                }
            }
        }
    """.replace("FRAGMENT", SCENE_FRAGMENT)

    scenes = []
    page = 1
    per_page = 100

    while True:
        variables = {
            "filter": {"page": page, "per_page": per_page},
            "scene_filter": {"tags": {"value": [tag_id], "modifier": "INCLUDES"}},
        }
        result = stash.call_GQL(query, variables)
        batch = result["findScenes"]["scenes"]
        scenes.extend(batch)

        if len(batch) < per_page:
            break
        page += 1

    return scenes


def remove_tag_from_scenes(stash, tag_id, scene_ids):
    """Remove a tag from a list of scenes using bulkSceneUpdate."""
    if not scene_ids:
        return

    # Process in batches to avoid overwhelming the API
    batch_size = 100
    for i in range(0, len(scene_ids), batch_size):
        batch = scene_ids[i:i + batch_size]
        query = """
            mutation BulkSceneUpdate($input: BulkSceneUpdateInput!) {
                bulkSceneUpdate(input: $input) { id }
            }
        """
        variables = {
            "input": {
                "ids": batch,
                "clientMutationId": "DuplicateScorer:tag-only",
                "tag_ids": {
                    "ids": [tag_id],
                    "mode": "REMOVE",
                },
            }
        }
        stash.call_GQL(query, variables)


def tag_scenes(stash, tag_id, scene_ids):
    """Add a tag to a list of scenes using bulkSceneUpdate."""
    if not scene_ids:
        return

    batch_size = 100
    for i in range(0, len(scene_ids), batch_size):
        batch = scene_ids[i:i + batch_size]
        query = """
            mutation BulkSceneUpdate($input: BulkSceneUpdateInput!) {
                bulkSceneUpdate(input: $input) { id }
            }
        """
        variables = {
            "input": {
                "ids": batch,
                "clientMutationId": "DuplicateScorer:tag-only",
                "tag_ids": {
                    "ids": [tag_id],
                    "mode": "ADD",
                },
            }
        }
        stash.call_GQL(query, variables)


# =============================================================================
# Duplicate Detection — phash mode
# =============================================================================


def find_duplicates_phash(stash, settings):
    """Find duplicate scene groups using Stash's perceptual hash matching."""
    distance = settings["phash_distance"]
    duration_diff = settings["duration_diff"]

    query = """
        query FindDuplicateScenes($distance: Int, $duration_diff: Float) {
            findDuplicateScenes(distance: $distance, duration_diff: $duration_diff) {
                FRAGMENT
            }
        }
    """.replace("FRAGMENT", SCENE_FRAGMENT)

    variables = {"distance": distance, "duration_diff": duration_diff}
    result = stash.call_GQL(query, variables)
    return result["findDuplicateScenes"]


# =============================================================================
# Duplicate Detection — metadata mode
# =============================================================================


def find_duplicates_metadata(stash, settings):
    """
    Find duplicate scene groups by matching title + date + duration.

    Fetches all titled scenes via paginated GraphQL queries, groups them
    by (lowercase title, date), then splits groups so every pair has
    duration within the configured threshold.
    """
    threshold = settings["metadata_duration_threshold"]
    min_title = settings["min_title_length"]

    log.info("Fetching all scenes for metadata matching...")

    query = """
        query FindScenes($filter: FindFilterType) {
            findScenes(filter: $filter) {
                count
                scenes {
                    FRAGMENT
                }
            }
        }
    """.replace("FRAGMENT", SCENE_FRAGMENT)

    all_scenes = []
    page = 1
    per_page = 100
    total = None

    while True:
        variables = {"filter": {"page": page, "per_page": per_page, "sort": "id", "direction": "ASC"}}
        result = stash.call_GQL(query, variables)
        data = result["findScenes"]

        if total is None:
            total = data["count"]
            log.info(f"Total scenes to process: {total}")

        batch = data["scenes"]
        all_scenes.extend(batch)

        if len(batch) < per_page:
            break
        page += 1
        log.progress(len(all_scenes) / total * 0.5)  # First half of progress for fetching

    # Group by (title, date)
    groups_map = defaultdict(list)
    for scene in all_scenes:
        title = (scene.get("title") or "").strip().lower()
        if len(title) < min_title:
            continue
        date = scene.get("date") or ""
        groups_map[(title, date)].append(scene)

    # Anchor each non-overlapping group to its shortest duration. Adjacent-pair
    # matching alone would allow a chain to exceed the configured threshold.
    duplicate_groups = []
    for scenes in groups_map.values():
        if len(scenes) < 2:
            continue
        valid_scenes = [scene for scene in scenes
                        if math.isfinite(_scene_duration(scene)) and _scene_duration(scene) > 0]
        ordered = sorted(valid_scenes, key=lambda scene: (_scene_duration(scene), str(scene["id"])))
        cluster = []
        for scene in ordered:
            if cluster and _scene_duration(scene) - _scene_duration(cluster[0]) > threshold:
                if len(cluster) > 1:
                    duplicate_groups.append(cluster)
                cluster = []
            cluster.append(scene)
        if len(cluster) > 1:
            duplicate_groups.append(cluster)

    log.info(f"Metadata matching found {len(duplicate_groups)} duplicate groups")
    return duplicate_groups


def _scene_duration(scene):
    """Get duration from a scene's first file."""
    files = scene.get("files", [])
    if files:
        return files[0].get("duration", 0) or 0
    return 0


# =============================================================================
# Scan — shared logic for phash and metadata modes
# =============================================================================


def _scene_to_result(scene, score):
    """Convert a scene + score into a JSON-serializable dict for the results file."""
    files = scene.get("files", [])
    f = files[0] if files else {}
    width = f.get("width", 0) or 0
    height = f.get("height", 0) or 0
    megapixels = (width * height) / 1_000_000 if width and height else 0
    bitrate = (f.get("bit_rate", 0) or 0) / 1_000_000
    frame_rate = f.get("frame_rate", 0) or 0
    bitrate_per_mp = bitrate / megapixels if megapixels > 0 else 0
    bitrate_per_mp_at_30fps = bitrate_per_mp * (30 / frame_rate) if frame_rate > 0 else bitrate_per_mp

    return {
        "id": scene["id"],
        "title": scene.get("title") or "",
        "score": score,
        "width": width,
        "height": height,
        "codec": (f.get("video_codec") or "").upper(),
        "bitrate_mbps": round(bitrate, 2),
        "bitrate_per_mp_at_30fps": round(bitrate_per_mp_at_30fps, 2),
        "frame_rate": frame_rate,
        "duration": f.get("duration", 0) or 0,
        "size_bytes": f.get("size", 0) or 0,
        "path": f.get("path", ""),
        "play_count": scene.get("play_count", 0) or 0,
        "o_counter": scene.get("o_counter", 0) or 0,
    }


def write_results_json(results, plugin_dir, filename="results.json"):
    """Write scan results to assets/results.json for the UI page."""
    assets_dir = os.path.join(plugin_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)
    results_path = os.path.join(assets_dir, filename)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=assets_dir, delete=False) as f:
            temporary_path = f.name
            json.dump(results, f)
        os.replace(temporary_path, results_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)
    log.info(f"Results written to {results_path}")


def process_scan(stash, groups, weights, settings, dry_run=False, plugin_dir=None, request_id=None, scan_method="phash"):
    """
    Score duplicate groups, tag losers, and log results.

    Returns (total_groups, total_tagged, total_savings_bytes).
    """
    if not groups:
        log.info("No duplicate groups found.")

    delete_tag = stash.find_tag(TAG_DELETE)
    if not dry_run and not delete_tag and groups:
        delete_tag = get_or_create_tag(stash, TAG_DELETE)
    previous_tagged_ids = {
        str(scene["id"]) for scene in find_scenes_with_tag(stash, delete_tag["id"])
    } if delete_tag else set()

    total_tagged = 0
    total_savings = 0
    loser_ids = []
    result_groups = []
    skipped_groups = 0

    for i, group in enumerate(groups):
        if len(group) < 2:
            continue

        scored = score_group(
            group,
            weights,
            settings["preferred_1080p_min_bitrate_density"],
        )
        winner, winner_score = scored[0]
        losers = scored[1:]
        selection_policy = (
            f"Preferred 1080p quality tier (minimum density "
            f"{settings['preferred_1080p_min_bitrate_density']})"
            if any(loser_score > winner_score for _, loser_score in losers)
            else None
        )

        title = winner.get("title") or f"(untitled, ID:{winner['id']})"
        cover_scene = next((scene for scene in group if scene.get("organized")), None)
        cover = {
            "scene_id": cover_scene["id"],
            "url": (cover_scene.get("paths") or {}).get("screenshot"),
        } if cover_scene else None

        if not winner_file_exists(winner):
            winner_path = ((winner.get("files") or [{}])[0]).get("path") or "(missing path)"
            log.error(f"--- Group {i+1}/{len(groups)}: {title} ---")
            log.error(f"  Skipping group because keep file for scene {winner['id']} does not exist: {winner_path}")
            if dry_run:
                group_result = {
                    "title": title,
                    "keep": _scene_to_result(winner, winner_score),
                    "delete": [_scene_to_result(loser, loser_score) for loser, loser_score in losers],
                    "skipped": True,
                    "skipped_reason": "KEEP file missing on disk",
                    "skipped_path": winner_path,
                    "selection_policy": selection_policy,
                    "cover": cover,
                }
                result_groups.append(group_result)
                skipped_groups += 1
            log.progress(0.9 * (i + 1) / len(groups))
            continue

        log.info(f"--- Group {i+1}/{len(groups)}: {title} ---")
        policy_suffix = f" — {selection_policy}" if selection_policy else ""
        log.info(f"  KEEP  [{winner_score:6.2f}] {format_scene_info(winner)}{policy_suffix}")

        group_result = {
            "title": title,
            "keep": _scene_to_result(winner, winner_score),
            "delete": [],
            "selection_policy": selection_policy,
            "cover": cover,
        }

        for loser, loser_score in losers:
            log.info(f"  DEL   [{loser_score:6.2f}] {format_scene_info(loser)}")
            loser_file = (loser.get("files") or [{}])[0]
            total_savings += loser_file.get("size", 0) or 0
            loser_ids.append(loser["id"])
            group_result["delete"].append(_scene_to_result(loser, loser_score))

        result_groups.append(group_result)
        total_tagged += len(losers)
        log.progress(0.9 * (i + 1) / len(groups))

    # This plugin-owned tag represents the latest scan, including an empty scan.
    current_loser_ids = {str(scene_id) for scene_id in loser_ids}
    stale_tagged_ids = sorted(previous_tagged_ids - current_loser_ids)
    if not dry_run and plugin_dir:
        # Keep this separate from reports so a subsequent preview cannot change
        # the destinations authorized by the tagging scan.
        write_results_json({
            "method": scan_method,
            "settings": settings,
            "groups": [{"keep_id": str(group["keep"]["id"]),
                        "delete_ids": [str(scene["id"]) for scene in group["delete"]]}
                       for group in result_groups if not group.get("skipped")],
        }, plugin_dir, "scan_plan.json")
    if not dry_run and delete_tag:
        log.progress(0.9)
        if stale_tagged_ids:
            log.info(f"Removing {len(stale_tagged_ids)} obsolete '{TAG_DELETE}' tags...")
            remove_tag_from_scenes(stash, delete_tag["id"], stale_tagged_ids)
        new_loser_ids = sorted(current_loser_ids - previous_tagged_ids)
        if new_loser_ids:
            log.info(f"Tagging {len(new_loser_ids)} scenes with '{TAG_DELETE}'...")
            tag_scenes(stash, delete_tag["id"], new_loser_ids)

    savings_gb = total_savings / (1024 ** 3)
    log.info(f"{'[DRY RUN] ' if dry_run else ''}Summary: {len(groups)} groups, "
             f"{total_tagged} scenes to delete, {savings_gb:.2f} GB potential savings")

    # Write results JSON for the UI page
    if plugin_dir:
        results = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "request_id": request_id,
            "mode": "dry_run" if dry_run else "scan",
            "scan_method": scan_method,
            "total_groups": len(result_groups),
            "total_tagged": total_tagged,
            "skipped_groups": skipped_groups,
            "total_savings_gb": round(savings_gb, 2),
            "weights": weights,
            "preferred_1080p_min_bitrate_density": settings["preferred_1080p_min_bitrate_density"],
            "groups": result_groups,
            "stale_tagged_ids": stale_tagged_ids,
        }
        write_results_json(results, plugin_dir)

    log.progress(1)
    return len(groups), total_tagged, total_savings


# =============================================================================
# Merge & Delete
# =============================================================================


def prepare_merge_values(winner, loser, delete_tag_id):
    """
    Build SceneUpdateInput that merges loser's metadata into winner.

    Single-value fields: fill in blanks only.
    Additive fields: union of both.
    """
    values = {"id": int(winner["id"])}

    # Single-value fields — only fill if winner is blank
    for field in ["title", "code", "details", "director", "date", "rating100"]:
        if loser.get(field) and not winner.get(field):
            values[field] = loser[field]

    if loser.get("studio") and not winner.get("studio"):
        values["studio_id"] = loser["studio"]["id"]

    # Additive fields — union
    # Tags (excluding the DupScorer:Delete tag)
    winner_tag_ids = {t["id"] for t in winner.get("tags", [])}
    loser_tag_ids = {t["id"] for t in loser.get("tags", [])}
    merged_tag_ids = (winner_tag_ids | loser_tag_ids) - {delete_tag_id}
    if loser_tag_ids - winner_tag_ids - {delete_tag_id}:
        values["tag_ids"] = list(merged_tag_ids)

    # Performers
    winner_perf_ids = {p["id"] for p in winner.get("performers", [])}
    loser_perf_ids = {p["id"] for p in loser.get("performers", [])}
    if loser_perf_ids - winner_perf_ids:
        values["performer_ids"] = list(winner_perf_ids | loser_perf_ids)

    # Galleries
    winner_gal_ids = {g["id"] for g in winner.get("galleries", [])}
    loser_gal_ids = {g["id"] for g in loser.get("galleries", [])}
    if loser_gal_ids - winner_gal_ids:
        values["gallery_ids"] = list(winner_gal_ids | loser_gal_ids)

    # Groups
    winner_groups = {g["group"]["id"]: g.get("scene_index") for g in winner.get("groups", [])}
    loser_groups = {g["group"]["id"]: g.get("scene_index") for g in loser.get("groups", [])}
    new_group_ids = set(loser_groups.keys()) - set(winner_groups.keys())
    if new_group_ids:
        merged = []
        for gid in set(winner_groups.keys()) | set(loser_groups.keys()):
            idx = winner_groups.get(gid) or loser_groups.get(gid)
            merged.append({"group_id": gid, "scene_index": idx})
        values["groups"] = merged

    # Stash IDs
    winner_sids = {s["endpoint"]: s["stash_id"] for s in winner.get("stash_ids", [])}
    loser_sids = {s["endpoint"]: s["stash_id"] for s in loser.get("stash_ids", [])}
    merged_sids = dict(winner_sids)
    for endpoint, stash_id in loser_sids.items():
        merged_sids.setdefault(endpoint, stash_id)
    if merged_sids != winner_sids:
        values["stash_ids"] = [
            {"endpoint": endpoint, "stash_id": stash_id}
            for endpoint, stash_id in merged_sids.items()
        ]

    # URLs
    winner_urls = set(winner.get("urls") or [])
    loser_urls = set(loser.get("urls") or [])
    if loser_urls - winner_urls:
        values["urls"] = list(winner_urls | loser_urls)

    return values


def load_scan_plan(plugin_dir):
    """Require an actual tagging scan, never a preview, to select merge destinations."""
    if not plugin_dir:
        raise ValueError("Plugin directory unavailable; run a new scan before merging")
    with open(os.path.join(plugin_dir, "assets", "scan_plan.json"), encoding="utf-8") as f:
        plan = json.load(f)
    if plan.get("method") not in ("phash", "metadata") or not isinstance(plan.get("settings"), dict):
        raise ValueError("Invalid scan plan; run a new scan before merging")
    if not isinstance(plan.get("groups"), list):
        raise ValueError("Invalid scan groups; run a new scan before merging")
    return plan


def merge_and_delete(stash, weights, settings, plugin_dir=None):
    """
    For each scene tagged DupScorer:Delete, find its duplicate group winner
    and merge metadata/history into the winner before deleting.
    """
    delete_tag = stash.find_tag(TAG_DELETE)
    if not delete_tag:
        log.info(f"Tag '{TAG_DELETE}' not found. Nothing to merge.")
        return

    tag_id = delete_tag["id"]

    # Get all tagged scenes
    tagged_scenes = find_scenes_with_tag(stash, tag_id)
    if not tagged_scenes:
        log.info("No scenes tagged for deletion. Run a scan first.")
        return

    log.info(f"Found {len(tagged_scenes)} scenes tagged for deletion.")

    try:
        plan = load_scan_plan(plugin_dir)
        planned_winners = {}
        for group in plan["groups"]:
            for scene_id in group["delete_ids"]:
                scene_id = str(scene_id)
                if scene_id in planned_winners:
                    raise ValueError("Scene belongs to multiple saved groups; run a new scan")
                planned_winners[scene_id] = str(group["keep_id"])
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.error(f"Cannot load merge plan: {e}. Run Scan Duplicates again before merging.")
        return

    log.info(f"Revalidating saved {plan['method']} duplicate groups...")
    detector = find_duplicates_metadata if plan["method"] == "metadata" else find_duplicates_phash
    current_groups = detector(stash, plan["settings"])

    # Build a map: scene_id -> group
    scene_to_group = {}
    for group in current_groups:
        for scene in group:
            scene_to_group[scene["id"]] = group

    tagged_ids = {s["id"] for s in tagged_scenes}
    merged_count = 0
    skipped_count = 0
    missing_winner_ids = set()

    for i, loser_scene in enumerate(tagged_scenes):
        loser_id = loser_scene["id"]
        title = loser_scene.get("title") or f"(untitled, ID:{loser_id})"

        group = scene_to_group.get(loser_id)
        if not group:
            log.warning(f"Scene {loser_id} '{title}' — no duplicate group found, skipping")
            skipped_count += 1
            log.progress((i + 1) / len(tagged_scenes))
            continue

        winner_id = planned_winners.get(str(loser_id))
        winner = next((scene for scene in group if str(scene["id"]) == winner_id), None)
        if not winner or winner_id in {str(scene_id) for scene_id in tagged_ids} or winner_id == str(loser_id):
            log.warning(f"Scene {loser_id} — saved winner is missing, tagged, or no longer a duplicate; run a new scan")
            skipped_count += 1
            log.progress((i + 1) / len(tagged_scenes))
            continue

        if winner["id"] == loser_id:
            # This scene is actually the winner — shouldn't be tagged, skip
            log.warning(f"Scene {loser_id} '{title}' — is the highest-scored scene, removing tag")
            remove_tag_from_scenes(stash, tag_id, [loser_id])
            skipped_count += 1
            log.progress((i + 1) / len(tagged_scenes))
            continue

        if not winner_file_exists(winner):
            if winner["id"] not in missing_winner_ids:
                winner_path = ((winner.get("files") or [{}])[0]).get("path") or "(missing path)"
                log.error(f"Winner scene {winner['id']} keep file does not exist, skipping deletes for its group: {winner_path}")
                missing_winner_ids.add(winner["id"])
            skipped_count += 1
            log.progress((i + 1) / len(tagged_scenes))
            continue

        # Each earlier merge may have added metadata to this winner. Read it
        # again rather than replacing those additions with the scan snapshot.
        winner_query = """
            query MergeWinner($id: ID!) {
                findScene(id: $id) { FRAGMENT }
            }
        """.replace("FRAGMENT", SCENE_FRAGMENT)
        try:
            winner = stash.call_GQL(winner_query, {"id": winner["id"]})["findScene"]
            if not winner or not winner_file_exists(winner):
                raise ValueError("Winner or keep file is no longer available")
            if any(str(tag["id"]) == str(tag_id) for tag in winner.get("tags", [])):
                raise ValueError("Winner is now tagged for deletion")
        except Exception as e:
            log.error(f"Cannot refresh winner before merging scene {loser_id}: {e}")
            skipped_count += 1
            log.progress((i + 1) / len(tagged_scenes))
            continue

        # Prepare merge values
        merge_values = prepare_merge_values(winner, loser_scene, tag_id)

        # Call sceneMerge with play_history and o_history
        log.info(f"Merging scene {loser_id} into saved winner {winner['id']} '{title}'")

        merge_mutation = """
            mutation SceneMerge($input: SceneMergeInput!) {
                sceneMerge(input: $input) {
                    id
                    title
                }
            }
        """
        merge_input = {
            "source": [int(loser_id)],
            "destination": int(winner["id"]),
            "values": merge_values,
            "play_history": True,
            "o_history": True,
        }

        try:
            result = stash.call_GQL(merge_mutation, {"input": merge_input})
            merged = result["sceneMerge"]
            log.info(f"  Merged successfully into scene {merged['id']}")
            merged_count += 1
        except Exception as e:
            log.error(f"  Failed to merge scene {loser_id}: {e}")
            skipped_count += 1

        log.progress((i + 1) / len(tagged_scenes))

    # Remove the delete tag from winners that may have gotten it
    # (the tag was already removed via merge_values, but clean up just in case)
    log.info(f"Merge complete: {merged_count} merged, {skipped_count} skipped")


# =============================================================================
# Clear Tags
# =============================================================================


def clear_all_tags(stash):
    """Remove DupScorer:Delete tag from all scenes."""
    delete_tag = stash.find_tag(TAG_DELETE)
    if not delete_tag:
        log.info(f"Tag '{TAG_DELETE}' not found. Nothing to clear.")
        return

    tag_id = delete_tag["id"]
    tagged_scenes = find_scenes_with_tag(stash, tag_id)

    if not tagged_scenes:
        log.info("No scenes have the delete tag. Nothing to clear.")
        return

    scene_ids = [s["id"] for s in tagged_scenes]
    log.info(f"Removing '{TAG_DELETE}' tag from {len(scene_ids)} scenes...")
    remove_tag_from_scenes(stash, tag_id, scene_ids)
    log.info("Done. All tags cleared.")


# =============================================================================
# Main Entry Point
# =============================================================================


def main():
    json_input = json.loads(sys.stdin.read())
    stash = StashInterface(json_input["server_connection"])
    mode = json_input["args"].get("mode", "")

    # Determine plugin directory for writing results
    conn = json_input.get("server_connection", {})
    plugin_dir = conn.get("PluginDir", "")

    log.info(f"DuplicateScorer: mode={mode}")

    weights = load_weights(stash)
    settings = load_scan_settings(stash)

    log.info(f"Weights: {weights}")
    log.info(f"Settings: phash_distance={settings['phash_distance']}, "
             f"duration_diff={settings['duration_diff']}s, "
             f"metadata_threshold={settings['metadata_duration_threshold']}s, "
             f"preferred_1080p_min_density={settings['preferred_1080p_min_bitrate_density']}")

    if mode == "scan_phash":
        log.info("Scanning for duplicates via phash...")
        groups = find_duplicates_phash(stash, settings)
        log.info(f"Found {len(groups)} duplicate groups via phash")
        process_scan(stash, groups, weights, settings, plugin_dir=plugin_dir, request_id=json_input["args"].get("request_id"), scan_method="phash")

    elif mode == "scan_metadata":
        log.info("Scanning for duplicates via metadata matching...")
        groups = find_duplicates_metadata(stash, settings)
        process_scan(stash, groups, weights, settings, plugin_dir=plugin_dir, request_id=json_input["args"].get("request_id"), scan_method="metadata")

    elif mode == "merge_delete":
        merge_and_delete(stash, weights, settings, plugin_dir=plugin_dir)

    elif mode == "clear_tags":
        clear_all_tags(stash)

    elif mode in ("dry_run", "dry_run_metadata"):
        method = "metadata" if mode == "dry_run_metadata" else "phash"
        log.info(f"[DRY RUN] Scanning via {method} (no changes will be made)...")
        detector = find_duplicates_metadata if method == "metadata" else find_duplicates_phash
        groups = detector(stash, settings)
        log.info(f"[DRY RUN] Found {len(groups)} duplicate groups via {method}")
        process_scan(stash, groups, weights, settings, dry_run=True, plugin_dir=plugin_dir, request_id=json_input["args"].get("request_id"), scan_method=method)

    else:
        log.error(f"Unknown mode: {mode}")

    # Output for raw interface
    print(json.dumps({"output": "ok"}))


if __name__ == "__main__":
    main()
