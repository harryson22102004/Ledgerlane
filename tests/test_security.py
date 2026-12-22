from app.security import sign_webhook, verify_webhook


def test_webhook_signature_verifies_and_rejects_tampering():
    payload = {"event": "payment.captured", "amount_paise": 12500}
    signature = sign_webhook(payload, "local-demo-secret")
    assert verify_webhook(payload, "local-demo-secret", signature)
    assert not verify_webhook({**payload, "amount_paise": 500}, "local-demo-secret", signature)
