"""Plane configuration and wiring for the `ob-personal` CLI.

The plane runs on the host that owns the personal data, with its own
configuration file; it needs none of the Open Brain server settings.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from open_brain.personal_plane.authz import ConsumerPolicy, PolicyError
from open_brain.personal_plane.config import (
    ConfigError,
    DiskIndexConfig,
    parse_disk_index_config,
    read_toml,
)
from open_brain.personal_plane.disk_index import DiskIndex
from open_brain.personal_plane.sources import (
    DiskEvidenceSource,
    EvidenceSource,
    OpenBrainEvidenceSource,
    PaperlessEvidenceSource,
)
from open_brain.personal_plane.state import PlaneState

DEFAULT_CONFIG_PATH = Path("~/.config/open-brain/personal-plane.toml")
_TOP_KEYS = {"state_path", "answer_consumer", "disk", "paperless", "openbrain", "llm", "consumers"}
_LLM_TIMEOUT_SECONDS = 120.0
_ENDPOINT_KINDS = frozenset({"cloud_llm", "local_model", "reranker"})
_OPENBRAIN_ACK = (
    "[openbrain] enabled = true needs query_egress_acknowledged = true: the Open Brain server "
    "embeds each federated question at Voyage and its search updates the recall priority of returned memories"
)


@dataclass(frozen=True)
class LlmConfig:
    """An OpenAI-compatible chat completions endpoint (OpenRouter, a proxy, a local model)."""

    base_url: str
    model: str
    api_key_env: str | None = None
    openrouter_data_collection: str | None = None
    max_tokens: int = 1024


@dataclass(frozen=True)
class PlaneConfig:
    state_path: Path
    answer_consumer: str
    consumers: dict[str, ConsumerPolicy]
    disk: DiskIndexConfig | None = None
    paperless_base_url: str | None = None
    paperless_token_env: str | None = None
    openbrain_enabled: bool = False
    llm: LlmConfig | None = None

    def consumer(self, name: str | None = None) -> ConsumerPolicy:
        key = name or self.answer_consumer
        if key not in self.consumers:
            raise ConfigError(f"unknown consumer {key!r}")
        return self.consumers[key]


def _flag(table: dict[str, Any], key: str, default: bool) -> bool:
    """Consent and retention flags must be TOML booleans; a string such as "false" is refused."""
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false, not {value!r}")
    return value


def load_plane_config(path: Path) -> PlaneConfig:
    raw = read_toml(path.expanduser())
    unknown = sorted(set(raw) - _TOP_KEYS)
    if unknown:
        raise ConfigError(f"unknown plane config keys: {', '.join(unknown)}")
    consumers: dict[str, ConsumerPolicy] = {}
    for item in raw.get("consumers", []):
        try:
            policy = ConsumerPolicy(
                name=str(item["name"]),
                kind=str(item["kind"]),
                personal_evidence_allowed=_flag(item, "personal_evidence_allowed", False),
                retains_responses=_flag(item, "retains_responses", True),
                endpoint=str(item["endpoint"]).rstrip("/") if item.get("endpoint") else None,
                draft_inputs_allowed=_flag(item, "draft_inputs_allowed", False),
            )
        except (KeyError, TypeError, PolicyError) as exc:
            raise ConfigError(f"invalid consumer {item!r}: {exc}") from exc
        if policy.name in consumers:
            raise ConfigError(f"duplicate consumer {policy.name!r}")
        receives_private = policy.personal_evidence_allowed or policy.draft_inputs_allowed or policy.kind == "local_model"
        if receives_private and "retains_responses" not in item:
            raise ConfigError(f"consumer {policy.name!r} must declare retains_responses explicitly")
        if receives_private and policy.kind in _ENDPOINT_KINDS and not policy.endpoint:
            raise ConfigError(f"consumer {policy.name!r} must declare the endpoint it is approved for")
        consumers[policy.name] = policy
    answer_consumer = str(raw.get("answer_consumer", ""))
    if answer_consumer not in consumers:
        raise ConfigError("answer_consumer must name a declared consumer")
    paperless = raw.get("paperless", {})
    llm_raw = raw.get("llm")
    llm = None
    if isinstance(llm_raw, dict):
        if not llm_raw.get("base_url") or not llm_raw.get("model"):
            raise ConfigError("[llm] needs base_url and model")
        llm = LlmConfig(
            base_url=str(llm_raw["base_url"]).rstrip("/"),
            model=str(llm_raw["model"]),
            api_key_env=llm_raw.get("api_key_env"),
            openrouter_data_collection=llm_raw.get("openrouter_data_collection"),
            max_tokens=int(llm_raw.get("max_tokens", 1024)),
        )
        _check_llm_binding(llm, consumers[answer_consumer])
    openbrain = raw.get("openbrain", {})
    openbrain_enabled = _flag(openbrain, "enabled", False)
    if openbrain_enabled and openbrain.get("query_egress_acknowledged") is not True:
        raise ConfigError(_OPENBRAIN_ACK)
    return PlaneConfig(
        state_path=Path(str(raw.get("state_path", "~/.local/state/open-brain/personal/plane-state.sqlite3"))).expanduser(),
        answer_consumer=answer_consumer,
        consumers=consumers,
        disk=parse_disk_index_config(raw["disk"]) if "disk" in raw else None,
        paperless_base_url=paperless.get("base_url"),
        paperless_token_env=paperless.get("token_env"),
        openbrain_enabled=openbrain_enabled,
        llm=llm,
    )


def _check_llm_binding(llm: LlmConfig, consumer: ConsumerPolicy) -> None:
    """The model endpoint must be the one the answer consumer's approval names."""
    if consumer.kind not in {"cloud_llm", "local_model"}:
        raise ConfigError(f"answer_consumer {consumer.name!r} must be a cloud_llm or local_model consumer")
    if consumer.endpoint != llm.base_url:
        raise ConfigError(
            f"[llm] base_url {llm.base_url} is not the endpoint consumer {consumer.name!r} is approved for"
        )
    private = consumer.may_receive_personal or consumer.may_receive_draft_inputs
    if private and urlparse(llm.base_url).hostname == "openrouter.ai" and llm.openrouter_data_collection != "deny":
        raise ConfigError('[llm] on openrouter.ai needs openrouter_data_collection = "deny" for personal text')


