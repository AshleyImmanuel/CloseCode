"""Tests for runtime config, loopback defaults, and secret redaction."""

from pathlib import Path

from closecode.config import LOOPBACK_HOST, RuntimeConfig, redact_secrets


def test_runtime_config_defaults_to_loopback_and_persists(tmp_path: Path) -> None:
    cfg = RuntimeConfig.load(data_dir=tmp_path, port=7555)
    assert cfg.host == LOOPBACK_HOST
    assert len(cfg.bearer_token) >= 32
    cfg.write_runtime_info(pid=1234, actual_port=7555)
    loaded = RuntimeConfig.read_runtime_info(data_dir=tmp_path)
    assert loaded is not None
    assert loaded["port"] == 7555
    assert loaded["token"] == cfg.bearer_token
    cfg.clear_runtime_info()
    assert RuntimeConfig.read_runtime_info(data_dir=tmp_path) is None


def test_redact_secrets_masks_tokens_without_touching_normal_text() -> None:
    raw = (
        "Running pytest in src/app.py\n"
        "OPENAI_API_KEY=sk-1234567890abcdef1234\n"
        "Authorization: Bearer super_secret_token_value_99\n"
        "ghp_abcdefghijklmnopqrstuvwxyz123456\n"
    )
    cleaned = redact_secrets(raw)
    assert "sk-1234567890abcdef1234" not in cleaned
    assert "super_secret_token_value_99" not in cleaned
    assert "ghp_abcdefghijklmnopqrstuvwxyz123456" not in cleaned
    assert "Running pytest in src/app.py" in cleaned
    assert "[REDACTED]" in cleaned
