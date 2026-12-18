from pathlib import Path

import pytest

from video_to_skill.config import Settings
from video_to_skill.evaluation import EvaluationLabels, SourceLabels, _match, evaluate_workspace
from video_to_skill.models import (
    SemanticSegment,
    SourceDescriptor,
    SourcePlatform,
    VisualEvent,
)
from video_to_skill.workspace import Workspace


@pytest.mark.parametrize(
    "expected,predicted,tolerance,hits",
    [
        ([10, 14], [8, 11.5], 2.5, 2),
        ([14, 10], [11.5, 8], 2.5, 2),
        ([], [10], 2.5, 0),
        ([10], [], 2.5, 0),
        ([10, 10], [10], 0, 1),
        ([10], [10, 10], 0, 1),
        ([10, 10], [10, 10], 0, 2),
        ([1, 5], [0, 3, 8], 1, 1),
        ([1, 5], [3, 6], 1, 1),
        ([10], [12.5], 2.5, 1),
        ([10], [12.5001], 2.5, 0),
    ],
)
def test_timestamp_matching_preserves_all_available_pairs(
    expected: list[float], predicted: list[float], tolerance: float, hits: int
) -> None:
    assert _match(expected, predicted, tolerance) == hits


def test_evaluation_counts_overlapping_visual_and_boundary_matches(tmp_path: Path) -> None:
    workspace = Workspace.create(
        root=tmp_path / "workspace",
        inputs=["demo"],
        settings=Settings(cache_root=tmp_path),
    )
    source = SourceDescriptor(
        id="source",
        platform=SourcePlatform.LOCAL,
        locator=str(tmp_path / "demo.mp4"),
        title="Demo",
        duration=30,
    )
    workspace.upsert_sources([source])
    workspace.replace_visuals(
        source.id,
        [
            VisualEvent(
                id=f"visual-{index}",
                source_id=source.id,
                timestamp=timestamp,
                path=tmp_path / f"frame-{index}.jpg",
            )
            for index, timestamp in enumerate([8.0, 11.5], 1)
        ],
    )
    workspace.replace_semantic_segments(
        source.id,
        [
            SemanticSegment(
                id=f"section-{index}",
                source_id=source.id,
                ordinal=index,
                title=f"Section {index}",
                start=start,
                end=end,
            )
            for index, (start, end) in enumerate([(0, 8), (8, 11.5), (11.5, 30)], 1)
        ],
    )
    labels = EvaluationLabels(
        sources=[
            SourceLabels(
                source_id=source.id,
                critical_visual_timestamps=[10, 14],
                semantic_boundary_timestamps=[10, 14],
            )
        ]
    )
    report = evaluate_workspace(workspace, labels, tolerance_seconds=2.5)
    assert report.visual_recall == 1
    assert report.boundary_precision == 1
    assert report.boundary_recall == 1
    assert report.boundary_f1 == 1
    assert report.passed


def test_evaluation_matches_events_with_tolerance(tmp_path: Path) -> None:
    workspace = Workspace.create(
        root=tmp_path / "workspace",
        inputs=["demo"],
        settings=Settings(cache_root=tmp_path),
    )
    source = SourceDescriptor(
        id="source",
        platform=SourcePlatform.LOCAL,
        locator="/tmp/demo.mp4",
        title="Demo",
    )
    workspace.upsert_sources([source])
    workspace.replace_visuals(
        source.id,
        [
            VisualEvent(
                id="visual-1",
                source_id=source.id,
                timestamp=10.2,
                path=tmp_path / "frame.jpg",
            )
        ],
    )
    workspace.replace_semantic_segments(
        source.id,
        [
            SemanticSegment(
                id="section-1",
                source_id=source.id,
                ordinal=1,
                title="Start",
                start=0,
                end=30,
            ),
            SemanticSegment(
                id="section-2",
                source_id=source.id,
                ordinal=2,
                title="Next",
                start=30,
                end=60,
            ),
        ],
    )
    labels = EvaluationLabels(
        sources=[
            SourceLabels(
                source_id=source.id,
                critical_visual_timestamps=[10],
                semantic_boundary_timestamps=[29.5],
            )
        ]
    )
    report = evaluate_workspace(workspace, labels, tolerance_seconds=1)
    assert report.passed
    assert report.visual_recall == 1
    assert report.boundary_f1 == 1


def test_evaluation_fails_visual_recall_threshold(tmp_path: Path) -> None:
    workspace = Workspace.create(
        root=tmp_path / "workspace",
        inputs=["demo"],
        settings=Settings(cache_root=tmp_path),
    )
    source = SourceDescriptor(
        id="source",
        platform=SourcePlatform.LOCAL,
        locator="/tmp/demo.mp4",
        title="Demo",
    )
    workspace.upsert_sources([source])
    labels = EvaluationLabels(
        sources=[
            SourceLabels(
                source_id=source.id,
                critical_visual_timestamps=[10],
            )
        ]
    )
    report = evaluate_workspace(workspace, labels)
    assert not report.passed
    assert report.visual_recall == 0
