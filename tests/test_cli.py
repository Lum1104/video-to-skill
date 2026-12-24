import json
import os
from pathlib import Path

import pytest
from click import unstyle
from typer.testing import CliRunner

from video_to_skill.cli import app
from video_to_skill.config import Settings
from video_to_skill.generation import (
    CapabilityProfile,
    CorePrinciple,
    CourseArtifact,
    CourseInteraction,
    CourseSkillBlueprint,
    CourseSkillClaim,
    CourseSkillSource,
    CurriculumDesign,
    CurriculumPath,
    SemanticUnit,
    coverage_ledger_from_workspace,
)
from video_to_skill.models import (
    CaptionTrack,
    InspectionBatch,
    InspectionCompleteness,
    InspectionEntry,
    InspectionEntryStatus,
    SourceDescriptor,
    SourcePlatform,
)
from video_to_skill.orchestration import RunEnvelope
from video_to_skill.workspace import Workspace

runner = CliRunner()


def _contract_workspace(tmp_path: Path, *, local: bool = False) -> Workspace:
    locator = str(tmp_path / "private" / "course.mp4") if local else "https://course.test/all"
    platform = SourcePlatform.LOCAL if local else SourcePlatform.YOUTUBE
    workspace = Workspace.create(
        root=tmp_path / "contract-workspace",
        inputs=[locator],
        settings=Settings(cache_root=tmp_path / "cache"),
    )
    sources = [
        SourceDescriptor(
            id=f"source-{index}",
            platform=platform,
            locator=(locator if local else f"https://youtu.be/lesson-{index}"),
            canonical_url=(None if local else f"https://youtu.be/lesson-{index}"),
            title=f"Lesson {index}",
        )
        for index in (1, 2)
    ]
    retired = SourceDescriptor(
        id="source-retired",
        platform=platform,
        locator=(locator if local else "https://youtu.be/retired"),
        canonical_url=(None if local else "https://youtu.be/retired"),
        title="Retired lesson",
    )
    workspace.upsert_sources([*sources, retired])
    workspace.upsert_sources(sources, prune=True, retirement_reason="removed from current course")
    workspace.replace_inspection_reports(
        [
            InspectionCompleteness(
                locator=locator,
                platform=platform,
                expected_entries=4,
                accessible_entries=2,
                inaccessible_entries=1,
                failed_entries=1,
                completeness_proven=False,
                disclaimer="One lesson is private and one metadata lookup failed.",
                entries=[
                    *[
                        InspectionEntry(
                            ordinal=index,
                            status=InspectionEntryStatus.ACCESSIBLE,
                            source_id=source.id,
                            title=source.title,
                            locator=source.canonical_url or source.locator,
                        )
                        for index, source in enumerate(sources, start=1)
                    ],
                    InspectionEntry(
                        ordinal=3,
                        status=InspectionEntryStatus.INACCESSIBLE,
                        title="Private lesson",
                        reason="private video",
                    ),
                    InspectionEntry(
                        ordinal=4,
                        status=InspectionEntryStatus.FAILED,
                        reason="metadata lookup failed",
                    ),
                ],
            )
        ]
    )
    return workspace


