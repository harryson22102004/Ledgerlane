from datetime import datetime, timezone
import os
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import IdempotencyRecord, LedgerEntry, Merchant, Order, OutboxEvent, Payment
from .reconciliation import reconcile_settlement_rows
from .schemas import AuthorizeRequest, MerchantCreate, OrderCreate, ReconciliationRequest, RefundRequest
from .security import canonical_hash


app = FastAPI(
    title="LedgerLane API",
    description="A sandbox payment lifecycle, idempotency and double-entry ledger simulator.",
    version="1.0.0",
)

if os.getenv("LEDGERLANE_CREATE_TABLES", "true").lower() == "true":
    Base.metadata.create_all(bind=engine)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def require_merchant(db: Session, merchant_id: str) -> Merchant:
    merchant = db.get(Merchant, merchant_id)
    if merchant is None:
        raise HTTPException(status_code=401, detail="Unknown merchant")
    return merchant


def idempotent(db: Session, merchant_id: str, operation: str, key: str, payload: dict, action) -> dict:
    if not key or len(key) > 120:
        raise HTTPException(status_code=400, detail="A valid Idempotency-Key header is required")

    request_hash = canonical_hash(payload)
    existing = db.scalar(select(IdempotencyRecord).where(
        IdempotencyRecord.merchant_id == merchant_id,
        IdempotencyRecord.operation == operation,
        IdempotencyRecord.key == key,
    ))
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Idempotency key was already used with a different request")
        return existing.response_json

    try:
        response = action()
        db.add(IdempotencyRecord(
            merchant_id=merchant_id, operation=operation, key=key,
            request_hash=request_hash, response_json=response,
        ))
        db.commit()
        return response
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(IdempotencyRecord).where(
            IdempotencyRecord.merchant_id == merchant_id,
            IdempotencyRecord.operation == operation,
            IdempotencyRecord.key == key,
        ))
        if existing and existing.request_hash == request_hash:
            return existing.response_json
        if existing:
            raise HTTPException(status_code=409, detail="Idempotency key conflict")
        raise HTTPException(status_code=409, detail="Concurrent request conflict; retry with the same idempotency key")
    except Exception:
        db.rollback()
        raise


def add_outbox_event(db: Session, merchant_id: str, event_type: str, payload: dict) -> None:
    db.add(OutboxEvent(merchant_id=merchant_id, event_type=event_type, payload_json=payload))


def order_payload(order: Order, payment: Payment) -> dict:
    return {
        "order_id": order.id,
        "payment_id": payment.id,
        "merchant_id": order.merchant_id,
        "amount_paise": order.amount_paise,
        "currency": order.currency,
        "order_status": order.status,
        "payment_status": payment.status,
        "merchant_reference": order.merchant_reference,
    }


def get_owned_order(db: Session, merchant_id: str, order_id: str) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.merchant_id == merchant_id))
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


def add_balanced_journal(db: Session, merchant_id: str, payment_id: str, debit_account: str,
                         credit_account: str, amount_paise: int) -> str:
    journal_id = str(uuid.uuid4())
    db.add_all([
        LedgerEntry(journal_id=journal_id, payment_id=payment_id, merchant_id=merchant_id,
                    account=debit_account, direction="DEBIT", amount_paise=amount_paise),
        LedgerEntry(journal_id=journal_id, payment_id=payment_id, merchant_id=merchant_id,
                    account=credit_account, direction="CREDIT", amount_paise=amount_paise),
    ])
    return journal_id


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "ledgerlane"}


@app.post("/api/v1/merchants", status_code=status.HTTP_201_CREATED)
def create_merchant(body: MerchantCreate, db: Session = Depends(get_db)) -> dict:
    merchant = Merchant(name=body.name, webhook_secret=uuid.uuid4().hex + uuid.uuid4().hex)
    db.add(merchant)
    db.commit()
    return {"merchant_id": merchant.id, "name": merchant.name, "webhook_secret": merchant.webhook_secret}


