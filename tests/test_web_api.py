from fastapi.testclient import TestClient

from app import app

client = TestClient(app)


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_homepage_is_served():
    response = client.get("/")
    assert response.status_code == 200
    assert "Pricing workbench" in response.text


def test_quote_uses_pricing_engine():
    response = client.post(
        "/api/quote",
        json={
            "items": [
                {
                    "item_id": "WEB-TEST-1",
                    "name": "JEE Live Batch",
                    "exam": "JEE",
                    "course_type": "full_course",
                    "category": "online_coaching",
                    "unit_price": "45000.00",
                    "quantity": 1,
                }
            ],
            "student_id": "WEB-TEST-STUDENT",
            "billing_state": "KA",
            "payment_mode": "UPI",
            "first_time_buyer": True,
            "coupons": ["WELCOME10"],
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["grand_total"]
    assert data["line_items"][0]["name"] == "JEE Live Batch"
    assert data["config_checksum"]