def _contract_blueprint(
    workspace: Workspace,
    *,
    omit_source_ids: set[str] | None = None,
) -> CourseSkillBlueprint:
    omit_source_ids = omit_source_ids or set()
    active = [source for source in workspace.list_sources() if source.id not in omit_source_ids]
    evidence = {
        "source_id": active[0].id,
        "start": 1,
        "end": 2,
        "modalities": ["speech"],
        "evidence_ids": ["transcript-1"],
    }
    artifact_specs = [
        ("foundations", "chapters/foundations.md", "Foundations", "learn"),
        ("check", "exercises/check.md", "Check", "practice"),
        ("check-solution", "solutions/check.md", "Check rubric", "practice"),
        ("apply", "playbooks/apply.md", "Apply", "apply"),
        ("terms", "reference/terms.md", "Terms", "reference"),
    ]
    artifacts = [
        CourseArtifact(
            id=artifact_id,
            path=path,
            title=title,
            modes=[mode],
            disclosure=("after-attempt" if artifact_id == "check-solution" else "normal"),
            use_when=f"using {title.lower()}",
            independent_loading_reason=f"Load {title.lower()} only when needed.",
            semantic_unit_ids=["unit-core"],
            content=(
                "# Material\n\n## Procedure\n\n1. Verify the result.\n"
                if mode == "apply"
                else "# Material\n\nGrounded course material.\n"
            ),
        )
        for artifact_id, path, title, mode in artifact_specs
    ]
    claims = [
        CourseSkillClaim(
            id="claim-core",
            file="SKILL.md",
            kind="principle",
            summary="Verify observable results.",
            inferred=False,
            confidence="high",
            semantic_unit_ids=["unit-core"],
            evidence=[evidence],
        ),
        *[
            CourseSkillClaim(
                id=f"claim-{index}",
                file=artifact.path,
                kind=("procedure-step" if "apply" in artifact.modes else "teaching-material"),
                summary=f"Ground {artifact.title}.",
                inferred="practice" in artifact.modes,
                confidence="medium" if "practice" in artifact.modes else "high",
                semantic_unit_ids=["unit-core"],
                evidence=[evidence],
            )
            for index, artifact in enumerate(artifacts, start=1)
        ],
    ]
    return CourseSkillBlueprint(
        name="contract-course",
        title="Contract Course",
        description="Teach, practice, apply, and reference the fully accounted course.",
        scope="Use the demonstrated method with explicit evidence.",
        artifact_language="English",
        interaction=CourseInteraction(
            welcome='Let us explore grounded verification. Say "start" and I will guide you.',
            starter_questions=["What result do you need to verify?"],
        ),
        capability_profile=CapabilityProfile(
            learn="strong",
            practice="strong",
            apply="strong",
            reference="strong",
            rationale="The course explains and demonstrates the complete method.",
        ),
        curriculum=CurriculumDesign(
            selected_path_id="thematic",
            rationale="The thematic path connects the complete method.",
            paths=[
                CurriculumPath(
                    id="thematic",
                    title="Thematic course",
                    kind="thematic",
                    use_when="learning or applying the method",
                    artifact_ids=["foundations", "check", "apply", "terms"],
                )
            ],
        ),
        core_principles=[CorePrinciple(text="Verify observable results.", claim_id="claim-core")],
        semantic_units=[
            SemanticUnit(
                id="unit-core",
                source_id=active[0].id,
                start=1,
                end=2,
                kind="claim",
                summary="Verify observable results.",
                materiality="core",
                disposition="included",
                inferred=False,
                confidence="high",
                modalities=["speech"],
                evidence_ids=["transcript-1"],
            )
        ],
        artifacts=artifacts,
        sources=[
            CourseSkillSource(
                id=source.id,
                title=source.title,
                creator=source.creator,
                platform=source.platform.value,
                url=source.canonical_url,
                coverage="partial",
            )
            for source in active
        ],
        coverage_ledger=coverage_ledger_from_workspace(workspace),
        claims=claims,
    )


def test_version_command() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0


def test_cli_exposes_workspace_protocol_without_legacy_authoring_commands() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "run" in result.output
    assert "submit" in result.output
    assert "blueprint-schema" not in result.output
    assert "build-skill" not in result.output
    assert result.stdout.strip()


def test_run_and_extract_explain_distinct_source_and_output_languages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)

    for command in ("run", "extract"):
        result = runner.invoke(app, [command, "--help"], color=True)
        assert result.exit_code == 0, result.output
        visible_output = " ".join(unstyle(result.output).replace("│", " ").split())
        assert "--output-language" in visible_output
        assert "caption/ASR" in visible_output
        assert "artifact language" in visible_output


def test_inspect_extract_and_run_expose_one_analysis_depth_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)

    for command in ("inspect", "extract", "run"):
        result = runner.invoke(app, [command, "--help"], color=True)
        assert result.exit_code == 0, result.output
        visible_output = unstyle(result.output)
        assert "--analysis-depth" in visible_output
        assert "standard" in visible_output
        assert "deep" in visible_output
        assert "archival" in visible_output


