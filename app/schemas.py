from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class ItemCreate(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    opening_stock: int = Field(default=0, ge=0)
    lead_time_days: int | None = Field(default=None, ge=1)
    target_cover_days: int | None = Field(default=None, ge=1)


class ItemRead(BaseModel):
    sku: str
    name: str
    on_hand: int
    lead_time_days: int | None
    target_cover_days: int | None

    model_config = ConfigDict(from_attributes=True)


class MovementCreate(BaseModel):
    delta: int
    reason: str = Field(min_length=1, max_length=200)


class MovementRead(BaseModel):
    id: int
    sku: str
    delta: int
    idempotency_key: str
    reason: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SalesCreate(BaseModel):
    sales_date: date
    sold_units: int = Field(ge=0)
    stockout: bool = False


class ForecastPoint(BaseModel):
    forecast_date: date
    expected_units: float


class ForecastRead(BaseModel):
    sku: str
    horizon_days: int
    average_daily_demand: float
    days_of_cover: float
    lead_time_days: int
    target_cover_days: int
    recommended_order_units: int
    forecast: list[ForecastPoint]


class AssistantQuery(BaseModel):
    question: str = Field(min_length=1, max_length=2000)