@dataclass
class Plane:
    config: PlaneConfig
    state: PlaneState
    disk_index: DiskIndex | None

    @classmethod
    def from_config(cls, config: PlaneConfig) -> Plane:
        state = PlaneState(config.state_path)
        disk_index = DiskIndex(config.disk, revoked=state.is_revoked) if config.disk else None
        return cls(config=config, state=state, disk_index=disk_index)

    def sources(self) -> list[EvidenceSource]:
        sources: list[EvidenceSource] = []
        if self.disk_index is not None:
            sources.append(DiskEvidenceSource(self.disk_index))
        if self.config.paperless_base_url:
            token = os.environ.get(self.config.paperless_token_env or "", "")
            sources.append(PaperlessEvidenceSource(self.config.paperless_base_url, token, state=self.state))
        if self.config.openbrain_enabled:
            sources.append(OpenBrainEvidenceSource.from_mcp_client(revoked=self.state.is_revoked))
        return sources


def make_llm(config: LlmConfig, *, http_client: httpx.AsyncClient | None = None):
    """Chat-completions caller for an OpenAI-compatible endpoint."""

    async def call(prompt: str) -> str:
        headers = {"Content-Type": "application/json"}
        if config.api_key_env:
            key = os.environ.get(config.api_key_env)
            if not key:
                raise ConfigError(f"environment variable {config.api_key_env} is not set")
            headers["Authorization"] = f"Bearer {key}"
        body: dict[str, Any] = {
            "model": config.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": config.max_tokens,
        }
        if config.openrouter_data_collection:
            body["provider"] = {"data_collection": config.openrouter_data_collection}
        url = f"{config.base_url}/chat/completions"
        if http_client is not None:
            response = await http_client.post(url, json=body, headers=headers, timeout=_LLM_TIMEOUT_SECONDS)
        else:
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT_SECONDS) as client:
                response = await client.post(url, json=body, headers=headers)
        response.raise_for_status()
        return str(response.json()["choices"][0]["message"]["content"])

    return call
