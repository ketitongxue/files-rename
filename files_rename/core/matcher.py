"""截图与候选文件的匹配：FLANN 全库召回 + 逐对几何验证 + 置信度。

匹配分两步，先保证不漏、再保证不错：
1. 召回：把所有候选文件的特征描述子放进 FLANN 索引，每张截图的特征在里面找最近邻，
   按命中的描述子数给候选文件「投票」，只取得票最高的几个候选。候选文件再多，每张截图也只需一次检索。
2. 验证：对每个候选逐对做比率筛选 + RANSAC 单应矩阵检验，得到几何一致的匹配点数（内点）。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Callable, Sequence

import cv2
import numpy as np

from .features import Features

log = logging.getLogger(__name__)

_FLANN_INDEX_SIZE = 400_000  # 每个 FLANN 索引包含的描述子数量上限（约 270～800 张图），控制内存占用
_MIN_RANSAC_POINTS = 8  # 少于这个数量的初步匹配不做几何验证（结果不可靠）


@dataclass
class MatchSettings:
    ratio: float = 0.75  # Lowe 比率阈值：最近邻距离必须明显小于次近邻
    ransac_threshold: float = 4.0  # RANSAC 重投影误差阈值（像素；图片已缩放到最长边 1024）
    min_inliers: int = 10  # 判定为匹配所需的最少内点数
    min_coverage: float = 0.12  # 内点数占（较少一方）特征点数的最低比例
    top_k: int = 5  # 每张截图进入几何验证的候选文件数
    min_votes: int = 3  # 召回阶段候选文件至少获得的票数
    checks: int = 32  # FLANN 每次检索检查的叶子数，越大越准也越慢（实验中 32 与 128 效果相同）
    confidence_threshold: float = 60.0  # 置信度达到该值视为可信
    ambiguity_ratio: float = 0.5  # 次优候选的内点数达到最优的这个比例时，判为「多个候选」


def confidence(inliers: int, coverage: float) -> float:
    """把内点数和覆盖率合成 0～100 的置信度，两者相乘、缺一不可。

    - 数量项：1 - e^(-内点数/20)，20 个内点约 0.63，40 个约 0.86，60 个约 0.95；
    - 比例项：1 - e^(-覆盖率/0.10)，覆盖率 10% 约 0.63，20% 约 0.86，30% 约 0.95。
    内点多但覆盖率低（只有局部相似）或覆盖率高但内点少（截图太小）的候选都拿不到高分。
    """
    by_count = 1.0 - math.exp(-max(inliers, 0) / 20.0)
    by_coverage = 1.0 - math.exp(-max(coverage, 0.0) / 0.10)
    return round(100.0 * by_count * by_coverage, 1)


@dataclass
class PairScore:
    """一张截图与一个候选文件的匹配得分。"""

    index: int  # 候选文件在候选列表中的下标
    inliers: int  # 几何验证后的内点数
    good: int  # 比率筛选后的初步匹配数
    coverage: float  # 内点数 / min(截图特征数, 候选图特征数)
    confidence: float  # 0～100


@dataclass
class QueryResult:
    """一张截图的匹配结果。"""

    scores: list[PairScore] = field(default_factory=list)  # 候选得分，按置信度降序
    cancelled: bool = False


def score_pair(query: Features, candidate: Features, settings: MatchSettings, index: int = 0) -> PairScore:
    """对一对（截图, 候选图）做比率筛选和 RANSAC 几何验证。"""
    if query.empty or candidate.count < 2:
        return PairScore(index, 0, 0, 0.0, 0.0)
    matches = cv2.BFMatcher(cv2.NORM_L2).knnMatch(query.descriptors, candidate.descriptors, k=2)
    good = [
        (pair[0].queryIdx, pair[0].trainIdx)
        for pair in matches
        if len(pair) == 2 and pair[0].distance < settings.ratio * pair[1].distance
    ]
    if len(good) < _MIN_RANSAC_POINTS:
        return PairScore(index, 0, len(good), 0.0, 0.0)
    rows = np.fromiter((pair[0] for pair in good), dtype=np.intp, count=len(good))
    cols = np.fromiter((pair[1] for pair in good), dtype=np.intp, count=len(good))
    inliers = _consistent_points(query.points[rows], candidate.points[cols], settings.ransac_threshold)
    coverage = inliers / min(query.count, candidate.count)
    return PairScore(index, inliers, len(good), coverage, confidence(inliers, coverage))


def _consistent_points(source: np.ndarray, target: np.ndarray, threshold: float) -> int:
    """用 RANSAC 估计单应矩阵，返回几何一致的点对数。单应矩阵退化时返回 0。"""
    try:
        homography, mask = cv2.findHomography(source, target, cv2.RANSAC, threshold, maxIters=2000, confidence=0.995)
    except cv2.error:
        return 0
    if homography is None or mask is None:
        return 0
    if abs(np.linalg.det(homography[:2, :2])) < 1e-9:
        return 0  # 所有点被压到一条线上，属于退化解
    return int(mask.sum())


def _descriptor_chunks(candidates: Sequence[Features], limit: int):
    """按描述子数量把候选特征分块。

    依次产出 (本块第一个候选的下标, 描述子矩阵, 每行所属候选相对本块起点的下标)。
    """
    start = 0
    parts: list[np.ndarray] = []
    owners: list[np.ndarray] = []
    for offset, features in enumerate(candidates):
        if features.empty:
            continue
        parts.append(features.descriptors)
        owners.append(np.full(features.count, offset - start, dtype=np.int32))
        if sum(part.shape[0] for part in parts) >= limit:
            yield start, np.concatenate(parts), np.concatenate(owners)
            start, parts, owners = offset + 1, [], []
    if parts:
        yield start, np.concatenate(parts), np.concatenate(owners)


class Matcher:
    """把一批截图与一批候选文件匹配。"""

    def __init__(self, settings: MatchSettings | None = None) -> None:
        self.settings = settings or MatchSettings()

    def is_confident(self, score: PairScore) -> bool:
        """得分是否足以判定为可信的匹配。"""
        settings = self.settings
        return (
            score.inliers >= settings.min_inliers
            and score.coverage >= settings.min_coverage
            and score.confidence >= settings.confidence_threshold
        )

    def is_ambiguous(self, result: QueryResult) -> bool:
        """最优候选可信，但另有一个候选的内点数与它相差不大。"""
        if len(result.scores) < 2 or not self.is_confident(result.scores[0]):
            return False
        best, second = result.scores[0], result.scores[1]
        return second.inliers >= self.settings.ambiguity_ratio * best.inliers and second.inliers >= self.settings.min_inliers

    def match_all(
        self,
        queries: Sequence[Features],
        candidates: Sequence[Features],
        *,
        progress: Callable[[int, int], None] | None = None,
        cancel=None,
    ) -> list[QueryResult]:
        """把每张截图与全部候选文件匹配，返回与 queries 等长的结果列表。"""
        total = len(queries)
        results: list[QueryResult] = []
        if total == 0:
            return results
        shortlist = self._recall(queries, candidates, cancel) if any(not c.empty for c in candidates) else [[] for _ in queries]
        for query, candidate_indexes in zip(queries, shortlist):
            if cancel is not None and cancel.is_set():
                results.extend(QueryResult(cancelled=True) for _ in range(total - len(results)))
                break
            scores = [score_pair(query, candidates[i], self.settings, i) for i in candidate_indexes]
            scores.sort(key=lambda score: (-score.confidence, -score.inliers, score.index))
            results.append(QueryResult(scores))
            if progress is not None:
                progress(len(results), total)
        return results

    def _recall(self, queries: Sequence[Features], candidates: Sequence[Features], cancel) -> list[list[int]]:
        """召回：返回每张截图值得做几何验证的候选下标（票数降序）。

        这里只按「最近邻落在哪个文件」投票，不做比率筛选：文件夹里若有连拍等近似重复的照片，
        同一个特征点在几个文件里都有几乎一样的最近邻，比率筛选会把它们一起否决，导致漏检。
        比率筛选放到逐对验证阶段做，那一步每张图独立进行，不受重复图影响。
        """
        settings = self.settings
        votes = [np.zeros(len(candidates), dtype=np.int32) for _ in queries]
        active = [i for i, query in enumerate(queries) if query.count >= 1]
        if not active:
            return [[] for _ in queries]
        for start, descriptors, owner in _descriptor_chunks(candidates, _FLANN_INDEX_SIZE):
            if cancel is not None and cancel.is_set():
                break
            index = cv2.flann_Index(descriptors, dict(algorithm=1, trees=4))
            for qi in active:
                neighbours = index.knnSearch(queries[qi].descriptors, 1, params=dict(checks=settings.checks))[0]
                found = neighbours[neighbours[:, 0] >= 0]
                if len(found):
                    votes[qi] += np.bincount(start + owner[found[:, 0]], minlength=len(candidates))
        return [self._shortlist(row) for row in votes]

    def _shortlist(self, row: np.ndarray) -> list[int]:
        """得票最多的前 top_k 个候选；票数与第一名接近的候选也一并保留，用于识别「多个候选」。"""
        settings = self.settings
        # 票数少于最低内点数的候选不可能通过验证，不必进入逐对验证
        floor = max(settings.min_votes, settings.min_inliers)
        order = np.argsort(-row, kind="stable")
        chosen = [int(i) for i in order[: settings.top_k] if row[i] >= floor]
        if not chosen:
            return chosen
        near_best = settings.ambiguity_ratio * row[chosen[0]]
        close = [int(i) for i in order[settings.top_k :] if row[i] >= max(near_best, floor)]
        return chosen + close[: settings.top_k]
