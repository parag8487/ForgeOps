"""Indexing a cloned workspace directly gives the readiness engine the same evidence a scan does."""

from __future__ import annotations

from pathlib import Path

from src.deployments.autonomous_source import (
    scan_workspace_to_report,
)
from src.projects.readiness import IndexEvidence, ReadinessEngine


class TestDirectWorkspaceIndexingAndReadiness:
    """Tests Pre-G1 direct indexing and grounded ReadinessEngine analysis."""

    def test_scan_workspace_to_report_populates_canonical_structures(self, tmp_path: Path) -> None:
        """Verify scan_workspace_to_report populates files and inventory faithfully."""
        app_file = tmp_path / "src" / "index.js"
        app_file.parent.mkdir(parents=True)
        app_file.write_text("console.log('hello world');\n", encoding="utf-8")

        pkg_json = tmp_path / "package.json"
        pkg_json.write_text('{"name": "test-app", "version": "1.0.0"}', encoding="utf-8")

        report = scan_workspace_to_report(tmp_path)
        file_paths = [f.path for f in report.files]
        file_contents = {f.path: f.content for f in report.files if f.content is not None}

        assert "package.json" in file_paths
        assert "src/index.js" in file_paths
        assert file_contents["package.json"] == '{"name": "test-app", "version": "1.0.0"}'
        assert "console.log" in file_contents["src/index.js"]
        assert "javascript" in report.inventory.languages

    def test_readiness_engine_evaluates_indexed_report(self, tmp_path: Path) -> None:
        """Verify ReadinessEngine computes scores and findings from indexed scan report."""
        pkg_json = tmp_path / "package.json"
        pkg_json.write_text('{"name": "test-app", "scripts": {"build": "vite build"}}', encoding="utf-8")

        report = scan_workspace_to_report(tmp_path)
        file_paths = tuple(f.path for f in report.files)
        file_contents = {f.path: f.content for f in report.files if f.content is not None}
        evidence = IndexEvidence(paths=file_paths, contents=file_contents)
        engine = ReadinessEngine()
        result = engine.evaluate(evidence)

        assert result is not None
        assert hasattr(result, "overall_score")
        assert 0 <= result.overall_score <= 100
        # Missing Dockerfile must be reported as a failing check
        failing_checks = [c.id for c in result.checks if not c.passed]
        assert any("docker" in c.lower() or "container" in c.lower() for c in failing_checks)