@pytest.mark.parametrize("depth", ["standard", "deep", "archival"])
def test_run_cli_preserves_omitted_vs_explicit_analysis_depth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    depth: str,
) -> None:
    captured: list[Settings] = []

    def fake_advance_run(**kwargs: object) -> RunEnvelope:
        selected = kwargs["settings"]
        assert isinstance(selected, Settings)
        captured.append(selected)
        return RunEnvelope(
            status="complete",
            workspace=tmp_path / "workspace",
            completion={"ok": True},
        )

    monkeypatch.setattr("video_to_skill.cli.advance_run", fake_advance_run)

    omitted = runner.invoke(app, ["run", "--workspace", str(tmp_path / "workspace")])
    explicit = runner.invoke(
        app,
        [
            "run",
            "--workspace",
            str(tmp_path / "workspace"),
            "--analysis-depth",
            depth,
        ],
    )

    assert omitted.exit_code == 0, omitted.output
    assert explicit.exit_code == 0, explicit.output
    assert captured[0].analysis_depth_explicit is False
    assert captured[1].analysis_depth_explicit is True
    assert captured[1].analysis_depth.value == depth


def test_cli_rejects_non_concrete_output_language(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["run", "--workspace", str(tmp_path / "missing"), "--output-language", "und"],
    )

    assert result.exit_code == 2
    assert "concrete language or locale" in result.output


def test_query_inventory_command(tmp_path: Path) -> None:
    workspace = Workspace.create(
        root=tmp_path / "workspace",
        inputs=["demo"],
        settings=Settings(cache_root=tmp_path),
    )
    workspace.upsert_sources(
        [
            SourceDescriptor(
                id="source",
                platform=SourcePlatform.LOCAL,
                locator="/tmp/demo.mp4",
                title="Demo",
            )
        ]
    )
    result = runner.invoke(app, ["query", str(workspace.root), "--inventory"])
    assert result.exit_code == 0, result.output
    assert "Evidence Inventory" in result.stdout
    assert "Demo" in result.stdout