@app.post("/api/v1/orders", status_code=status.HTTP_201_CREATED)
def create_order(body: OrderCreate, x_merchant_id: str = Header(...),
                 idempotency_key: str = Header(..., alias="Idempotency-Key"),
                 db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    payload = body.model_dump()

    def action() -> dict:
        order = Order(merchant_id=x_merchant_id, amount_paise=body.amount_paise,
                      currency=body.currency, merchant_reference=body.merchant_reference,
                      metadata_json=body.metadata)
        payment = Payment(merchant_id=x_merchant_id, amount_paise=body.amount_paise)
        order.payment = payment
        db.add(order)
        db.flush()
        response = order_payload(order, payment)
        add_outbox_event(db, x_merchant_id, "order.created", response)
        return response

    return idempotent(db, x_merchant_id, "create_order", idempotency_key, payload, action)


@app.get("/api/v1/orders/{order_id}")
def read_order(order_id: str, x_merchant_id: str = Header(...),
               db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    order = get_owned_order(db, x_merchant_id, order_id)
    if order.payment is None:
        raise HTTPException(status_code=500, detail="Payment record is missing")
    return order_payload(order, order.payment)


@app.post("/api/v1/orders/{order_id}/authorize")
def authorize_order(order_id: str, body: AuthorizeRequest, x_merchant_id: str = Header(...),
                    idempotency_key: str = Header(..., alias="Idempotency-Key"),
                    db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    payload = {"order_id": order_id, **body.model_dump()}

    def action() -> dict:
        order = get_owned_order(db, x_merchant_id, order_id)
        payment = order.payment
        if payment.status != "PENDING":
            raise HTTPException(status_code=409, detail=f"Cannot authorize payment in {payment.status} state")
        payment.status = "AUTHORIZED" if body.approved else "DECLINED"
        payment.provider_reference = f"SIM-{uuid.uuid4().hex[:12].upper()}"
        order.status = payment.status
        response = order_payload(order, payment)
        add_outbox_event(db, x_merchant_id, f"payment.{payment.status.lower()}", response)
        return response

    return idempotent(db, x_merchant_id, f"authorize:{order_id}", idempotency_key, payload, action)


@app.post("/api/v1/orders/{order_id}/capture")
def capture_order(order_id: str, x_merchant_id: str = Header(...),
                  idempotency_key: str = Header(..., alias="Idempotency-Key"),
                  db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    payload = {"order_id": order_id, "operation": "capture"}

    def action() -> dict:
        order = get_owned_order(db, x_merchant_id, order_id)
        payment = order.payment
        if payment.status != "AUTHORIZED":
            raise HTTPException(status_code=409, detail=f"Cannot capture payment in {payment.status} state")
        payment.status = "CAPTURED"
        order.status = "CAPTURED"
        journal_id = add_balanced_journal(db, x_merchant_id, payment.id, "PAYMENT_CLEARING",
                                          "MERCHANT_PAYABLE", payment.amount_paise)
        response = order_payload(order, payment)
        response["journal_id"] = journal_id
        add_outbox_event(db, x_merchant_id, "payment.captured", response)
        return response

    return idempotent(db, x_merchant_id, f"capture:{order_id}", idempotency_key, payload, action)


@app.post("/api/v1/orders/{order_id}/refund")
def refund_order(order_id: str, body: RefundRequest, x_merchant_id: str = Header(...),
                 idempotency_key: str = Header(..., alias="Idempotency-Key"),
                 db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    payload = {"order_id": order_id, **body.model_dump()}

    def action() -> dict:
        order = get_owned_order(db, x_merchant_id, order_id)
        payment = order.payment
        if payment.status not in {"CAPTURED", "PARTIALLY_REFUNDED"}:
            raise HTTPException(status_code=409, detail=f"Cannot refund payment in {payment.status} state")
        remaining = payment.amount_paise - payment.refunded_paise
        refund_amount = body.amount_paise if body.amount_paise is not None else remaining
        if refund_amount > remaining:
            raise HTTPException(status_code=422, detail="Refund exceeds the remaining captured amount")
        payment.refunded_paise += refund_amount
        payment.status = "REFUNDED" if payment.refunded_paise == payment.amount_paise else "PARTIALLY_REFUNDED"
        order.status = payment.status
        journal_id = add_balanced_journal(db, x_merchant_id, payment.id, "MERCHANT_PAYABLE",
                                          "CUSTOMER_REFUNDS_PAYABLE", refund_amount)
        response = order_payload(order, payment)
        response.update({"refunded_now_paise": refund_amount,
                         "total_refunded_paise": payment.refunded_paise, "journal_id": journal_id})
        add_outbox_event(db, x_merchant_id, "payment.refunded", response)
        return response

    return idempotent(db, x_merchant_id, f"refund:{order_id}", idempotency_key, payload, action)


@app.get("/api/v1/ledger/entries")
def ledger_entries(x_merchant_id: str = Header(...), order_id: str | None = None,
                   db: Session = Depends(get_db)) -> list[dict]:
    require_merchant(db, x_merchant_id)
    query = select(LedgerEntry).where(LedgerEntry.merchant_id == x_merchant_id)
    if order_id:
        payment = db.scalar(select(Payment).where(Payment.order_id == order_id,
                                                  Payment.merchant_id == x_merchant_id))
        if payment is None:
            raise HTTPException(status_code=404, detail="Payment not found")
        query = query.where(LedgerEntry.payment_id == payment.id)
    entries = db.scalars(query.order_by(LedgerEntry.created_at, LedgerEntry.id)).all()
    return [{"id": entry.id, "journal_id": entry.journal_id, "payment_id": entry.payment_id,
             "account": entry.account, "direction": entry.direction, "amount_paise": entry.amount_paise}
            for entry in entries]


@app.get("/api/v1/ledger/summary")
def ledger_summary(x_merchant_id: str = Header(...), db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    rows = db.execute(select(LedgerEntry.direction, func.sum(LedgerEntry.amount_paise))
                      .where(LedgerEntry.merchant_id == x_merchant_id)
                      .group_by(LedgerEntry.direction)).all()
    totals = {direction: int(amount or 0) for direction, amount in rows}
    debits = totals.get("DEBIT", 0)
    credits = totals.get("CREDIT", 0)
    return {"debits_paise": debits, "credits_paise": credits, "balanced": debits == credits}


@app.get("/api/v1/outbox")
def list_outbox(x_merchant_id: str = Header(...), db: Session = Depends(get_db)) -> list[dict]:
    require_merchant(db, x_merchant_id)
    events = db.scalars(select(OutboxEvent).where(OutboxEvent.merchant_id == x_merchant_id)
                        .order_by(OutboxEvent.created_at)).all()
    return [{"id": event.id, "event_type": event.event_type, "payload": event.payload_json,
             "status": event.status, "attempts": event.attempts} for event in events]


@app.post("/api/v1/reconciliation/preview")
def reconciliation_preview(body: ReconciliationRequest, x_merchant_id: str = Header(...),
                           db: Session = Depends(get_db)) -> dict:
    require_merchant(db, x_merchant_id)
    expected = [row.model_dump() for row in body.expected]
    settled = [row.model_dump() for row in body.settled]
    return reconcile_settlement_rows(expected, settled)
