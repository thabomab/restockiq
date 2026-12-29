from collections import defaultdict
from datetime import date, timedelta
from math import ceil

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DailySales, InventoryItem
from app.schemas import ForecastPoint, ForecastRead


def build_forecast(
    session: Session,
    item: InventoryItem,
    horizon_days: int = 7,
    today: date | None = None,
) -> ForecastRead:
    if item.lead_time_days is None or item.target_cover_days is None:
        raise HTTPException(
            status_code=422,
            detail="lead_time_days and target_cover_days are required for recommendations",
        )

    observations = list(
        session.scalars(
            select(DailySales)
            .where(DailySales.sku == item.sku, DailySales.stockout.is_(False))
            .order_by(DailySales.sales_date)
        )
    )
    if not observations:
        raise HTTPException(
            status_code=422,
            detail="at least one non-stockout sales observation is required",
        )

    weekday_units: dict[int, list[int]] = defaultdict(list)
    for observation in observations:
        weekday_units[observation.sales_date.weekday()].append(observation.sold_units)

    overall_average = sum(o.sold_units for o in observations) / len(observations)
    weekday_average = {
        weekday: sum(units) / len(units) for weekday, units in weekday_units.items()
    }
    average_daily_demand = sum(
        weekday_average.get(day, overall_average) for day in range(7)
    ) / 7
    if average_daily_demand <= 0:
        raise HTTPException(
            status_code=422,
            detail="positive non-stockout demand is required to calculate days of cover",
        )

    start = today or date.today()
    points = [
        ForecastPoint(
            forecast_date=start + timedelta(days=offset),
            expected_units=round(
                weekday_average.get((start + timedelta(days=offset)).weekday(), overall_average),
                2,
            ),
        )
        for offset in range(1, horizon_days + 1)
    ]
    target_stock = average_daily_demand * (
        item.lead_time_days + item.target_cover_days
    )
    return ForecastRead(
        sku=item.sku,
        horizon_days=horizon_days,
        average_daily_demand=round(average_daily_demand, 2),
        days_of_cover=round(item.on_hand / average_daily_demand, 2),
        lead_time_days=item.lead_time_days,
        target_cover_days=item.target_cover_days,
        recommended_order_units=max(0, ceil(target_stock - item.on_hand)),
        forecast=points,
    )

