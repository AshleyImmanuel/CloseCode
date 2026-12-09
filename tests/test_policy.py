"""Tests for NemoClaw-style closecode.yaml governance policy."""

from pathlib import Path

from closecode.policy import GovernancePolicy


def test_path_policy_blocks_traversal_and_secret_files(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    policy = GovernancePolicy.load(project)

    assert policy.check_path("src/main.py").decision == "allow"
    assert policy.check_path(".env").decision == "deny"
    assert policy.check_path(".env.production").decision == "deny"
    assert policy.check_path("certs/dev.key").decision == "deny"
    assert policy.check_path("../outside.txt").decision == "deny"


def test_command_classification_and_yaml_override(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "closecode.yaml").write_text(
        """
paths:
  allow: ["."]
  deny: [".env", "secrets/*"]
commands:
  allow: ["pytest", "uv run"]
  ask_human: ["git push"]
  deny: ["rm -rf /"]
  default_unknown: "ask_human"
env_isolation:
  strip_prefixes: ["MYAPP_SECRET"]
""",
        encoding="utf-8",
    )
    policy = GovernancePolicy.load(project)
    assert policy.classify_command("pytest -q").decision == "allow"
    assert policy.classify_command("git push origin main").decision == "ask_human"
    assert policy.classify_command("rm -rf /").decision == "deny"
    assert policy.classify_command("curl http://example.com").decision == "ask_human"

    env = policy.scrub_env(
        base_env={
            "PATH": "C:\\Windows",
            "USERPROFILE": "C:\\Users\\USER",
            "OPENAI_API_KEY": "sk-secret",
            "MYAPP_SECRET_TOKEN": "xyz",
            "CLOSECODE_SESSION": "ok",
        }
    )
    assert "PATH" in env
    assert "USERPROFILE" in env
    assert "CLOSECODE_SESSION" in env
    assert "OPENAI_API_KEY" not in env
    assert "MYAPP_SECRET_TOKEN" not in env