def test_inspect_json_includes_course_completeness(
    monkeypatch,
) -> None:
    source = SourceDescriptor(
        id="youtube-one",
        platform=SourcePlatform.YOUTUBE,
        locator="https://youtu.be/one",
        canonical_url="https://youtu.be/one",
        title="Lesson One",
        duration=60,
        captions=[CaptionTrack(language="en", extension="vtt")],
    )
    report = InspectionCompleteness(
        locator="https://youtube.com/playlist?list=course",
        platform=SourcePlatform.YOUTUBE,
        expected_entries=2,
        accessible_entries=1,
        inaccessible_entries=1,
        failed_entries=0,
        completeness_proven=False,
        disclaimer="One expected lesson is private.",
        entries=[
            InspectionEntry(
                ordinal=1,
                status=InspectionEntryStatus.ACCESSIBLE,
                source_id=source.id,
                title=source.title,
                locator=source.canonical_url,
            ),
            InspectionEntry(
                ordinal=2,
                status=InspectionEntryStatus.INACCESSIBLE,
                reason="private video",
            ),
        ],
    )
    monkeypatch.setattr(
        "video_to_skill.cli.inspect_inputs_with_completeness",
        lambda sources, settings: InspectionBatch(sources=[source], reports=[report]),
    )

    result = runner.invoke(
        app,
        [
            "inspect",
            "https://youtube.com/playlist?list=course",
            "--analysis-depth",
            "deep",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["sources"][0]["id"] == source.id
    assert payload["completeness"][0]["expected_entries"] == 2
    assert payload["completeness"][0]["completeness_proven"] is False
    assert payload["analysis_depth"]["requested"] == "deep"
    assert payload["analysis_depth"]["effective"] == "deep"
    assert payload["analysis_depth"]["budget"]["profile_version"].startswith(
        "analysis-depth-budget-"
    )


def test_clean_command_removes_only_cache_artifacts(tmp_path: Path) -> None:
    workspace = Workspace.create(
        root=tmp_path / "workspace",
        inputs=["demo"],
        settings=Settings(cache_root=tmp_path),
    )
    source_dir = workspace.source_directory("source")
    media = source_dir / "media.mp4"
    caption = source_dir / "media.vtt"
    media.write_bytes(b"media")
    caption.write_text("WEBVTT", encoding="utf-8")
    result = runner.invoke(app, ["clean", str(workspace.root), "--yes"])
    assert result.exit_code == 0, result.output
    assert not media.exists()
    assert caption.exists()
    assert workspace.database_path.exists()


def test_install_generated_command_registers_project_skill(
    tmp_path: Path,
    monkeypatch,
) -> None:
    generated = tmp_path / "generated"
    generated.mkdir()
    (generated / "SKILL.md").write_text(
        """---
name: course-skill
description: Teach and apply the grounded course.
---

# Course
""",
        encoding="utf-8",
    )
    (generated / "sources.md").write_text("# Sources\n", encoding="utf-8")
    (generated / "provenance.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "sources": [
                    {
                        "id": "youtube-course",
                        "title": "Course",
                        "url": "https://youtu.be/course",
                    }
                ],
                "semantic_units": [
                    {
                        "id": "unit-1",
                        "source_id": "youtube-course",
                        "start": 1,
                        "end": 2,
                        "kind": "claim",
                        "summary": "Teach the grounded course.",
                        "materiality": "core",
                        "disposition": "included",
                        "inferred": False,
                        "confidence": "high",
                        "modalities": ["speech"],
                        "evidence_ids": ["transcript-1"],
                    }
                ],
                "semantic_relations": [],
                "claims": [
                    {
                        "id": "claim-1",
                        "file": "SKILL.md",
                        "kind": "concept",
                        "summary": "Teach the grounded course.",
                        "inferred": False,
                        "confidence": "high",
                        "semantic_unit_ids": ["unit-1"],
                        "evidence": [
                            {
                                "source_id": "youtube-course",
                                "start": 1,
                                "end": 2,
                                "modality": "speech",
                                "evidence_ids": ["transcript-1"],
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        [
            "install-generated",
            str(generated),
            "--host",
            "codex",
            "--project",
            "--skip-official",
        ],
    )

    assert result.exit_code == 0, result.output
    target = tmp_path / ".agents/skills/course-skill"
    assert target.is_dir()
    assert "Codex" not in result.output
    assert "(codex, project)" in result.output


def test_install_detects_hosts_and_uninstall_removes_only_its_own_skills(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    claude = home / ".claude/skills/video-to-skill"
    codex = home / ".agents/skills/video-to-skill"

    result = runner.invoke(app, ["install"])
    assert result.exit_code == 0, result.output
    assert (claude / "scripts/video-to-skill").is_file()
    assert (codex / "SKILL.md").is_file()
    assert not (home / ".cursor").exists()
    assert "/video-to-skill" in result.output
    assert "$video-to-skill" in result.output

    generated = home / ".claude/skills/course-skill"
    generated.mkdir()
    (generated / "SKILL.md").write_text("a generated course", encoding="utf-8")

    result = runner.invoke(app, ["uninstall"])
    assert result.exit_code == 0, result.output
    assert not claude.exists()
    assert not codex.exists()
    assert (generated / "SKILL.md").is_file()


def test_install_without_a_detected_host_asks_for_a_platform(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

    result = runner.invoke(app, ["install"])
    assert result.exit_code == 2
    assert "--platform" in result.output

    result = runner.invoke(app, ["install", "--platform", "cursor"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".cursor/skills/video-to-skill/SKILL.md").is_file()


def test_engine_finds_programs_installed_beside_its_interpreter(
    tmp_path: Path, monkeypatch
) -> None:
    from video_to_skill import cli

    monkeypatch.setattr(cli.sys, "executable", str(tmp_path / "bin" / "python"))
    monkeypatch.setenv("PATH", "/usr/bin")

    cli._expose_environment_programs()
    cli._expose_environment_programs()
    assert os.environ["PATH"].split(os.pathsep) == [str(tmp_path / "bin"), "/usr/bin"]
