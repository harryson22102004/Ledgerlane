# LedgerLane - Payment Processing & Ledger Simulator

LedgerLane is a backend engineering portfolio project that simulates a merchant payment lifecycle. It focuses on correctness and reliability concerns found in payment systems: REST API design, idempotent requests, payment state transitions, double-entry bookkeeping, durable event recording, relational data modelling, and integration tests.

> **Scope and safety:** This is an educational simulator. It does not connect to banks, card networks, UPI, or real payment credentials and must not be used to process real money.

## Why this project exists

Payment systems must handle retries, duplicate requests, state transitions and financial records consistently. A network timeout can leave a client unsure whether an operation succeeded. LedgerLane demonstrates how an idempotency key and a database uniqueness constraint can prevent the same logical request from creating a second order or capture.

## Architecture

```text
Merchant Client
      |
      v
FastAPI REST API
      |
      +---- Merchant boundary (X-Merchant-ID)
      |
      +---- Idempotency service (scoped key + request hash)
      |
      +---- Payment state machine
      |
      +---- SQLAlchemy transaction
                |
                +---- Orders / Payments
                +---- Idempotency Records
                +---- Double-entry Ledger
                +---- Transactional Outbox
```

## Implemented features

- Merchant-scoped order creation and lookup.
- Payment states: `PENDING`, `AUTHORIZED`, `DECLINED`, `CAPTURED`, `PARTIALLY_REFUNDED`, and `REFUNDED`.
- Idempotency keys scoped by merchant and operation. Repeating the same request returns the original response; reusing a key with a different payload returns HTTP 409.
- Integer paise for money values to avoid floating-point rounding errors.
- Double-entry journals: every capture or refund creates a debit and a matching credit.
- Partial and full refunds with over-refund protection.
- Transactional outbox rows created in the same database transaction as payment state changes.
- Settlement reconciliation preview that identifies matched, missing, unexpected, duplicate and amount-mismatch rows.
- HMAC-SHA256 webhook-signature helper.
- Merchant isolation on order and ledger queries.
- Automated API tests for lifecycle, replay, conflict, decline, refunds and ledger balance.
- PostgreSQL Docker Compose setup; SQLite quick-start for local development.

## Quick start (Python 3.10+)

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open the interactive API docs at `http://127.0.0.1:8000/docs`.

Run tests:

```bash
pytest -q
```

## PostgreSQL with Docker

```bash
docker compose up --build
```

The API is available at `http://localhost:8000` and PostgreSQL is exposed on port `5432` for local development.

## Example workflow

1. Create a merchant:

```bash
curl -X POST http://localhost:8000/api/v1/merchants \
  -H "Content-Type: application/json" \
  -d '{"name":"Demo Store"}'
```

2. Create an order using the returned `merchant_id`:

```bash
curl -X POST http://localhost:8000/api/v1/orders \
  -H "Content-Type: application/json" \
  -H "X-Merchant-ID: <merchant_id>" \
  -H "Idempotency-Key: order-1001" \
  -d '{"amount_paise":12500,"currency":"INR","merchant_reference":"ORDER-1001"}'
```

3. Authorize, capture and refund:

```bash
curl -X POST http://localhost:8000/api/v1/orders/<order_id>/authorize \
  -H "Content-Type: application/json" \
  -H "X-Merchant-ID: <merchant_id>" \
  -H "Idempotency-Key: authorize-1001" \
  -d '{"approved":true}'

curl -X POST http://localhost:8000/api/v1/orders/<order_id>/capture \
  -H "X-Merchant-ID: <merchant_id>" \
  -H "Idempotency-Key: capture-1001"

curl -X POST http://localhost:8000/api/v1/orders/<order_id>/refund \
  -H "Content-Type: application/json" \
  -H "X-Merchant-ID: <merchant_id>" \
  -H "Idempotency-Key: refund-1001" \
  -d '{"amount_paise":2500,"reason":"CUSTOMER_REQUEST"}'
```

4. Inspect the ledger and event outbox:

```bash
curl http://localhost:8000/api/v1/ledger/summary -H "X-Merchant-ID: <merchant_id>"
curl http://localhost:8000/api/v1/outbox -H "X-Merchant-ID: <merchant_id>"
```

## API surface

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/merchants` | Create a demo merchant |
| `POST` | `/api/v1/orders` | Create an order and pending payment |
| `GET` | `/api/v1/orders/{order_id}` | Retrieve merchant-owned order |
| `POST` | `/api/v1/orders/{order_id}/authorize` | Simulate provider approval/decline |
| `POST` | `/api/v1/orders/{order_id}/capture` | Capture an authorized payment |
| `POST` | `/api/v1/orders/{order_id}/refund` | Issue partial/full simulated refund |
| `GET` | `/api/v1/ledger/entries` | Inspect ledger rows |
| `GET` | `/api/v1/ledger/summary` | Verify debit/credit equality |
| `GET` | `/api/v1/outbox` | Inspect durable domain events |
| `POST` | `/api/v1/reconciliation/preview` | Compare expected payments with settlement rows |

## Engineering decisions

- Amounts are represented as integer paise, never binary floating-point.
- An idempotency record and its business operation are committed together.
- The database has a unique constraint on `(merchant_id, operation, key)` as a second line of defence.
- Order and ledger queries are scoped to the merchant identifier supplied by the caller.
- The outbox stores events transactionally. A production dispatcher, retry scheduler and dead-letter workflow are intentionally left as future work.
- The mock authorization outcome stands in for an external payment provider; it is not a live gateway integration.

## Next improvements

- Add API-key authentication and key rotation instead of accepting a demo merchant identifier.
- Add a background outbox dispatcher with exponential backoff, retry limits and dead-letter handling.
- Add webhook destination registration, delivery receipts and signature verification at the receiver.
- Add settlement-file ingestion and reconciliation with unmatched/duplicate/mismatched rows.
- Add PostgreSQL concurrency tests with Testcontainers and load tests with k6.
- Add database migrations with Alembic and structured metrics/tracing.

## Tech stack

Python 3.11, FastAPI, SQLAlchemy 2, SQLite/PostgreSQL, Pydantic, pytest, Docker Compose, GitHub Actions.
