import argparse
from getpass import getpass

from sqlalchemy import select

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.main import PHENOMENA_SEED
from app.models import Phenomenon, Plant, User
from app.security import hash_password


def seed_reference_data():
    with SessionLocal() as db:
        for code in ("ET-1", "ET-2", "TVM"):
            if db.scalar(select(Plant).where(Plant.code == code)) is None:
                db.add(Plant(code=code, name=code, timezone="Asia/Kolkata"))
        for name in PHENOMENA_SEED:
            if db.scalar(select(Phenomenon).where(Phenomenon.name == name)) is None:
                db.add(Phenomenon(name=name))
        db.commit()


def create_admin():
    username = input("Administrator username: ").strip().lower()
    display_name = input("Administrator display name: ").strip()
    password = getpass("Password (12+ characters): ")
    confirmation = getpass("Confirm password: ")
    if not username or not display_name or len(password) < 12:
        raise SystemExit("Username and display name are required; password must be at least 12 characters.")
    if password != confirmation:
        raise SystemExit("Passwords do not match.")
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.username == username)):
            raise SystemExit("That username already exists.")
        db.add(
            User(
                username=username,
                display_name=display_name,
                password_hash=hash_password(password),
                role="administrator",
                notification_enabled=True,
                is_active=True,
            )
        )
        db.commit()
    print(f"Administrator account created: {username}")


def main():
    parser = argparse.ArgumentParser(description="ET MaintPro administration commands")
    parser.add_argument("command", choices=("bootstrap", "create-admin", "seed-reference-data"))
    args = parser.parse_args()
    if args.command == "bootstrap":
        if settings.environment == "development":
            Base.metadata.create_all(bind=engine)
        else:
            print("Run `alembic upgrade head` before bootstrapping production.")
        seed_reference_data()
        create_admin()
    elif args.command == "create-admin":
        create_admin()
    else:
        seed_reference_data()


if __name__ == "__main__":
    main()
