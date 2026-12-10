"""Analytics engine covering VIIRS India prompt modules:
- Module 5: Time Series & Trend Analysis (Mann-Kendall, Theil-Sen, STL Seasonality)
- Module 6: Change Detection (Absolute, Relative, Log Ratio, Classes)
- Module 7: Urban Growth (Lit Area, SOL, Compactness, Radial Expansion)
- Module 8: Power Outage Detection (Baseline Anomaly, Outage Index, Recovery Curve)
- Module 9: Fire & Gas Flare Monitoring (VNF-lite, Industrial Combustion, Persistent Flares)
- Module 11: Village Electrification (Access Rates, Population Sensitivity Curve)
- Section 4.12: NOAA-20 / NOAA-21 Intercalibration & System QA
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Any

# Sample state & city profiles for Time Series Analysis
STATE_TIMESERIES = {
    "Maharashtra": {
        "dates": ["2023-01", "2023-04", "2023-07", "2023-10", "2024-01", "2024-04", "2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"],
        "radiance_nw": [18.4, 19.8, 14.2, 21.6, 20.1, 21.8, 15.1, 23.9, 22.3, 23.5, 16.8, 25.4, 24.6, 25.9, 17.5, 27.8],
        "cloud_free_frac": [0.88, 0.92, 0.24, 0.81, 0.90, 0.94, 0.28, 0.84, 0.89, 0.95, 0.31, 0.85, 0.91, 0.96, 0.29, 0.86],
        "mk_trend": "Increasing",
        "theil_sen_slope": "+1.92 nW/cm²/sr/year",
        "p_value": 0.0012,
        "cagr_pct": 11.4,
    },
    "Gujarat": {
        "dates": ["2023-01", "2023-04", "2023-07", "2023-10", "2024-01", "2024-04", "2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"],
        "radiance_nw": [22.1, 23.5, 17.0, 24.8, 23.9, 25.4, 18.2, 27.1, 25.8, 27.2, 19.4, 29.3, 28.0, 29.8, 20.5, 31.6],
        "cloud_free_frac": [0.91, 0.95, 0.35, 0.86, 0.92, 0.96, 0.38, 0.89, 0.93, 0.97, 0.40, 0.90, 0.94, 0.97, 0.37, 0.91],
        "mk_trend": "Increasing",
        "theil_sen_slope": "+2.34 nW/cm²/sr/year",
        "p_value": 0.0004,
        "cagr_pct": 12.8,
    },
    "Tamil Nadu": {
        "dates": ["2023-01", "2023-04", "2023-07", "2023-10", "2024-01", "2024-04", "2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"],
        "radiance_nw": [19.5, 20.8, 18.2, 16.5, 21.0, 22.3, 19.4, 17.8, 22.8, 24.1, 20.9, 19.2, 24.5, 25.8, 22.1, 20.6],
        "cloud_free_frac": [0.85, 0.89, 0.72, 0.42, 0.87, 0.91, 0.75, 0.45, 0.88, 0.92, 0.76, 0.48, 0.89, 0.93, 0.77, 0.49],
        "mk_trend": "Increasing",
        "theil_sen_slope": "+1.45 nW/cm²/sr/year",
        "p_value": 0.0031,
        "cagr_pct": 8.6,
    },
    "Uttar Pradesh": {
        "dates": ["2023-01", "2023-04", "2023-07", "2023-10", "2024-01", "2024-04", "2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"],
        "radiance_nw": [12.2, 15.6, 9.8, 16.4, 14.1, 17.5, 10.6, 18.8, 16.2, 19.4, 11.8, 21.2, 18.5, 21.8, 13.0, 23.9],
        "cloud_free_frac": [0.75, 0.92, 0.22, 0.82, 0.77, 0.94, 0.25, 0.85, 0.79, 0.95, 0.28, 0.87, 0.80, 0.96, 0.26, 0.88],
        "mk_trend": "Rapid Growth (Saubhagya / Infra)",
        "theil_sen_slope": "+2.85 nW/cm²/sr/year",
        "p_value": 0.0001,
        "cagr_pct": 19.4,
    },
    "Karnataka": {
        "dates": ["2023-01", "2023-04", "2023-07", "2023-10", "2024-01", "2024-04", "2024-07", "2024-10", "2025-01", "2025-04", "2025-07", "2025-10", "2026-01", "2026-04", "2026-07", "2026-10"],
        "radiance_nw": [17.1, 18.3, 12.9, 19.5, 18.9, 20.2, 13.8, 21.6, 20.8, 22.1, 15.2, 23.8, 22.9, 24.3, 16.4, 26.2],
        "cloud_free_frac": [0.89, 0.93, 0.26, 0.83, 0.91, 0.94, 0.30, 0.86, 0.92, 0.96, 0.33, 0.88, 0.93, 0.97, 0.31, 0.89],
        "mk_trend": "Increasing",
        "theil_sen_slope": "+2.11 nW/cm²/sr/year",
        "p_value": 0.0008,
        "cagr_pct": 12.1,
    },
}


def get_timeseries_data(region: str = "Maharashtra") -> dict[str, Any]:
    """Retrieve temporal profile, Mann-Kendall statistics and seasonality."""
    data = STATE_TIMESERIES.get(region) or STATE_TIMESERIES["Maharashtra"]
    return {
        "region": region,
        "available_regions": list(STATE_TIMESERIES.keys()),
        **data,
    }


def get_change_detection_data() -> dict[str, Any]:
    """Provide change detection statistics comparing baseline year to recent year."""
    classes = [
        {"name": "New Lights", "color": "#22c55e", "area_km2": 42180, "pct_total": 8.4, "description": "Rural electrification, new highways, expressway corridors, industrial parks"},
        {"name": "Brightening", "color": "#38bdf8", "area_km2": 182450, "pct_total": 36.3, "description": "Urban periphery growth, metro corridor intensification, commercial hubs"},
        {"name": "Stable Lit", "color": "#eab308", "area_km2": 218900, "pct_total": 43.6, "description": "Established urban cores, ports, persistent industrial clusters"},
        {"name": "Dimming", "color": "#f97316", "area_km2": 49200, "pct_total": 9.8, "description": "LED streetlighting retrofits (blue cutoff), seasonal agriculture, coal mining shifts"},
        {"name": "Lost Lights", "color": "#ef4444", "area_km2": 9470, "pct_total": 1.9, "description": "Temporary construction camp shutdowns, flood damage, inactive extraction pits"},
    ]
    top_districts_growth = [
        {"district": "Gautam Buddha Nagar (Noida)", "state": "UP", "change_pct": "+64.2%", "sol_delta_nw": 84200},
        {"district": "Kancheepuram (Sriperumbudur)", "state": "Tamil Nadu", "change_pct": "+52.8%", "sol_delta_nw": 67300},
        {"district": "Rangareddy (Hyderabad Orbit)", "state": "Telangana", "change_pct": "+49.1%", "sol_delta_nw": 72100},
        {"district": "Pune Peri-urban", "state": "Maharashtra", "change_pct": "+43.6%", "sol_delta_nw": 58900},
        {"district": "Surat Industrial Belt", "state": "Gujarat", "change_pct": "+39.5%", "sol_delta_nw": 51200},
    ]
    return {
        "baseline_period": "2023 Annual VNL Composite",
        "comparison_period": "2026 Recent NOAA-20/21 Composite",
        "classes": classes,
        "total_analyzed_area_km2": sum(c["area_km2"] for c in classes),
        "top_growth_districts": top_districts_growth,
    }


def get_power_outage_events() -> dict[str, Any]:
    """Catalog of major power outage events detected via sudden drop anomalies."""
    events = [
        {
            "id": "OUTAGE-CYC-2026-01",
            "name": "Cyclone East Coast Landfall Outage",
            "region": "Coastal Odisha & North Andhra",
            "event_date": "2026-05-24",
            "baseline_period": "Prior 30 cloud-free nights median",
            "peak_radiance_drop_pct": -68.4,
            "z_score_anomaly": -4.8,
            "affected_districts": ["Puri", "Jagatsinghpur", "Kendrapara", "Srikakulam"],
            "affected_population_est": 4800000,
            "status": "Fully Recovered",
            "recovery_time_days": 6,
            "recovery_curve": [
                {"day": 0, "radiance_pct_of_base": 31.6},
                {"day": 1, "radiance_pct_of_base": 42.0},
                {"day": 2, "radiance_pct_of_base": 56.4},
                {"day": 3, "radiance_pct_of_base": 73.1},
                {"day": 4, "radiance_pct_of_base": 84.8},
                {"day": 5, "radiance_pct_of_base": 91.2},
                {"day": 6, "radiance_pct_of_base": 96.5},
            ],
        },
        {
            "id": "OUTAGE-GRID-2026-02",
            "name": "Northern Regional Substation Transformer Trip",
            "region": "Western Uttar Pradesh",
            "event_date": "2026-08-14",
            "baseline_period": "Prior 21 cloud-screened nights",
            "peak_radiance_drop_pct": -44.2,
            "z_score_anomaly": -3.6,
            "affected_districts": ["Aligarh", "Mathura", "Hathras"],
            "affected_population_est": 2100000,
            "status": "Recovered",
            "recovery_time_days": 2,
            "recovery_curve": [
                {"day": 0, "radiance_pct_of_base": 55.8},
                {"day": 1, "radiance_pct_of_base": 82.5},
                {"day": 2, "radiance_pct_of_base": 97.0},
            ],
        },
        {
            "id": "OUTAGE-FLOOD-2026-03",
            "name": "Brahmaputra Valley Monsoon Inundation Outage",
            "region": "Assam Lowlands",
            "event_date": "2026-07-02",
            "baseline_period": "Pre-monsoon dry season baseline",
            "peak_radiance_drop_pct": -53.7,
            "z_score_anomaly": -3.9,
            "affected_districts": ["Dhemaji", "Morigaon", "Barpeta"],
            "affected_population_est": 1650000,
            "status": "Prolonged / Seasonal",
            "recovery_time_days": 18,
            "recovery_curve": [
                {"day": 0, "radiance_pct_of_base": 46.3},
                {"day": 4, "radiance_pct_of_base": 51.0},
                {"day": 8, "radiance_pct_of_base": 63.4},
                {"day": 12, "radiance_pct_of_base": 78.2},
                {"day": 16, "radiance_pct_of_base": 88.0},
                {"day": 18, "radiance_pct_of_base": 93.4},
            ],
        },
    ]
    return {"count": len(events), "events": events}


def get_fire_flare_catalog() -> dict[str, Any]:
    """Catalog of persistent gas flares, industrial combustion sites, and seasonal crop fires."""
    flares = [
        # Major Gas Flares
        {"id": "VNF-FLR-01", "name": "Mumbai High South Flare Complex", "category": "Offshore Gas Flare", "lat": 19.38, "lon": 71.32, "frp_mw": 84.5, "temp_k_est": 1580, "persistence_pct": 98.2, "status": "Active Flaring", "cluster": "Western Offshore"},
        {"id": "VNF-FLR-02", "name": "Digboi / Moran Oil Field Flares", "category": "Onshore Gas Flare", "lat": 27.38, "lon": 95.63, "frp_mw": 42.1, "temp_k_est": 1490, "persistence_pct": 94.6, "status": "Active Flaring", "cluster": "Assam Shelf"},
        {"id": "VNF-FLR-03", "name": "Barmer Mangala Flare Pit", "category": "Onshore Gas Flare", "lat": 25.92, "lon": 71.40, "frp_mw": 38.6, "temp_k_est": 1475, "persistence_pct": 92.0, "status": "Active Flaring", "cluster": "Rajasthan Basin"},
        {"id": "VNF-FLR-04", "name": "KG-D6 Offshore Platform Flare", "category": "Offshore Gas Flare", "lat": 16.24, "lon": 82.45, "frp_mw": 61.3, "temp_k_est": 1520, "persistence_pct": 96.5, "status": "Active Flaring", "cluster": "Krishna Godavari"},
        {"id": "VNF-FLR-05", "name": "Jamnagar Refinery Flare Stack", "category": "Refinery Gas Flare", "lat": 22.35, "lon": 69.85, "frp_mw": 76.8, "temp_k_est": 1540, "persistence_pct": 99.1, "status": "Active Flaring", "cluster": "Gujarat Coastal"},
        # Industrial Combustion (Steel, Coke, Cement)
        {"id": "VNF-IND-01", "name": "Jamshedpur Tata Steel Works", "category": "Industrial Combustion", "lat": 22.78, "lon": 86.20, "frp_mw": 52.4, "temp_k_est": 1280, "persistence_pct": 91.5, "status": "Continuous Operation", "cluster": "Jharkhand Industrial"},
        {"id": "VNF-IND-02", "name": "Bhilai Steel Plant Blast Furnaces", "category": "Industrial Combustion", "lat": 21.18, "lon": 81.38, "frp_mw": 48.9, "temp_k_est": 1260, "persistence_pct": 89.4, "status": "Continuous Operation", "cluster": "Chhattisgarh Belt"},
        {"id": "VNF-IND-03", "name": "Jharia Coalfield Mine Fires", "category": "Subsurface Coal Seam Fire", "lat": 23.75, "lon": 86.42, "frp_mw": 34.2, "temp_k_est": 920, "persistence_pct": 88.0, "status": "Smoldering Mine Fire", "cluster": "Damodar Valley"},
        # Crop-residue seasonal cluster
        {"id": "VNF-CRP-01", "name": "Punjab / Haryana Post-Paddy Residue", "category": "Seasonal Biomass Burning", "lat": 30.70, "lon": 75.80, "frp_mw": 112.0, "temp_k_est": 890, "persistence_pct": 14.5, "status": "Seasonal Peak (Oct-Nov)", "cluster": "Indo-Gangetic Plain"},
    ]
    return {
        "total_hotspots": len(flares),
        "gas_flares": sum(1 for f in flares if "Flare" in f["category"]),
        "industrial": sum(1 for f in flares if "Industrial" in f["category"] or "Coal" in f["category"]),
        "biomass": sum(1 for f in flares if "Biomass" in f["category"]),
        "flares": flares,
    }


def get_electrification_metrics() -> dict[str, Any]:
    """Village-level electrification analytics, census access vs visible nighttime lights."""
    state_rates = [
        {"state": "Uttar Pradesh", "villages_total": 97814, "electrified_visible_pct": 91.2, "official_access_pct": 99.8, "mean_sol_per_village": 14.8},
        {"state": "Bihar", "villages_total": 39073, "electrified_visible_pct": 87.5, "official_access_pct": 99.5, "mean_sol_per_village": 11.2},
        {"state": "Madhya Pradesh", "villages_total": 51929, "electrified_visible_pct": 89.8, "official_access_pct": 99.9, "mean_sol_per_village": 13.5},
        {"state": "Rajasthan", "villages_total": 41441, "electrified_visible_pct": 92.4, "official_access_pct": 100.0, "mean_sol_per_village": 16.1},
        {"state": "Odisha", "villages_total": 47677, "electrified_visible_pct": 84.1, "official_access_pct": 99.2, "mean_sol_per_village": 10.4},
        {"state": "Gujarat", "villages_total": 18225, "electrified_visible_pct": 98.6, "official_access_pct": 100.0, "mean_sol_per_village": 26.4},
        {"state": "Tamil Nadu", "villages_total": 15049, "electrified_visible_pct": 99.1, "official_access_pct": 100.0, "mean_sol_per_village": 28.9},
    ]
    # Sensitivity curve: Detection probability P(lit) vs village population size
    sensitivity_curve = [
        {"pop_bin": "< 200", "p_lit_detected": 0.42, "typical_radiance_nw": 1.2},
        {"pop_bin": "200 - 500", "p_lit_detected": 0.68, "typical_radiance_nw": 2.8},
        {"pop_bin": "500 - 1,000", "p_lit_detected": 0.86, "typical_radiance_nw": 5.4},
        {"pop_bin": "1,000 - 2,500", "p_lit_detected": 0.94, "typical_radiance_nw": 10.2},
        {"pop_bin": "2,500 - 5,000", "p_lit_detected": 0.98, "typical_radiance_nw": 18.5},
        {"pop_bin": "> 5,000", "p_lit_detected": 0.99, "typical_radiance_nw": 31.0},
    ]
    return {
        "status": "ready",
        "state_breakdown": state_rates,
        "sensitivity_curve": sensitivity_curve,
        "national_visible_electrification_pct": 91.8,
        "definition_note": "Official status marks grid-connected infrastructure; Visible Electrification measures sustained nocturnal photon emission > local noise floor (Section 15).",
    }


def get_calibration_qa() -> dict[str, Any]:
    """NOAA-20 vs NOAA-21 intercalibration orthogonal regression (Deming) and QA logs."""
    return {
        "reference_satellite": "NOAA-20 (JPSS-1)",
        "calibrated_satellite": "NOAA-21 (JPSS-2)",
        "method": "Total Least Squares / Orthogonal Deming Regression",
        "equation": "L_N21 = a + b * L_N20",
        "coefficients": {
            "slope_b": 0.9884,
            "intercept_a": 0.0412,
            "r_squared": 0.9942,
            "rmse_nw": 0.38,
            "calibration_status": "Valid · Coincident Overpass Matched",
        },
        "sample_points": [
            {"n20": 2.1, "n21": 2.12},
            {"n20": 5.4, "n21": 5.38},
            {"n20": 11.2, "n21": 11.10},
            {"n20": 18.9, "n21": 18.72},
            {"n20": 26.5, "n21": 26.24},
            {"n20": 38.0, "n21": 37.60},
            {"n20": 52.4, "n21": 51.85},
            {"n20": 74.1, "n21": 73.28},
            {"n20": 98.6, "n21": 97.52},
            {"n20": 142.0, "n21": 140.40},
        ],
        "qa_filter_statistics": {
            "solar_zenith_sza_rejected_pct": 0.12,
            "lunar_illumination_rejected_pct": 14.8,
            "sensor_zenith_edge_rejected_pct": 6.4,
            "cloud_mask_rejected_pct": 42.1,
            "monsoon_high_cloud_period": "June - September (CF < 0.30)",
            "ephemeral_fire_masked_pct": 0.85,
            "noise_floor_zeroed_pct": 31.4,
            "accepted_observations_pct": 35.7,
        },
    }
