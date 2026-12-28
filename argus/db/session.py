from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from argus.config import settings

engine = create_engine(settings.argus_db_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)