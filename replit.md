# OANDA Forex Lab

A mobile-first forex research application for historical analysis, local paper
simulation, and OANDA Practice-only experimentation. It does not support
real-money trading.

## Run & Operate

- `bash scripts/dev.sh` — run the FastAPI service locally (port 8080)
- `bash scripts/run.sh` — run one FastAPI process on the configured port
- `pnpm run typecheck` — full typecheck across all packages
- `pnpm run build` — typecheck + build all packages
- `pnpm --filter @workspace/api-spec run codegen` — regenerate API hooks and Zod schemas from the OpenAPI spec
- `pnpm --filter @workspace/db run push` — push DB schema changes (dev only)
- `production_plan.md` — full architecture, implementation phases, safety
  constraints, and acceptance gates
- `IMPLEMENTATION_STATUS.md` — phase status and test evidence
- Environment settings and credential boundaries are documented in `README.md`.

## Stack

- Product architecture in `production_plan.md`: Python 3.12, FastAPI,
  Pydantic v2, SQLAlchemy 2, PostgreSQL, Alembic, and a React/TypeScript/Vite
  frontend.
- The workspace scaffold supplies pnpm, React/Vite, and TypeScript. The API
  runs FastAPI to match the production architecture; do not treat starter
  templates as the product architecture.

## Where things live

- `production_plan.md`: complete product specification.
- `AGENTS.md`: non-negotiable safety and implementation rules.
- `IMPLEMENTATION_STATUS.md`: phase gates and actual verification evidence.
- `lib/api-spec/openapi.yaml`: API contract source of truth.
- `artifacts/oanda-forex-lab/`: mobile-first web application.
- `artifacts/api-server/`: FastAPI service workflow; its `/api` path must match
  the OpenAPI contract and same-origin frontend client.

## Architecture decisions

- Keep broker access Practice-only; no live adapter or live-mode switch.
- The OANDA read adapter is GET-only. A separate fixed-host Practice order
  transport remains disabled unless every explicit owner and account gate is
  enabled.
- Default execution mode is simulation and default lifecycle state is paused.
- Broker secrets stay server-side and are not part of the frontend contract.

## Product

Phases 0–4 passed their documented acceptance gates. Phase 4 adds a Practice-
only executor, reconciliation, and recovery. Its automated gate used offline
fixtures only. Phase 5 is the mobile dashboard and audit controls. Keep
Practice mutation disabled until the owner separately approves it; later
phases remain blocked until each documented acceptance gate passes.

## User preferences

_Populate as you build — explicit user instructions worth remembering across sessions._

## Gotchas

- Run `pnpm --filter @workspace/api-spec run codegen` after every OpenAPI
  change.
- Do not begin Phase 1 until the Phase 0 gate passes.

## Pointers

- See the `pnpm-workspace` skill for workspace structure, TypeScript setup, and package details
