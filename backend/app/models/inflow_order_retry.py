from sqlalchemy import Column, DateTime, Integer, String

from app.database import Base


class InflowOrderRetry(Base):
    """Pending order lookup retained across webhook and scheduler restarts."""

    __tablename__ = "inflow_order_retries"

    key = Column(String(64), primary_key=True)
    sales_order_id = Column(String(255), nullable=True)
    order_number = Column(String(255), nullable=True)
    next_attempt_at = Column(DateTime, nullable=False, index=True)
    attempts = Column(Integer, nullable=False, default=0)
    generation = Column(Integer, nullable=False, default=1)
    claim_token = Column(String(36), nullable=True)
