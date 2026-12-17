# Dograh - Project Overview

Dograh is a voice AI platform for building and deploying conversational AI agents with telephony and WebRTC support.

## Project Structure

```
dograh/
├── api/              # Backend - FastAPI application
├── ui/               # Frontend - Next.js application
├── scripts/          # Helper scripts for local development
├── docs/             # Mintlify documentation
├── pipecat/          # Pipecat framework (git submodule)
├── docker-compose.yaml       # Production/OSS deployment
├── docker-compose-local.yaml # Local development services
```

## Tech Stack

- **Backend**: Python with FastAPI
- **Frontend**: Next.js 15 with React 19, TypeScript, Tailwind CSS
- **Database**: PostgreSQL with SQLAlchemy (async)
- **Cache/Queue**: Redis with ARQ for background tasks
- **Storage**: MinIO (S3-compatible) for audio files

## CI is local: run it before every PR

GitHub Actions does not run for this repository any more. Before pushing a PR,
run the local CI and put its result line in the PR description:

```bash
./scripts/ci/run.sh fast
```

Exit 0 is a pass; **3 (INCOMPLETE) is not a pass** -- say which checks could
not run. It needs Python 3.13 (3.12 for Hopvoice), Node 22 and Docker; see
`scripts/ci/README.md`. Do not add GitHub Actions workflows.

## Local Development

Contributor setup and service startup are documented in `docs/contribution/setup.mdx`.

## Environment Configuration

- `api/.env` - Backend environment variables. Source this when running repo-owned backend scripts against the dev DB (e.g. `python -m scripts.dump_docs_openapi`).
- `api/.env.test` - Test-only environment variables. Source this when running pytest so tests hit the test DB and never the dev/prod credentials in `api/.env`.
- `ui/.env` - Frontend environment variables

Typical invocation:

```bash
# Tests
source venv/bin/activate && set -a && source api/.env.test && set +a && python -m pytest api/tests/...

# Backend scripts
source venv/bin/activate && set -a && source api/.env && set +a && python -m scripts.dump_docs_openapi
```

## Music pilot CI exception (Depot)
Music-only validation runs in Depot CI under `.depot/workflows/music-ui-check.yml`; the independent Hoppwhistle Music release pipeline builds the exact reviewed Dograh commit. Do not use GitHub Actions, shared deployment scripts, or production Docker builds. Never rerun Music provisioning; the existing production workspace is verified. This does not migrate other applications or workflows.
