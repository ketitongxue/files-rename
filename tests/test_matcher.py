"""匹配模块的测试：几何验证、置信度、全库召回、多候选判定、取消。"""

from __future__ import annotations

import threading

import numpy as np
import pytest

import helpers as h
from files_rename.core import matcher as matcher_module
from files_rename.core.features import FeatureExtractor, Features
from files_rename.core.matcher import Matcher, MatchSettings, QueryResult, _descriptor_chunks, confidence, score_pair

extractor = FeatureExtractor()
PHOTO = h.synth_photo(21)


def photo(seed, size=(960, 640)):
    return h.synth_photo(seed, *size)


def jpeg(img, quality=70):
    import cv2

    return cv2.imdecode(np.frombuffer(h.encode(img, ".jpg", quality), np.uint8), cv2.IMREAD_COLOR)


# ---------- 置信度 ----------


def test_confidence_formula_values():
    assert confidence(0, 0.5) == 0 and confidence(50, 0) == 0
    assert confidence(20, 0.10) == pytest.approx(100 * (1 - np.exp(-1)) ** 2, abs=0.1)
    assert confidence(40, 0.20) == pytest.approx(100 * (1 - np.exp(-2)) ** 2, abs=0.1)


def test_confidence_needs_both_count_and_coverage():
    assert confidence(500, 0.03) < 30  # 内点很多但只覆盖了 3%：只是局部相似
    assert confidence(6, 0.80) < 30  # 覆盖率很高但内点太少：截图太小
    assert confidence(60, 0.30) > 90
    assert confidence(200, 0.80) == 100.0


def test_confidence_is_monotonic():
    coverages = np.linspace(0, 1, 11)
    assert all(confidence(i + 10, c) >= confidence(i, c) for i in range(0, 200, 10) for c in coverages)
    assert all(confidence(i, a) <= confidence(i, b) for i in range(0, 200, 10) for a, b in zip(coverages, coverages[1:]))


# ---------- 逐对验证 ----------


def test_identical_images_match_with_high_coverage():
    features = extractor.compute(PHOTO)
    score = score_pair(features, features, MatchSettings())
    assert score.inliers > 500 and score.coverage > 0.5 and score.confidence > 95
    assert Matcher().is_confident(score)


@pytest.mark.parametrize(
    "transform",
    [
        pytest.param(lambda img: h.scale(img, 0.5), id="缩小到一半"),
        pytest.param(lambda img: h.scale(img, 0.25), id="缩小到四分之一"),
        pytest.param(lambda img: h.scale(img, 0.125), id="缩小到八分之一"),
        pytest.param(lambda img: jpeg(h.scale(img, 0.25), 40), id="缩小且JPEG压缩"),
        pytest.param(lambda img: h.crop(img, 0.2, 0.2, 0.5, 0.5), id="裁剪一半"),
        pytest.param(lambda img: h.crop(img, 0.3, 0.1, 0.3, 0.3), id="裁剪三成"),
        pytest.param(lambda img: h.scale(h.crop(img, 0.2, 0.2, 0.5, 0.5), 0.5), id="裁剪后缩小"),
        pytest.param(lambda img: np.ascontiguousarray(np.rot90(h.scale(img, 0.5))), id="旋转90度"),
        pytest.param(lambda img: h.scale(h.crop(img, 0.08, 0.05, 0.84, 0.9), 0.25), id="裁掉边缘后缩小"),
    ],
)
def test_transformed_screenshot_matches_original(transform):
    candidate = extractor.compute(PHOTO)
    score = score_pair(extractor.compute(transform(PHOTO), max_side=1600), candidate, MatchSettings())
    assert Matcher().is_confident(score), (score.inliers, score.coverage, score.confidence)


def test_screenshot_on_a_larger_canvas_still_matches():
    small = h.scale(PHOTO, 0.5)
    canvas = np.full((small.shape[0] * 2, small.shape[1] * 2, 3), 245, np.uint8)
    top, left = (canvas.shape[0] - small.shape[0]) // 2, (canvas.shape[1] - small.shape[1]) // 2
    canvas[top : top + small.shape[0], left : left + small.shape[1]] = small
    score = score_pair(extractor.compute(canvas), extractor.compute(PHOTO), MatchSettings())
    assert Matcher().is_confident(score)


