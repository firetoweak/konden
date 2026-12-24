import asyncio
import json
from unittest.mock import patch

import pytest

from konden.config import INITIAL_CONFIG, write_json
from konden.model_settings import ModelConfigurationError, ModelSettings
from konden.paths import KondenHome

PRO = {"model": "deepseek/pro", "compact_threshold_tokens": 200000}
CONFIG = {"model": {"default": PRO["model"], "candidates": [PRO]}}


def test_config_is_authoritative_even_with_damaged_session_metadata(tmp_path):
    home = KondenHome(tmp_path)
    write_json(home.config_path, INITIAL_CONFIG)
    obsolete = home.runtime_sessions_root / "models.json"
    write_json(obsolete, {"": "invalid"})
    original = obsolete.read_bytes()
    models = ModelSettings(home)
    with pytest.raises(ModelConfigurationError, match="当前模型"):
        models.require_ready()
    assert asyncio.run(models.save_config(CONFIG))
    assert not asyncio.run(models.save_config(CONFIG))
    assert ModelSettings(home).config().to_dict() == CONFIG
    assert obsolete.read_bytes() == original
    with pytest.raises(ModelConfigurationError, match="供应商连接"):
        models.require_ready()


def test_failed_save_preserves_config_and_corruption_is_not_a_client_error(tmp_path):
    home = KondenHome(tmp_path)
    write_json(home.config_path, CONFIG)
    models = ModelSettings(home)
    with patch("konden.model_settings.write_json", side_effect=PermissionError("locked")):
        with pytest.raises(PermissionError):
            asyncio.run(models.save_config(INITIAL_CONFIG))
    assert models.config().to_dict() == CONFIG
    home.config_path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        models.require_ready()
