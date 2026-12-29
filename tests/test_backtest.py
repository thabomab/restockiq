from app.backtest import run_backtest


def test_six_month_backtest_is_reproducible_and_reports_both_metrics() -> None:
    first = run_backtest(seed=42)
    second = run_backtest(seed=42)

    assert first == second
    assert first["evaluation_days"] == 180
    assert set(first["relative_reduction_percent"]) == {
        "average_daily_excess_units",
        "stockout_rate",
    }
    baseline = first["metrics"]["fixed_quantity_baseline"]
    policy = first["metrics"]["forecast_policy"]
    assert baseline["total_demand_units"] == policy["total_demand_units"] > 0
    assert first["relative_reduction_percent"]["average_daily_excess_units"] == round(
        (baseline["total_excess_units"] - policy["total_excess_units"])
        / baseline["total_excess_units"]
        * 100,
        2,
    )
    assert first["relative_reduction_percent"]["stockout_rate"] == round(
        (baseline["unmet_demand_units"] - policy["unmet_demand_units"])
        / baseline["unmet_demand_units"]
        * 100,
        2,
    )