def test_unrelated_images_do_not_match():
    candidate = extractor.compute(PHOTO)
    for seed in (22, 23, 24, 25):
        score = score_pair(extractor.compute(photo(seed)), candidate, MatchSettings())
        assert not Matcher().is_confident(score)
        assert score.confidence < 20, (seed, score.inliers, score.coverage)


def test_images_sharing_a_background_do_not_match():
    """同一背景、不同内容的照片：只有背景部分相似，覆盖率上不去。"""
    candidate = extractor.compute(h.synth_photo(31, background=99))
    score = score_pair(extractor.compute(h.synth_photo(32, background=99)), candidate, MatchSettings())
    assert not Matcher().is_confident(score) and score.coverage < 0.15


def test_blank_or_empty_features_score_zero():
    blank = extractor.compute(np.full((300, 400, 3), 200, np.uint8))
    candidate = extractor.compute(PHOTO)
    empty = Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), 100, 100)
    single = Features(np.zeros((1, 2), np.float32), np.zeros((1, 128), np.float32), 100, 100)
    for left, right in ((blank, candidate), (candidate, blank), (empty, candidate), (candidate, single)):
        score = score_pair(left, right, MatchSettings(), index=3)
        assert (score.index, score.inliers, score.good, score.confidence) == (3, 0, 0, 0.0)


def test_degenerate_point_sets_are_rejected():
    """所有匹配点挤在同一个位置时无法确定几何关系，不能算作有效匹配。"""
    rng = np.random.default_rng(0)
    descriptors = rng.random((40, 128), dtype=np.float32)
    query = Features(np.tile(np.float32([[10, 10]]), (40, 1)), descriptors, 100, 100)
    candidate = Features(np.tile(np.float32([[50, 50]]), (40, 1)), descriptors, 100, 100)
    assert score_pair(query, candidate, MatchSettings()).inliers == 0


# ---------- 全库匹配 ----------


def test_true_file_ranks_first_among_others():
    photos = [photo(seed) for seed in range(40, 48)]
    candidates = [extractor.compute(img) for img in photos]
    queries = [extractor.compute(h.scale(photos[i], 0.25), max_side=1600) for i in range(len(photos))]
    results = Matcher().match_all(queries, candidates)
    assert [result.scores[0].index for result in results] == list(range(len(photos)))
    assert all(Matcher().is_confident(result.scores[0]) for result in results)
    assert all(not Matcher().is_ambiguous(result) for result in results)


def test_near_duplicates_are_flagged_as_ambiguous():
    base = photo(50)
    variants = [base, np.ascontiguousarray(np.roll(base, (6, -8), axis=(0, 1))), jpeg(base, 60), h.crop(base, 0.01, 0.02, 0.97, 0.96)]
    candidates = [extractor.compute(img) for img in variants]
    for kind in (lambda img: h.scale(img, 0.5), lambda img: h.scale(img, 0.25), lambda img: h.crop(img, 0.2, 0.2, 0.5, 0.5)):
        result = Matcher().match_all([extractor.compute(kind(base), max_side=1600)], candidates)[0]
        assert Matcher().is_ambiguous(result)
        assert all(score.confidence > 60 for score in result.scores)


def test_missing_file_is_not_matched_to_something_else():
    candidates = [extractor.compute(photo(seed)) for seed in range(60, 66)]
    query = extractor.compute(h.scale(photo(999), 0.25), max_side=1600)
    result = Matcher().match_all([query], candidates)[0]
    assert result.scores and not Matcher().is_confident(result.scores[0])


def test_results_are_sorted_by_confidence():
    query = extractor.compute(h.scale(photo(70), 0.5), max_side=1600)
    candidates = [extractor.compute(photo(seed)) for seed in (70, 71, 72)]
    scores = Matcher().match_all([query], candidates)[0].scores
    assert scores[0].index == 0
    assert all(a.confidence >= b.confidence for a, b in zip(scores, scores[1:]))


def test_empty_inputs():
    matcher = Matcher()
    features = extractor.compute(PHOTO)
    assert matcher.match_all([], [features]) == []
    assert matcher.match_all([features], []) == [QueryResult()]
    assert matcher.match_all([features], [Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32), 1, 1)]) == [QueryResult()]


