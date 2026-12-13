"""Regression tests for implemented authentication, tenancy, vendor, and account APIs."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from fastapi.testclient import TestClient

from app.models.account import Account
from app.models.membership import CompanyMembership, UserRole
from app.models.vendor import Vendor
from app.services.seed_service import STANDARD_MSME_COA
from conftest import add_vendor, login_headers, make_company, make_user


def test_health_reports_database_and_demo_mode(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "connected",
        "environment": "test",
        "ai_mode": "deterministic_demo",
    }


def test_valid_login_and_current_user(client: TestClient, db: Session) -> None:
    user = make_user(db, "owner@example.test")
    company = make_company(db, user)
    db.commit()

    headers = login_headers(client, user.email)
    response = client.get("/api/v1/auth/me", headers=headers)

    assert response.status_code == 200
    assert response.json()["user"]["email"] == user.email
    assert response.json()["active_company"]["id"] == company.id


def test_invalid_login_is_rejected(client: TestClient, db: Session) -> None:
    make_user(db, "owner@example.test")
    db.commit()

    response = client.post(
        "/api/v1/auth/login",
        json={"email": "owner@example.test", "password": "wrong-password"},
    )

    assert response.status_code == 401


def test_protected_vendor_route_rejects_anonymous_request(client: TestClient) -> None:
    response = client.get("/api/v1/vendors")

    assert response.status_code == 401


def test_company_list_is_limited_to_memberships(client: TestClient, db: Session) -> None:
    user = make_user(db, "member@example.test")
    own_company = make_company(db, user, number=1)
    other_user = make_user(db, "other@example.test")
    make_company(db, other_user, number=2)
    db.commit()

    response = client.get("/api/v1/companies", headers=login_headers(client, user.email))

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [own_company.id]


def test_company_creation_assigns_owner_and_seeds_default_accounts(
    client: TestClient, db: Session
) -> None:
    user = make_user(db, "creator@example.test")
    db.commit()
    headers = login_headers(client, user.email)
    from app.core.decimal_utils import compute_gstin_check_digit

    prefix = "27AABCS7777F1Z"
    response = client.post(
        "/api/v1/companies",
        headers=headers,
        json={
            "name": "Synthetic Created Company",
            "gstin": f"{prefix}{compute_gstin_check_digit(prefix)}",
        },
    )

    assert response.status_code == 201, response.text
    company = response.json()
    assert company["role"] == UserRole.OWNER.value
    membership = db.execute(
        select(CompanyMembership).where(
            CompanyMembership.company_id == company["id"],
            CompanyMembership.user_id == user.id,
        )
    ).scalar_one()
    assert membership.role == UserRole.OWNER.value
    accounts = db.execute(
        select(Account).where(Account.company_id == company["id"])
    ).scalars().all()
    assert len(accounts) == len(STANDARD_MSME_COA)
    assert {account.code for account in accounts} >= {"1010", "2100", "5100"}


def test_vendor_create_and_list_are_company_scoped(client: TestClient, db: Session) -> None:
    user = make_user(db, "vendor-owner@example.test")
    company = make_company(db, user, number=1)
    other_user = make_user(db, "vendor-other@example.test")
    other_company = make_company(db, other_user, number=2)
    add_vendor(db, other_company, "Other Tenant Vendor")
    db.commit()
    headers = login_headers(client, user.email)
    headers["X-Company-ID"] = company.id

    created = client.post(
        "/api/v1/vendors",
        headers=headers,
        json={"legal_name": "Synthetic Vendor"},
    )
    listed = client.get("/api/v1/vendors", headers=headers)

    assert created.status_code == 201, created.text
    assert created.json()["company_id"] == company.id
    assert listed.status_code == 200
    assert [item["legal_name"] for item in listed.json()["items"]] == ["Synthetic Vendor"]
    assert db.execute(
        select(func.count(Vendor.id)).where(Vendor.company_id == other_company.id)
    ).scalar_one() == 1


def test_vendor_route_rejects_another_company_header(client: TestClient, db: Session) -> None:
    user = make_user(db, "vendor-member@example.test")
    make_company(db, user, number=1)
    other_user = make_user(db, "vendor-tenant@example.test")
    other_company = make_company(db, other_user, number=2)
    db.commit()
    headers = login_headers(client, user.email)
    headers["X-Company-ID"] = other_company.id

    response = client.get("/api/v1/vendors", headers=headers)

    assert response.status_code == 403


def test_account_create_and_list_are_company_scoped(client: TestClient, db: Session) -> None:
    user = make_user(db, "account-owner@example.test")
    company = make_company(db, user, number=1)
    other_user = make_user(db, "account-other@example.test")
    other_company = make_company(db, other_user, number=2)
    db.commit()
    headers = login_headers(client, user.email)
    headers["X-Company-ID"] = company.id

    created = client.post(
        "/api/v1/accounts",
        headers=headers,
        json={"code": "5900", "name": "Synthetic Expense", "account_type": "EXPENSE"},
    )
    listed = client.get("/api/v1/accounts", headers=headers)

    assert created.status_code == 201, created.text
    assert created.json()["company_id"] == company.id
    assert created.json()["normal_balance"] == "DEBIT"
    assert all(item["company_id"] == company.id for item in listed.json()["items"])
    assert db.execute(
        select(func.count(Account.id)).where(
            Account.company_id == other_company.id,
            Account.code == "5900",
        )
    ).scalar_one() == 0


def test_account_route_rejects_another_company_header(client: TestClient, db: Session) -> None:
    user = make_user(db, "account-member@example.test")
    make_company(db, user, number=1)
    other_user = make_user(db, "account-tenant@example.test")
    other_company = make_company(db, other_user, number=2)
    db.commit()
    headers = login_headers(client, user.email)
    headers["X-Company-ID"] = other_company.id

    response = client.get("/api/v1/accounts", headers=headers)

    assert response.status_code == 403


def test_viewer_cannot_create_vendor_or_account(client: TestClient, db: Session) -> None:
    user = make_user(db, "viewer@example.test")
    company = make_company(db, user, role=UserRole.VIEWER)
    db.commit()
    headers = login_headers(client, user.email)
    headers["X-Company-ID"] = company.id

    vendor_response = client.post(
        "/api/v1/vendors", headers=headers, json={"legal_name": "Not Authorized"}
    )
    account_response = client.post(
        "/api/v1/accounts",
        headers=headers,
        json={"code": "5900", "name": "Not Authorized", "account_type": "EXPENSE"},
    )

    assert vendor_response.status_code == 403
    assert account_response.status_code == 403
