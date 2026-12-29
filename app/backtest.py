import argparse
import json
import random
from collections import defaultdict
from dataclasses import asdict, dataclass
from statistics import mean

WEEKDAY_DEMAND = (6, 7, 8, 8, 10, 14, 12)


def _forecast_day(
    eligible: list[tuple[int, int]], forecast_day: int
) -> float:
    same_weekday = [
        units for history_day, units in eligible if history_day % 7 == forecast_day % 7
    ]
    all_eligible = [units for _, units in eligible]
    return (
        mean(same_weekday)
        if same_weekday
        else mean(all_eligible)
        if all_eligible
        else mean(WEEKDAY_DEMAND)
    )


@dataclass(frozen=True)
class PolicyMetrics:
    average_daily_excess_units: float
    stockout_rate: float
    total_excess_units: int
    unmet_demand_units: int
    total_demand_units: int
    stockout_days: int


def _simulate_policy(
    demand: list[int],
    warmup_days: int,
    adaptive: bool,
    lead_time_days: int,
    target_cover_days: int,
    fixed_order_quantity: int,
) -> PolicyMetrics:
    inventory = 120
    arrivals: dict[int, int] = defaultdict(int)
    history: list[tuple[int, int, bool]] = []
    excess_total = unmet_total = demand_total = stockout_days = 0
    evaluation_days = len(demand) - warmup_days

    for day, actual_demand in enumerate(demand):
        if day < warmup_days:
            history.append((day, actual_demand, False))
            continue

        inventory += arrivals[day]
        available = inventory
        sold = min(available, actual_demand)
        unmet = actual_demand - sold
        inventory -= sold

        demand_total += actual_demand
        unmet_total += unmet
        excess_total += max(0, inventory - actual_demand)
        stockout_days += int(unmet > 0)

        history.append((day, sold, unmet > 0))
        eligible = [
            (history_day, units)
            for history_day, units, censored in history
            if not censored and day - history_day < 84
        ]
        lead_demand = sum(
            _forecast_day(eligible, day + offset)
            for offset in range(1, lead_time_days + 1)
        )
        order_up_to = sum(
            _forecast_day(eligible, day + offset)
            for offset in range(1, lead_time_days + target_cover_days + 1)
        )
        inventory_position = inventory + sum(
            quantity for arrival_day, quantity in arrivals.items() if arrival_day > day
        )
        if inventory_position <= lead_demand:
            if adaptive:
                quantity = max(0, round(order_up_to - inventory_position))
            else:
                quantity = fixed_order_quantity
            if quantity:
                arrivals[day + lead_time_days] += quantity

    return PolicyMetrics(
        average_daily_excess_units=round(excess_total / evaluation_days, 2),
        stockout_rate=round(unmet_total / demand_total, 4) if demand_total else 0.0,
        total_excess_units=excess_total,
        unmet_demand_units=unmet_total,
        total_demand_units=demand_total,
        stockout_days=stockout_days,
    )


def run_backtest(seed: int = 42, evaluation_days: int = 180) -> dict[str, object]:
    if evaluation_days < 1:
        raise ValueError("evaluation_days must be at least one")
    warmup_days = 30
    rng = random.Random(seed)
    demand = [
        max(0, round(WEEKDAY_DEMAND[day % 7] * rng.uniform(0.75, 1.25)))
        for day in range(warmup_days + evaluation_days)
    ]
    lead_time_days, target_cover_days = 2, 5
    baseline = _simulate_policy(
        demand,
        warmup_days,
        adaptive=False,
        lead_time_days=lead_time_days,
        target_cover_days=target_cover_days,
        fixed_order_quantity=60,
    )
    forecast_policy = _simulate_policy(
        demand,
        warmup_days,
        adaptive=True,
        lead_time_days=lead_time_days,
        target_cover_days=target_cover_days,
        fixed_order_quantity=60,
    )

    def relative_reduction(baseline_value: float, policy_value: float) -> float | None:
        if baseline_value == 0:
            return None
        return round((baseline_value - policy_value) / baseline_value * 100, 2)

    return {
        "seed": seed,
        "evaluation_days": evaluation_days,
        "warmup_days": warmup_days,
        "policy": {
            "opening_stock_units": 120,
            "lead_time_days": lead_time_days,
            "target_cover_days": target_cover_days,
            "baseline_fixed_order_quantity": 60,
        },
        "metrics": {
            "fixed_quantity_baseline": asdict(baseline),
            "forecast_policy": asdict(forecast_policy),
        },
        "relative_reduction_percent": {
            "average_daily_excess_units": relative_reduction(
                baseline.total_excess_units,
                forecast_policy.total_excess_units,
            ),
            "stockout_rate": relative_reduction(
                baseline.unmet_demand_units,
                forecast_policy.unmet_demand_units,
            ),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the deterministic café demand backtest.")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--days", type=int, default=180)
    args = parser.parse_args()
    print(json.dumps(run_backtest(seed=args.seed, evaluation_days=args.days), indent=2))


if __name__ == "__main__":
    main()

