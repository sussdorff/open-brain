"""`ob-personal`: host-local CLI for the federated personal plane.

Separate from `ob` and from the Open Brain MCP server on purpose: personal
sources are reachable only on the host that runs this command.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from open_brain.personal_plane.answer import AnswerRequest, answer_question
from open_brain.personal_plane.authz import PolicyError, revoke_source, verify_revocation
from open_brain.personal_plane.blind_pairs import (
    ACCEPTANCE_PAIRS,
    PAIRS_SCHEMA,
    BlindEvalError,
    make_sheet,
    score_sheet,
)
from open_brain.personal_plane.config import ConfigError
from open_brain.personal_plane.coverage import LedgerError, check_ledger
from open_brain.personal_plane.eval_harness import EvalSetError, freeze_eval_set, load_eval_set, run_eval
from open_brain.personal_plane.federation import federated_retrieve
from open_brain.personal_plane.plane import DEFAULT_CONFIG_PATH, Plane, load_plane_config, make_llm
from open_brain.personal_plane.voice import (
    DraftRequest,
    VoicePackError,
    generate_baseline,
    generate_draft,
    require_draft_consumer,
    load_voice_pack,
)

EXIT_FAILED = 1
EXIT_CONFIG = 2


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _plane(args: argparse.Namespace) -> Plane:
    return Plane.from_config(load_plane_config(Path(args.config)))


def _llm(plane: Plane):
    if plane.config.llm is None:
        raise ConfigError("[llm] is not configured")
    return make_llm(plane.config.llm)


def _require_disk(plane: Plane):
    if plane.disk_index is None:
        raise ConfigError("[disk] is not configured")
    return plane.disk_index


def _ledger_report(ledgers: dict) -> int:
    report, closed = [], True
    for ledger in ledgers.values():
        entry = ledger.to_dict()
        try:
            check_ledger(ledger)
            entry["closed"] = True
        except LedgerError as exc:
            entry["closed"] = False
            entry["problem"] = str(exc)
            closed = False
        report.append(entry)
    _print({"roots": report, "closed": closed})
    return 0 if closed else EXIT_FAILED


def cmd_index(args: argparse.Namespace) -> int:
    return _ledger_report(_require_disk(_plane(args)).refresh())


def cmd_ledger(args: argparse.Namespace) -> int:
    return _ledger_report(_require_disk(_plane(args)).ledgers())


def cmd_search(args: argparse.Namespace) -> int:
    plane = _plane(args)
    envelope = asyncio.run(
        federated_retrieve(args.query, plane.sources(), plane.config.consumer(args.consumer), plane.state, limit_per_source=args.limit)
    )
    if args.render:
        print(envelope.render())
    else:
        _print(envelope.to_dict())
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    plane = _plane(args)
    result = asyncio.run(
        answer_question(
            AnswerRequest(question=args.question, use_cache=not args.no_cache),
            sources=plane.sources(),
            consumer=plane.config.consumer(),
            state=plane.state,
            llm=_llm(plane),
        )
    )
    _print(result.to_dict())
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    plane = _plane(args)
    report = revoke_source(args.source_id, state=plane.state, disk_index=plane.disk_index, reason=args.reason)
    check = verify_revocation(args.source_id, state=plane.state, disk_index=plane.disk_index)
    _print({"report": report.__dict__, "verification": {**check.__dict__, "ok": check.ok}})
    return 0 if check.ok else EXIT_FAILED


def cmd_verify_revocation(args: argparse.Namespace) -> int:
    plane = _plane(args)
    check = verify_revocation(args.source_id, state=plane.state, disk_index=plane.disk_index)
    _print({**check.__dict__, "ok": check.ok})
    return 0 if check.ok else EXIT_FAILED


def cmd_voice_validate(args: argparse.Namespace) -> int:
    pack = load_voice_pack(Path(args.pack), min_per_register=args.min_per_register)
    _print({"owner": pack.owner, "registers": {r: len(pack.for_register(r)) for r in sorted(pack.registers())}})
    return 0


def _draft_request(plane: Plane, args: argparse.Namespace, incoming: str, intent: str, query: str | None) -> DraftRequest:
    envelope = None
    if query:
        envelope = asyncio.run(federated_retrieve(query, plane.sources(), plane.config.consumer(), plane.state))
    return DraftRequest(register=args.register, incoming=incoming, intent=intent, envelope=envelope)


def cmd_draft(args: argparse.Namespace) -> int:
    plane = _plane(args)
    pack = load_voice_pack(Path(args.pack))
    require_draft_consumer(plane.config.consumer())  # before retrieval sends the evidence query anywhere
    request = _draft_request(plane, args, Path(args.incoming).read_text(encoding="utf-8"), args.intent, args.evidence_query)
    draft = asyncio.run(generate_draft(request, pack, _llm(plane), consumer=plane.config.consumer()))
    _print(draft.to_dict())
    return 0 if not draft.soul_violations else EXIT_FAILED


def cmd_blind_pairs(args: argparse.Namespace) -> int:
    """Generate grounded and baseline drafts for each request (fact-matched)."""
    plane = _plane(args)
    pack = load_voice_pack(Path(args.pack))
    consumer = plane.config.consumer()
    require_draft_consumer(consumer)
    llm = _llm(plane)
    requests = json.loads(Path(args.requests).read_text(encoding="utf-8"))
    pairs = []
    for item in requests:
        request = DraftRequest(
            register=item["register"],
            incoming=item["incoming"],
            intent=item.get("intent", ""),
            envelope=asyncio.run(federated_retrieve(item["evidence_query"], plane.sources(), plane.config.consumer(), plane.state))
            if item.get("evidence_query")
            else None,
        )
        grounded = asyncio.run(generate_draft(request, pack, llm, consumer=consumer))
        baseline = asyncio.run(generate_baseline(request, pack, llm, consumer=consumer))
        pairs.append({"pair_id": item["pair_id"], "context": item["incoming"], "grounded": grounded.to_dict(), "baseline": baseline.to_dict()})
    Path(args.out).write_text(json.dumps({"schema": PAIRS_SCHEMA, "pairs": pairs}, ensure_ascii=False, indent=2), encoding="utf-8")
    _print({"pairs": len(pairs), "out": args.out})
    return 0


def cmd_blind_make(args: argparse.Namespace) -> int:
    make_sheet(Path(args.pairs), Path(args.sheet), Path(args.key), seed=args.seed, expected=args.expected)
    _print({"sheet": args.sheet, "key": args.key})
    return 0


def cmd_blind_score(args: argparse.Namespace) -> int:
    score = score_sheet(Path(args.sheet), Path(args.key), Path(args.pairs), expected=args.expected)
    _print(score.to_dict())
    return 0 if score.passed else EXIT_FAILED


def cmd_eval_freeze(args: argparse.Namespace) -> int:
    _print({"frozen_sha256": freeze_eval_set(Path(args.set))})
    return 0


def cmd_eval_validate(args: argparse.Namespace) -> int:
    cases = load_eval_set(Path(args.set), require_frozen=not args.unfrozen)
    _print({"cases": len(cases)})
    return 0


def cmd_eval_run(args: argparse.Namespace) -> int:
    plane = _plane(args)
    cases = load_eval_set(Path(args.set))
    sources = plane.sources()
    llm = _llm(plane)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    async def answer(question: str):
        return await answer_question(
            AnswerRequest(question=question, use_cache=False),
            sources=sources,
            consumer=plane.config.consumer(),
            state=plane.state,
            llm=llm,
        )

    card = asyncio.run(run_eval(cases, answer, sources, log_path=out / "cases.jsonl"))
    (out / "scorecard.json").write_text(json.dumps(card.to_dict(), indent=2), encoding="utf-8")
    _print(card.to_dict())
    return 0 if card.passed else EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ob-personal", description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH.expanduser()), help="plane TOML configuration")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("index", help="re-scan disk roots and print the coverage ledger").set_defaults(func=cmd_index)
    sub.add_parser("ledger", help="print the coverage ledger; exit 1 unless closed").set_defaults(func=cmd_ledger)

    p = sub.add_parser("search", help="federated retrieval into the evidence envelope")
    p.add_argument("query")
    p.add_argument("--consumer")
    p.add_argument("--limit", type=int, default=5)
    p.add_argument("--render", action="store_true", help="print the <untrusted-data> rendering")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("ask", help="answer with verified citations or abstain")
    p.add_argument("question")
    p.add_argument("--no-cache", action="store_true")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("revoke", help="revoke a source (id, or prefix ending in /) and flush local copies")
    p.add_argument("source_id")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("verify-revocation", help="prove no local copy of a revoked source is left")
    p.add_argument("source_id")
    p.set_defaults(func=cmd_verify_revocation)

    voice = sub.add_parser("voice", help="voice exemplar pack").add_subparsers(dest="voice_command", required=True)
    p = voice.add_parser("validate")
    p.add_argument("pack")
    p.add_argument("--min-per-register", type=int, default=3)
    p.set_defaults(func=cmd_voice_validate)

    p = sub.add_parser("draft", help="draft a reply in the owner's voice (never sends)")
    p.add_argument("--pack", required=True)
    p.add_argument("--register", required=True)
    p.add_argument("--incoming", required=True, help="file holding the incoming message")
    p.add_argument("--intent", default="")
    p.add_argument("--evidence-query")
    p.set_defaults(func=cmd_draft)

    blind = sub.add_parser("blind", help="blind pair draft evaluation").add_subparsers(dest="blind_command", required=True)
    p = blind.add_parser("pairs")
    p.add_argument("--pack", required=True)
    p.add_argument("--requests", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_blind_pairs)
    for name, func in (("make", cmd_blind_make), ("score", cmd_blind_score)):
        p = blind.add_parser(name)
        p.add_argument("--pairs", required=True)
        p.add_argument("--sheet", required=True)
        p.add_argument("--key", required=True)
        p.add_argument("--expected", type=int, default=ACCEPTANCE_PAIRS)
        if name == "make":
            p.add_argument("--seed", type=int, required=True)
        p.set_defaults(func=func)

    evaluation = sub.add_parser("eval", help="frozen question-set evaluation").add_subparsers(dest="eval_command", required=True)
    p = evaluation.add_parser("freeze")
    p.add_argument("set")
    p.set_defaults(func=cmd_eval_freeze)
    p = evaluation.add_parser("validate")
    p.add_argument("set")
    p.add_argument("--unfrozen", action="store_true")
    p.set_defaults(func=cmd_eval_validate)
    p = evaluation.add_parser("run")
    p.add_argument("set")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_eval_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (ConfigError, PolicyError, VoicePackError, EvalSetError, BlindEvalError) as exc:
        print(f"ob-personal: {exc}", file=sys.stderr)
        return EXIT_CONFIG


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
