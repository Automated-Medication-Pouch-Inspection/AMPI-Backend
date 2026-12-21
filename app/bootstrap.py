import argparse
from getpass import getpass

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import password_hasher
from app.core.config import Settings
from app.db.connection import create_db_engine
from app.db.models import Account, Device, Membership, Pharmacy, Role


def main() -> None:
    parser = argparse.ArgumentParser(description="Create an initial pharmacy, manager, and device")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--pharmacy", required=True)
    parser.add_argument("--device", required=True)
    args = parser.parse_args()

    try:
        email = validate_email(args.email, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        parser.error("Provide a valid email address")
    if any(
        not value.strip() or len(value) > 120 for value in (args.name, args.pharmacy, args.device)
    ):
        parser.error("Names must contain between 1 and 120 characters")
    settings = Settings()
    if settings.database_url is None:
        parser.error("Set MEDILUX_DATABASE_URL")
    password = getpass("Manager password: ")
    if not 12 <= len(password) <= 1024:
        parser.error("Password must contain between 12 and 1024 characters")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match")

    engine = create_db_engine(settings.database_url)
    try:
        with Session(engine, expire_on_commit=False) as db:
            if db.scalar(select(Account.id).where(Account.email == email)) is not None:
                parser.error("An account with this email already exists")
            account = Account(
                email=email,
                display_name=args.name.strip(),
                password_hash=password_hasher.hash(password),
            )
            pharmacy = Pharmacy(name=args.pharmacy.strip())
            db.add_all([account, pharmacy])
            db.flush()
            device = Device(pharmacy_id=pharmacy.id, name=args.device.strip())
            db.add_all(
                [
                    device,
                    Membership(account_id=account.id, pharmacy_id=pharmacy.id, role=Role.MANAGER),
                ]
            )
            db.commit()
            print(f"Pharmacy: {pharmacy.id}\nDevice: {device.id}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
