# Contributing to open-brain

Thank you for your interest in contributing to open-brain! This document provides guidelines for contributing to the project.

## Getting Started

### Prerequisites

- Python 3.14 or newer, on the latest patch of its minor line (`uv python install 3.14`, then `uv python upgrade`)
- The latest released [uv](https://docs.astral.sh/uv/) for dependency management (`uv self update`)
- Postgres 17+ with pgvector extension (or use Docker)
- A [Voyage AI](https://www.voyageai.com/) API key for embeddings

### Development Setup

The canonical origin and development git repository is `https://git.cognovis.de/cognovis/open-brain`.
`https://github.com/sussdorff/open-brain` is a public read-only mirror, not origin.

The development dependency graph includes a package from the Cognovis PyPI index.
Before the first `uv sync`, authenticate `uv` with a Forgejo token scoped only to
`read:package`:

```bash
uv auth login https://git.cognovis.de \
  --username <forgejo-username> \
  --token <read-package-token>
```

Keep the token in `uv`'s authentication store; never commit it, add it to a
project `.env` file, or use a package-write token for dependency resolution.

Operators install the published wheel from the Cognovis PyPI index. Keep uv on the latest release (`uv self update`) and Python on the latest 3.14 patch (`uv python upgrade 3.14`) before installing.

```bash
uv tool install --python 3.14 --index-url https://git.cognovis.de/api/packages/cognovis/pypi/simple open-brain
```

```bash
# Clone the canonical Forgejo origin
git clone https://git.cognovis.de/cognovis/open-brain.git
cd open-brain

# Install the git hooks: pre-commit runs the fast test suite, pre-push runs
# the toolchain version check (scripts/dev/preflight.sh). With a global
# core.hooksPath (fleet hosts: ~/.githooks) nothing is installed; the global
# pre-push already runs scripts/dev/preflight.sh.
bash scripts/install-hooks.sh

# Install dependencies
cd python
uv sync --dev

# Run tests (no external services needed)
uv run pytest -m "not integration"

# Run all tests (requires VOYAGE_API_KEY)
VOYAGE_API_KEY=your-key uv run pytest
```

### Running Locally with Docker

```bash
cp .env.example .env
# Edit .env with your API keys and secrets
docker compose up -d
curl http://localhost:8091/health
```

## Making Changes

### Branch Naming

Use the pattern: `type/short-description`

Examples: `feat/timeline-pagination`, `fix/search-empty-query`, `docs/architecture`

### Code Style

- Follow existing patterns in the codebase
- Use type hints for function signatures
- Keep functions focused and testable
- No unnecessary abstractions — simple and direct

### Testing

All changes should include tests. The test suite uses pytest with mocked asyncpg for unit tests.

```bash
cd python

# Run all unit tests
uv run pytest -m "not integration"

# Run a specific test file
uv run pytest tests/test_search.py

# Run with verbose output
uv run pytest -v
```

### Commit Messages

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
feat(search): add date range filter to hybrid search
fix(triage): exclude materialized memories from queries
docs(readme): update quick start instructions
```

## Pull Request Process

1. Create a feature branch from `main`
2. Make your changes with tests
3. Ensure all tests pass: `uv run pytest -m "not integration"`
4. Submit a PR with a clear description of what and why
5. Address any review feedback

### Releases

There is no manual release step. After a pull request lands, cognovis-release
releases the `open-brain` package if the landed commit touches it
(`.cognovis/repo.toml`): it assigns the next CalVer version (`YYYY.M.MICRO`,
tag `vYYYY.MM.MICRO`), builds the wheel with `scripts/release/package.py`,
publishes it to the Cognovis package index and tags the commit. Do not bump the
version, add a `CHANGELOG.md` entry for a release, or push a release tag; the
pull request description becomes the release note. An operator catches up a
missed release with `cognovis-release open-brain` on the operator host. See
`AGENTS.md`, section "Releasing".

### PR Description Template

```
## Summary
Brief description of the change.

## Motivation
Why is this change needed?

## Test Plan
How was this tested?
```

## Architecture Overview

See [docs/architecture.md](docs/architecture.md) for a detailed overview of the system design, including:
- Hybrid search algorithm (pgvector + tsvector + RRF)
- Memory lifecycle (save → embed → search → refine → triage)
- OAuth 2.1 authentication flow

## Reporting Issues

- Use GitHub Issues for bug reports and feature requests
- Include reproduction steps for bugs
- For security vulnerabilities, see [SECURITY.md](SECURITY.md)

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