def test_progress_callback_and_cancellation():
    candidates = [extractor.compute(photo(seed)) for seed in range(80, 86)]
    queries = [extractor.compute(h.scale(photo(seed), 0.5), max_side=1600) for seed in range(80, 86)]
    calls = []
    results = Matcher().match_all(queries, candidates, progress=lambda done, total: calls.append((done, total)))
    assert calls == [(i, 6) for i in range(1, 7)] and len(results) == 6

    cancel = threading.Event()
    seen = []

    def stop_after_first(done, total):
        seen.append(done)
        cancel.set()

    results = Matcher().match_all(queries, candidates, progress=stop_after_first, cancel=cancel)
    assert len(results) == 6  # 结果与查询等长，未完成的部分标记为已取消
    assert results[0].scores  # 第一条已经完成，保留结果
    assert all(result.cancelled and not result.scores for result in results[1:])


def test_cancelled_before_start_returns_no_scores():
    cancel = threading.Event()
    cancel.set()
    candidates = [extractor.compute(PHOTO)]
    (result,) = Matcher().match_all([extractor.compute(PHOTO)], candidates, cancel=cancel)
    assert result.cancelled and result.scores == []


def test_works_across_multiple_index_chunks(monkeypatch):
    """候选特征被分成多块索引时，召回结果仍然指向正确的文件。"""
    photos = [photo(seed, (640, 480)) for seed in range(90, 98)]
    candidates = [extractor.compute(img) for img in photos]
    # 把索引容量设成最小那张图的特征点数，这样每张图都独占一个索引
    limit = min(candidate.count for candidate in candidates)
    monkeypatch.setattr(matcher_module, "_FLANN_INDEX_SIZE", limit)
    chunks = list(_descriptor_chunks(candidates, limit))
    assert len(chunks) == len(candidates)
    for start, descriptors, owner in chunks:
        assert owner.min() == 0 and len(descriptors) == len(owner)

    queries = [extractor.compute(h.scale(photos[i], 0.25), max_side=1600) for i in range(len(photos))]
    results = Matcher().match_all(queries, candidates)
    assert [result.scores[0].index for result in results] == list(range(len(photos)))


def test_descriptor_chunks_skip_empty_and_track_owners():
    def features(count, value):
        return Features(
            np.zeros((count, 2), np.float32), np.full((count, 128), value, np.float32), 10, 10
        )

    empty = features(0, 0)
    items = [features(3, 1), empty, features(2, 2), features(4, 3), features(1, 4)]
    chunks = list(_descriptor_chunks(items, 5))
    assert [(start, len(descriptors), owners.tolist()) for start, descriptors, owners in chunks] == [
        (0, 5, [0, 0, 0, 2, 2]),
        (3, 5, [0, 0, 0, 0, 1]),
    ]
    assert [int(descriptors[0, 0]) for _, descriptors, _ in chunks] == [1, 3]
    assert list(_descriptor_chunks([empty], 5)) == []


def test_shortlist_keeps_candidates_close_to_the_best():
    matcher = Matcher(MatchSettings(top_k=2, min_inliers=10))
    assert matcher._shortlist(np.array([0, 3, 50, 45, 26, 8])) == [2, 3, 4]  # 26 ≥ 一半票数，一并保留
    assert matcher._shortlist(np.array([0, 3, 50, 45, 20, 8])) == [2, 3]
    assert matcher._shortlist(np.array([0, 3, 50, 20, 19, 8])) == [2, 3]
    assert matcher._shortlist(np.array([0, 0, 0])) == []


def test_settings_gates():
    matcher = Matcher()
    confident_like = lambda inliers, coverage: type("S", (), {"inliers": inliers, "coverage": coverage, "confidence": confidence(inliers, coverage)})()
    assert matcher.is_confident(confident_like(80, 0.08)) is False  # 覆盖率不足
    assert matcher.is_confident(confident_like(12, 0.6)) is False  # 覆盖率够，但内点太少，置信度不到 60
    assert matcher.is_confident(confident_like(40, 0.3)) is True
