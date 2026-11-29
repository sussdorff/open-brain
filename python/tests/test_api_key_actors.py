"""API keys map to non-secret actors; named keys get their own identity."""

import pytest
from pydantic import ValidationError

from open_brain.config import Config, api_key_actors, parse_named_api_keys


def test_bare_keys_stay_opaque_and_keep_the_legacy_actor():
    actors = api_key_actors(" ob_aaa , name=ob=bbb,,")

    assert actors == {"ob_aaa": "api-key:configured", "name=ob=bbb": "api-key:configured"}


def test_named_keys_get_distinct_non_secret_actors_and_win_over_bare_entries():
    actors = api_key_actors("ob_aaa,ob_bbb", '{"hooks": "ob_aaa", "shikigami": "ob_ccc"}')

    assert actors == {
        "ob_aaa": "api-key:hooks",
        "ob_bbb": "api-key:configured",
        "ob_ccc": "api-key:shikigami",
    }
    for key, actor in actors.items():
        assert key not in actor


def test_empty_config_has_no_keys():
    assert api_key_actors("", "") == {}


@pytest.mark.parametrize(
    "raw",
    [
        "hooks=ob_secret_value",
        '["ob_secret_value"]',
        '{"Hooks": "ob_secret_value"}',
        '{"hooks": ""}',
        '{"hooks": 7}',
        '{"a": "ob_secret_value", "b": "ob_secret_value"}',
    ],
)
def test_invalid_named_keys_fail_closed_without_echoing_a_key(raw):
    with pytest.raises(ValueError) as excinfo:
        parse_named_api_keys(raw)

    assert "ob_secret_value" not in str(excinfo.value)


def test_invalid_named_keys_stop_config_loading_without_echoing_a_key():
    with pytest.raises(ValidationError) as excinfo:
        Config(
            _env_file=None,
            DATABASE_URL="postgresql://localhost/x",
            MCP_SERVER_URL="http://localhost",
            AUTH_USER="u",
            AUTH_PASSWORD="password-123",
            JWT_SECRET="j" * 40,
            VOYAGE_API_KEY="v",
            NAMED_API_KEYS="hooks=ob_secret_value",
        )

    assert "ob_secret_value" not in str(excinfo.value)
