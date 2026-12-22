def headers(merchant, key="idem-001"):
    return {"X-Merchant-ID": merchant["merchant_id"], "Idempotency-Key": key}


def create_order(client, merchant, key="create-001", amount=12500):
    return client.post(
        "/api/v1/orders",
        headers=headers(merchant, key),
        json={"amount_paise": amount, "currency": "INR", "merchant_reference": "ORDER-1001"},
    )


def test_payment_lifecycle_posts_balanced_ledger_and_outbox(client, merchant):
    created = create_order(client, merchant)
    assert created.status_code == 201
    order = created.json()
    order_id = order["order_id"]

    authorized = client.post(
        f"/api/v1/orders/{order_id}/authorize",
        headers=headers(merchant, "auth-001"),
        json={"approved": True},
    )
    assert authorized.status_code == 200
    assert authorized.json()["payment_status"] == "AUTHORIZED"

    captured = client.post(
        f"/api/v1/orders/{order_id}/capture",
        headers=headers(merchant, "capture-001"),
    )
    assert captured.status_code == 200
    assert captured.json()["payment_status"] == "CAPTURED"

    entries = client.get(
        "/api/v1/ledger/entries", headers={"X-Merchant-ID": merchant["merchant_id"]},
        params={"order_id": order_id},
    ).json()
    assert len(entries) == 2
    assert {entry["direction"] for entry in entries} == {"DEBIT", "CREDIT"}
    assert sum(e["amount_paise"] for e in entries if e["direction"] == "DEBIT") == 12500
    assert sum(e["amount_paise"] for e in entries if e["direction"] == "CREDIT") == 12500

    summary = client.get("/api/v1/ledger/summary", headers={"X-Merchant-ID": merchant["merchant_id"]}).json()
    assert summary == {"debits_paise": 12500, "credits_paise": 12500, "balanced": True}

    outbox = client.get("/api/v1/outbox", headers={"X-Merchant-ID": merchant["merchant_id"]}).json()
    assert [event["event_type"] for event in outbox] == ["order.created", "payment.authorized", "payment.captured"]


def test_idempotent_create_replays_same_order(client, merchant):
    first = create_order(client, merchant, key="same-key")
    replay = create_order(client, merchant, key="same-key")
    assert first.status_code == 201
    assert replay.status_code == 201
    assert first.json()["order_id"] == replay.json()["order_id"]


def test_idempotency_key_cannot_be_reused_with_different_body(client, merchant):
    first = create_order(client, merchant, key="same-key", amount=12500)
    second = create_order(client, merchant, key="same-key", amount=20000)
    assert first.status_code == 201
    assert second.status_code == 409


def test_declined_payment_cannot_be_captured(client, merchant):
    order = create_order(client, merchant).json()
    order_id = order["order_id"]
    declined = client.post(
        f"/api/v1/orders/{order_id}/authorize", headers=headers(merchant, "auth-decline"),
        json={"approved": False},
    )
    assert declined.status_code == 200
    capture = client.post(
        f"/api/v1/orders/{order_id}/capture", headers=headers(merchant, "capture-decline"),
    )
    assert capture.status_code == 409


def test_partial_and_full_refunds_cannot_exceed_capture(client, merchant):
    order_id = create_order(client, merchant).json()["order_id"]
    client.post(f"/api/v1/orders/{order_id}/authorize", headers=headers(merchant, "auth"), json={"approved": True})
    client.post(f"/api/v1/orders/{order_id}/capture", headers=headers(merchant, "capture"))

    partial = client.post(
        f"/api/v1/orders/{order_id}/refund", headers=headers(merchant, "refund-1"),
        json={"amount_paise": 2500},
    )
    assert partial.status_code == 200
    assert partial.json()["payment_status"] == "PARTIALLY_REFUNDED"

    final = client.post(
        f"/api/v1/orders/{order_id}/refund", headers=headers(merchant, "refund-2"),
        json={"amount_paise": 10000},
    )
    assert final.status_code == 200
    assert final.json()["payment_status"] == "REFUNDED"

    excess = client.post(
        f"/api/v1/orders/{order_id}/refund", headers=headers(merchant, "refund-3"),
        json={"amount_paise": 1},
    )
    assert excess.status_code == 409

    summary = client.get("/api/v1/ledger/summary", headers={"X-Merchant-ID": merchant["merchant_id"]}).json()
    assert summary["balanced"] is True
    assert summary["debits_paise"] == summary["credits_paise"] == 25000


def test_settlement_reconciliation_detects_matches_and_exceptions(client, merchant):
    response = client.post(
        "/api/v1/reconciliation/preview",
        headers={"X-Merchant-ID": merchant["merchant_id"]},
        json={
            "expected": [
                {"provider_reference": "R-1", "amount_paise": 1000},
                {"provider_reference": "R-2", "amount_paise": 2000},
                {"provider_reference": "R-3", "amount_paise": 3000},
            ],
            "settled": [
                {"provider_reference": "R-1", "amount_paise": 1000},
                {"provider_reference": "R-2", "amount_paise": 1900},
                {"provider_reference": "R-4", "amount_paise": 4000},
            ],
        },
    )
    assert response.status_code == 200
    summary = response.json()["summary"]
    assert summary == {"AMOUNT_MISMATCH": 1, "MATCHED": 1, "MISSING_SETTLEMENT": 1, "UNEXPECTED_SETTLEMENT": 1}
