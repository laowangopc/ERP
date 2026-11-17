"""Monthly handover records; issued files are retained in the native backup database."""
from sqlalchemy import CheckConstraint, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from finance_receipts.persistence.models import Base


class MonthlyHandover(Base):
    __tablename__ = "monthly_handovers"
    __table_args__ = (CheckConstraint("version >= 1", name="ck_handover_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    period: Mapped[str] = mapped_column(String(7), unique=True, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    data_json: Mapped[str] = mapped_column(Text, nullable=False)


class HandoverEvent(Base):
    __tablename__ = "handover_events"
    command_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    handover_id: Mapped[str] = mapped_column(ForeignKey("monthly_handovers.id"), nullable=False)
    request_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    result_json: Mapped[str] = mapped_column(Text, nullable=False)


class HandoverFile(Base):
    __tablename__ = "handover_files"
    __table_args__ = (CheckConstraint("byte_size > 0", name="ck_handover_file_size"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    handover_id: Mapped[str] = mapped_column(ForeignKey("monthly_handovers.id"), nullable=False)
    filename: Mapped[str] = mapped_column(String(160), nullable=False)
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
