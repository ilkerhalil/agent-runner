"""Beceri kütüphanesi testleri.

Manifest `skills` alanını 0.1.2'den beri taşıyor ve kapı onu denetliyordu; runner ise hiç
okumuyordu. Buradaki testler runner'ın artık *başka* bir soruyu sorduğunu kanıtlar: paket bu
deployment'ta var mı, ve ajan yalnız sözleşmesinde yazılı beceriyi çağırabiliyor mu.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from docket_runner import AgentRunner, FakeModel, ModelResponse, RunContext, SkillLibrary, Usage
from docket_runner.errors import SkillUnavailable
from docket_runner.skills import Skill
from tests.conftest import make_runtime
from tests.fake_registry import FakeRegistry, make_manifest


def write_skill(root: Path, name: str, text: str = "Do the thing, carefully.") -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(text, encoding="utf-8")
    return directory


def cheap_model() -> FakeModel:
    return FakeModel([ModelResponse(text="done", usage=Usage(10, 5))], name="fake-small")


def runner_for(registry: FakeRegistry, tmp_path: Path, **kwargs: Any) -> AgentRunner:
    return AgentRunner(
        runtime=make_runtime(registry, tmp_path),
        tools=kwargs.pop("tools"),
        model=kwargs.pop("model", cheap_model()),
        attest=False,
        **kwargs,
    )


def test_the_library_reads_one_directory_per_skill(tmp_path: Path) -> None:
    write_skill(tmp_path, "claim-brief", "Summarise the claim.")
    write_skill(tmp_path, "policy-answer")
    (tmp_path / "not-a-skill.txt").write_text("ignored", encoding="utf-8")
    (tmp_path / "empty-dir").mkdir()

    library = SkillLibrary(tmp_path)

    assert library.names == ("claim-brief", "policy-answer")
    assert library.get("claim-brief").instructions == "Summarise the claim."


def test_a_missing_directory_is_not_a_skill(tmp_path: Path) -> None:
    library = SkillLibrary(tmp_path)

    assert library.missing(["claim-brief"]) == ("claim-brief",)
    with pytest.raises(SkillUnavailable) as excinfo:
        library.get("claim-brief")

    assert "not in the library" in str(excinfo.value)
    assert excinfo.value.code == "skill_unavailable"


def test_an_empty_skill_md_is_refused_not_loaded(tmp_path: Path) -> None:
    """Boş dosya "beceri yüklendi" dedirtir; ajan yeteneksiz koşar ve kimse görmez."""
    write_skill(tmp_path, "claim-brief", "   \n")

    with pytest.raises(SkillUnavailable) as excinfo:
        SkillLibrary(tmp_path).get("claim-brief")

    assert "no instructions" in str(excinfo.value)


def test_a_manifest_that_declares_skills_needs_a_library(
    registry: FakeRegistry, tmp_path: Path, tools: Any
) -> None:
    registry.manifest = make_manifest(skills=["claim-brief"])
    model = cheap_model()
    runner = runner_for(registry, tmp_path, tools=tools, model=model)

    with pytest.raises(SkillUnavailable) as excinfo:
        runner.run("claim-triage", lambda ctx: "unreachable")

    assert "without a skill library" in str(excinfo.value)
    # Ret model çağrısından önce: hiçbir istem gönderilmedi, hiçbir araç çalışmadı.
    assert model.calls == []


def test_a_declared_skill_missing_from_the_image_is_rejected_before_anything_runs(
    registry: FakeRegistry, tmp_path: Path, tools: Any
) -> None:
    registry.manifest = make_manifest(skills=["claim-brief", "policy-answer"])
    skills_dir = tmp_path / "skills"
    write_skill(skills_dir, "claim-brief")
    model = cheap_model()
    runner = runner_for(
        registry, tmp_path, tools=tools, model=model, skills=SkillLibrary(skills_dir)
    )

    with pytest.raises(SkillUnavailable) as excinfo:
        runner.run("claim-triage", lambda ctx: "unreachable")

    assert "policy-answer" in str(excinfo.value)
    assert model.calls == []


def test_the_handler_can_read_a_declared_skill_and_the_run_records_it(
    registry: FakeRegistry, tmp_path: Path, tools: Any
) -> None:
    registry.manifest = make_manifest(skills=["claim-brief"])
    skills_dir = tmp_path / "skills"
    write_skill(skills_dir, "claim-brief", "Route by branch code, not by claim size.")
    runner = runner_for(registry, tmp_path, tools=tools, skills=SkillLibrary(skills_dir))
    seen: dict[str, str] = {}

    def handler(ctx: RunContext) -> str:
        seen["instructions"] = ctx.skill("claim-brief")
        return "routed"

    result = runner.run("claim-triage", handler)

    assert seen["instructions"] == "Route by branch code, not by claim size."
    assert result.skills == ("claim-brief",)
    assert result.output == "routed"
    assert runner.telemetry.spans[0].attributes["agent.skills"] == ["claim-brief"]


def test_the_agent_cannot_load_a_skill_it_did_not_declare(
    registry: FakeRegistry, tmp_path: Path, tools: Any
) -> None:
    """Kütüphanede olmak yetmez: manifest o beceriyi ilan etmemişse ajan çağıramaz."""
    registry.manifest = make_manifest(skills=["claim-brief"])
    skills_dir = tmp_path / "skills"
    write_skill(skills_dir, "claim-brief")
    write_skill(skills_dir, "policy-answer", "Answer with citations.")
    runner = runner_for(registry, tmp_path, tools=tools, skills=SkillLibrary(skills_dir))

    def handler(ctx: RunContext) -> str:
        ctx.skill("policy-answer")
        return "unreachable"

    with pytest.raises(SkillUnavailable) as excinfo:
        runner.run("claim-triage", handler)

    assert "not declared in the manifest" in str(excinfo.value)


def test_a_manifest_without_skills_needs_no_library(
    registry: FakeRegistry, tmp_path: Path, tools: Any
) -> None:
    runner = runner_for(registry, tmp_path, tools=tools)

    result = runner.run("claim-triage", lambda ctx: "plain")

    assert result.skills == ()
    assert runner.telemetry.spans[0].attributes["agent.skills"] == []


def test_skill_names_cannot_escape_the_library(tmp_path: Path) -> None:
    """Ad bir dizin adıdır: `..` ya da `/` taşıyan bir ad kütüphane dışını gösteremez."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("secret", encoding="utf-8")
    root = tmp_path / "skills"
    root.mkdir()

    library = SkillLibrary(root)

    assert library.names == ()
    with pytest.raises(SkillUnavailable):
        library.get("../outside")


def test_the_library_exposes_skill_objects_with_their_path(tmp_path: Path) -> None:
    path = write_skill(tmp_path, "claim-brief")

    skill = SkillLibrary(tmp_path).get("claim-brief")

    assert isinstance(skill, Skill)
    assert skill.path == path / "SKILL.md"
    assert skill.name == "claim-brief"
