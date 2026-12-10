import json
import math
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    import torch
    from torch import nn
    if torch is not None:
        torch.set_num_threads(1)
        torch.set_num_interop_threads(1)
except ImportError:  # pragma: no cover
    torch = None
    nn = None

EARTH_R_M = 6_371_000.0
RESAMPLE_INTERVAL_SEC = 5
KALMAN_MEASUREMENT_STD_M = 75.0
KALMAN_PROCESS_ACCEL_STD_MPS2 = 4.0
HORIZONS_MINUTES = (5, 10, 15)

def _safe_float(value):
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None

def _parse_timestamp(timestamp_value):
    if timestamp_value is None:
        return None
    if isinstance(timestamp_value, (int, float)):
        return float(timestamp_value)
    try:
        dt = datetime.fromisoformat(str(timestamp_value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None

def wrap_angle_diff_deg(x):
    return ((x + 180.0) % 360.0) - 180.0

def latlon_to_ne(lat, lon, lat0, lon0):
    lat_r = np.radians(lat)
    lon_r = np.radians(lon)
    lat0_r = np.radians(lat0)
    lon0_r = np.radians(lon0)
    north = (lat_r - lat0_r) * EARTH_R_M
    east = (lon_r - lon0_r) * EARTH_R_M * np.cos(lat0_r)
    return north, east

def ne_to_latlon(north, east, lat0, lon0):
    lat0_r = np.radians(lat0)
    lon0_r = np.radians(lon0)
    lat_r = north / EARTH_R_M + lat0_r
    lon_r = east / (EARTH_R_M * np.cos(lat0_r)) + lon0_r
    return np.degrees(lat_r), np.degrees(lon_r)

class KalmanOutput:
    def __init__(self, north, east, vn, ve, residual_m, innov_n, innov_e):
        self.north = north
        self.east = east
        self.vn = vn
        self.ve = ve
        self.residual_m = residual_m
        self.innov_n = innov_n
        self.innov_e = innov_e

def kalman_filter_track(north_obs, east_obs, dt):
    n = len(north_obs)
    x = np.array([north_obs[0], east_obs[0], 0.0, 0.0], dtype=np.float64)
    p = np.eye(4, dtype=np.float64) * 1_000.0
    h = np.array([[1, 0, 0, 0], [0, 1, 0, 0]], dtype=np.float64)
    r = np.eye(2, dtype=np.float64) * (KALMAN_MEASUREMENT_STD_M**2)

    out_n = np.zeros(n, dtype=np.float64)
    out_e = np.zeros(n, dtype=np.float64)
    out_vn = np.zeros(n, dtype=np.float64)
    out_ve = np.zeros(n, dtype=np.float64)
    out_res = np.zeros(n, dtype=np.float64)
    out_in = np.zeros((n, 2), dtype=np.float64)

    out_n[0], out_e[0], out_vn[0], out_ve[0] = x

    for i in range(1, n):
        dti = float(max(1e-3, dt[i]))
        f = np.array(
            [[1, 0, dti, 0], [0, 1, 0, dti], [0, 0, 1, 0], [0, 0, 0, 1]],
            dtype=np.float64,
        )
        q = KALMAN_PROCESS_ACCEL_STD_MPS2**2
        q11 = 0.25 * (dti**4) * q
        q13 = 0.5 * (dti**3) * q
        q33 = (dti**2) * q
        qmat = np.array([[q11, 0, q13, 0], [0, q11, 0, q13], [q13, 0, q33, 0], [0, q13, 0, q33]], dtype=np.float64)

        x_pred = f @ x
        p_pred = f @ p @ f.T + qmat

        z = np.array([north_obs[i], east_obs[i]], dtype=np.float64)
        y = z - (h @ x_pred)
        s = h @ p_pred @ h.T + r
        k = p_pred @ h.T @ np.linalg.inv(s)

        x = x_pred + (k @ y)
        p = (np.eye(4) - (k @ h)) @ p_pred

        out_n[i], out_e[i], out_vn[i], out_ve[i] = x
        out_in[i, 0], out_in[i, 1] = y[0], y[1]
        out_res[i] = float(np.linalg.norm(y))

    return KalmanOutput(out_n, out_e, out_vn, out_ve, out_res, out_in[:, 0], out_in[:, 1])

def extrapolate_history_backwards(history_points):
    M = len(history_points)
    needed = 96 - M
    if needed <= 0:
        return history_points[-96:]

    oldest = history_points[0]
    lat0 = oldest["lat"]
    lon0 = oldest["lon"]
    alt0 = oldest["alt_baro"]
    gs0 = oldest["gs"]
    track0 = oldest["track"]
    t0 = oldest["timestamp"]

    gs0_mps = gs0 * 0.514444
    heading_rad = np.radians(track0)

    extrapolated = []
    for step in range(needed, 0, -1):
        dt = step * RESAMPLE_INTERVAL_SEC
        offset_n = - gs0_mps * np.cos(heading_rad) * dt
        offset_e = - gs0_mps * np.sin(heading_rad) * dt
        lat_ext, lon_ext = ne_to_latlon(offset_n, offset_e, lat0, lon0)
        extrapolated.append({
            "timestamp": t0 - dt,
            "lat": lat_ext,
            "lon": lon_ext,
            "alt_baro": alt0,
            "gs": gs0,
            "track": track0
        })
    return extrapolated + history_points

def rolling_mean_numpy(arr, window):
    res = np.zeros_like(arr, dtype=np.float64)
    for i in range(len(arr)):
        start = max(0, i - window + 1)
        res[i] = np.mean(arr[start:i+1])
    return res

def lag1_numpy(arr):
    res = np.empty_like(arr)
    res[0] = arr[0]
    res[1:] = arr[:-1]
    return res

def build_96_step_inference_features(history_96):
    timestamps = np.array([pt["timestamp"] for pt in history_96], dtype=np.float64)
    lats = np.array([pt["lat"] for pt in history_96], dtype=np.float64)
    lons = np.array([pt["lon"] for pt in history_96], dtype=np.float64)
    alts = np.array([pt["alt_baro"] for pt in history_96], dtype=np.float64)
    gss = np.array([pt["gs"] for pt in history_96], dtype=np.float64)
    tracks = np.array([pt["track"] for pt in history_96], dtype=np.float64)

    time_delta_sec = np.diff(timestamps, prepend=timestamps[0] - RESAMPLE_INTERVAL_SEC)
    time_delta_sec = np.where(time_delta_sec <= 0, RESAMPLE_INTERVAL_SEC, time_delta_sec)
    
    delta_lat = np.diff(lats, prepend=lats[0])
    delta_lon = np.diff(lons, prepend=lons[0])
    delta_alt_baro = np.diff(alts, prepend=alts[0])
    delta_track = wrap_angle_diff_deg(np.diff(tracks, prepend=tracks[0]))
    
    lat_m = delta_lat * (np.pi / 180.0) * EARTH_R_M
    lon_m = delta_lon * (np.pi / 180.0) * EARTH_R_M * np.cos(np.radians(lats))
    ground_step_m = np.sqrt(lat_m**2 + lon_m**2)
    
    radial_closure_rate_mps = np.divide(ground_step_m, time_delta_sec, out=np.zeros_like(ground_step_m), where=time_delta_sec > 0)
    turn_rate_dps = np.divide(delta_track, time_delta_sec, out=np.zeros_like(delta_track), where=time_delta_sec > 0)
    vertical_rate_mps = np.divide(delta_alt_baro * 0.3048, time_delta_sec, out=np.zeros_like(delta_alt_baro), where=time_delta_sec > 0)
    
    smoothed_lat = rolling_mean_numpy(lats, 5)
    smoothed_lon = rolling_mean_numpy(lons, 5)
    smoothed_track = rolling_mean_numpy(tracks, 5)
    smoothed_gs = rolling_mean_numpy(gss, 5)
    
    lag1_smoothed_lat = lag1_numpy(smoothed_lat)
    lag1_smoothed_lon = lag1_numpy(smoothed_lon)
    lag1_smoothed_track = lag1_numpy(smoothed_track)
    lag1_smoothed_gs = lag1_numpy(smoothed_gs)
    
    roll_mean_gs_3 = rolling_mean_numpy(gss, 3)
    roll_mean_track_3 = rolling_mean_numpy(tracks, 3)
    
    lat0 = float(lats[0])
    lon0 = float(lons[0])
    n_obs, e_obs = latlon_to_ne(lats, lons, lat0, lon0)
    
    k = kalman_filter_track(n_obs, e_obs, time_delta_sec)
    
    kalman_north_m = k.north
    kalman_east_m = k.east
    kalman_vnorth_mps = k.vn
    kalman_veast_mps = k.ve
    kalman_speed_mps = np.sqrt(k.vn**2 + k.ve**2)
    kalman_track = (np.degrees(np.arctan2(k.ve, k.vn)) + 360.0) % 360.0
    kalman_residual_m = k.residual_m
    kalman_innovation_north_m = k.innov_n
    kalman_innovation_east_m = k.innov_e
    
    kalman_pred_delta_north_m_5 = kalman_vnorth_mps * 300
    kalman_pred_delta_east_m_5 = kalman_veast_mps * 300
    kalman_pred_delta_north_m_10 = kalman_vnorth_mps * 600
    kalman_pred_delta_east_m_10 = kalman_veast_mps * 600
    kalman_pred_delta_north_m_15 = kalman_vnorth_mps * 900
    kalman_pred_delta_east_m_15 = kalman_veast_mps * 900
    
    alt_baro_missing = np.isnan(alts).astype(np.float32)
    gs_missing = np.isnan(gss).astype(np.float32)
    track_missing = np.isnan(tracks).astype(np.float32)
    turn_rate_dps_missing = np.isnan(turn_rate_dps).astype(np.float32)
    vertical_rate_mps_missing = np.isnan(vertical_rate_mps).astype(np.float32)
    smoothed_gs_missing = np.isnan(smoothed_gs).astype(np.float32)
    smoothed_track_missing = np.isnan(smoothed_track).astype(np.float32)
    lag1_smoothed_gs_missing = np.isnan(lag1_smoothed_gs).astype(np.float32)
    lag1_smoothed_track_missing = np.isnan(lag1_smoothed_track).astype(np.float32)
    roll_mean_gs_3_missing = np.isnan(roll_mean_gs_3).astype(np.float32)

    features = [
        lats, lons, alts, gss, tracks, time_delta_sec,
        delta_lat, delta_lon, delta_alt_baro,
        radial_closure_rate_mps, turn_rate_dps, vertical_rate_mps,
        smoothed_lat, smoothed_lon, smoothed_track, smoothed_gs,
        lag1_smoothed_lat, lag1_smoothed_lon, lag1_smoothed_track, lag1_smoothed_gs,
        roll_mean_gs_3, roll_mean_track_3,
        kalman_north_m, kalman_east_m, kalman_vnorth_mps, kalman_veast_mps,
        kalman_speed_mps, kalman_track, kalman_residual_m,
        kalman_innovation_north_m, kalman_innovation_east_m,
        kalman_pred_delta_north_m_5, kalman_pred_delta_east_m_5,
        kalman_pred_delta_north_m_10, kalman_pred_delta_east_m_10,
        kalman_pred_delta_north_m_15, kalman_pred_delta_east_m_15,
        
        # Missing
        alt_baro_missing, gs_missing, track_missing, turn_rate_dps_missing, vertical_rate_mps_missing,
        smoothed_gs_missing, smoothed_track_missing, lag1_smoothed_gs_missing, lag1_smoothed_track_missing,
        roll_mean_gs_3_missing
    ]
    
    stacked = np.stack(features, axis=1).astype(np.float32)
    stacked = np.where(np.isinf(stacked) | np.isnan(stacked), 0.0, stacked)
    
    latest_dict = {
        "lat": lats[-1],
        "lon": lons[-1],
        "kalman_pred_delta_north_m_5": kalman_pred_delta_north_m_5[-1],
        "kalman_pred_delta_east_m_5": kalman_pred_delta_east_m_5[-1],
        "kalman_pred_delta_north_m_10": kalman_pred_delta_north_m_10[-1],
        "kalman_pred_delta_east_m_10": kalman_pred_delta_east_m_10[-1],
        "kalman_pred_delta_north_m_15": kalman_pred_delta_north_m_15[-1],
        "kalman_pred_delta_east_m_15": kalman_pred_delta_east_m_15[-1]
    }
    
    return stacked, latest_dict, (lat0, lon0)

@dataclass
class NormalizationStats:
    feature_mean: list[float]
    feature_std: list[float]
    target_mean: list[float]
    target_std: list[float]

if nn is not None:
    class InvertedTrajectoryTransformer(nn.Module):
        def __init__(self, input_size, d_model, num_layers, num_heads, ffn_multiplier, dropout, output_size, seq_len):
            super().__init__()
            self.input_size = input_size
            self.time_projection = nn.Linear(seq_len, d_model)
            self.variable_embedding = nn.Parameter(torch.zeros(1, input_size, d_model))
            encoder_layer = nn.TransformerEncoderLayer(
                d_model=d_model,
                nhead=num_heads,
                dim_feedforward=d_model * ffn_multiplier,
                dropout=dropout,
                activation="gelu",
                batch_first=True,
                norm_first=True,
            )
            self.encoder = nn.TransformerEncoder(encoder_layer, num_layers=num_layers)
            self.attn_pool = nn.Sequential(
                nn.Linear(d_model, d_model // 2),
                nn.GELU(),
                nn.Linear(d_model // 2, 1)
            )
            self.shared_head = nn.Sequential(
                nn.LayerNorm(d_model * 3),
                nn.Linear(d_model * 3, d_model * 2),
                nn.GELU(),
                nn.Dropout(dropout),
                nn.Linear(d_model * 2, d_model),
                nn.GELU(),
                nn.Dropout(dropout),
            )
            self.horizon_heads = nn.ModuleDict(
                {
                    str(horizon): nn.Sequential(
                        nn.LayerNorm(d_model),
                        nn.Linear(d_model, d_model),
                        nn.GELU(),
                        nn.Dropout(dropout),
                        nn.Linear(d_model, 2),
                    )
                    for horizon in [5, 10, 15]
                }
            )
            nn.init.normal_(self.variable_embedding, mean=0.0, std=0.02)

        def forward(self, x):
            x = x.transpose(1, 2)
            x = self.time_projection(x)
            x = x + self.variable_embedding[:, : x.size(1), :]
            x = self.encoder(x)
            attn_scores = torch.softmax(self.attn_pool(x).squeeze(-1), dim=1).unsqueeze(-1)
            attn_pool = (x * attn_scores).sum(dim=1)
            mean_pool = x.mean(dim=1)
            max_pool = x.max(dim=1).values
            pooled = torch.cat([attn_pool, mean_pool, max_pool], dim=-1)
            shared = self.shared_head(pooled)
            horizon_outputs = [self.horizon_heads[str(horizon)](shared) for horizon in [5, 10, 15]]
            return torch.cat(horizon_outputs, dim=-1)
else:
    class InvertedTrajectoryTransformer:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("torch is not installed in the active Python environment")

class RealtimeTrajectoryPredictor:
    def __init__(self, run_dir, center_lat, center_lon, device=None):
        self.run_dir = run_dir
        self.center_lat = center_lat
        self.center_lon = center_lon
        self.device = device or ("cuda" if torch is not None and torch.cuda.is_available() else "cpu")
        self.model = None
        self.seq_len = 96
        self.norm_stats = None
        self.model_loaded = False
        self.available = False
        self.last_error = None
        self.raw_history = defaultdict(list)
        self._load_model()

    def _load_json(self, path):
        with open(path, "r", encoding="utf-8") as file_obj:
            return json.load(file_obj)

    def _load_model(self):
        if torch is None or np is None:
            self.last_error = "numpy/torch is not installed in the active Python environment"
            return

        try:
            config = self._load_json(os.path.join(self.run_dir, "config.json"))
            norm_payload = self._load_json(os.path.join(self.run_dir, "normalization.json"))
            checkpoint = torch.load(os.path.join(self.run_dir, "transformer_best.pt"), map_location=self.device, weights_only=True)
            model_config = checkpoint.get("model_config", {})
            feature_count = int(model_config.get("feature_count", len(norm_payload["feature_mean"])))
            self.seq_len = int(model_config.get("seq_len", config.get("seq_len", 96)))
            d_model = int(model_config.get("d_model", config.get("d_model", 384)))
            num_layers = int(model_config.get("num_layers", config.get("num_layers", 6)))
            num_heads = int(model_config.get("num_heads", config.get("num_heads", 12)))
            ffn_multiplier = int(model_config.get("ffn_multiplier", config.get("ffn_multiplier", 4)))
            dropout = float(model_config.get("dropout", config.get("dropout", 0.15)))
            target_count = int(model_config.get("target_count", len(norm_payload["target_mean"])))

            if feature_count != 47:
                raise ValueError(
                    f"Expected 47 model features, but config indicates {feature_count}"
                )

            self.norm_stats = NormalizationStats(**norm_payload)
            self.model = InvertedTrajectoryTransformer(
                input_size=feature_count,
                d_model=d_model,
                num_layers=num_layers,
                num_heads=num_heads,
                ffn_multiplier=ffn_multiplier,
                dropout=dropout,
                output_size=target_count,
                seq_len=self.seq_len,
            ).to(self.device)
            self.model.load_state_dict(checkpoint["model_state_dict"])
            self.model.eval()
            self.available = True
            self.model_loaded = True
        except Exception as exc:
            self.last_error = str(exc)
            self.available = False

    def cleanup_stale_flights(self, max_age_seconds=1800):
        now = datetime.now(timezone.utc).timestamp()
        stale_hex_codes = []
        for hex_code, rows in self.raw_history.items():
            if not rows:
                stale_hex_codes.append(hex_code)
                continue
            last_ts = rows[-1]["timestamp"]
            if last_ts is None or (now - last_ts) > max_age_seconds:
                stale_hex_codes.append(hex_code)

        for hex_code in stale_hex_codes:
            self.raw_history.pop(hex_code, None)

    def _extract_observation(self, flight_record):
        lat = _safe_float(flight_record.get("lat"))
        lon = _safe_float(flight_record.get("lon"))
        timestamp_sec = _parse_timestamp(flight_record.get("timestamp"))
        if timestamp_sec is None:
            timestamp_sec = datetime.now(timezone.utc).timestamp()
        if lat is None or lon is None:
            return None

        alt_baro = _safe_float(flight_record.get("alt_baro"))
        if alt_baro is None:
            alt_baro = _safe_float(flight_record.get("alt_geom"))
        gs = _safe_float(flight_record.get("ground_speed"))
        if gs is None:
            gs = _safe_float(flight_record.get("gs"))
        track = _safe_float(flight_record.get("heading"))
        if track is None:
            track = _safe_float(flight_record.get("track"))

        return {
            "timestamp": timestamp_sec,
            "lat": lat,
            "lon": lon,
            "alt_baro": alt_baro if alt_baro is not None else 30000.0,
            "gs": gs if gs is not None else 350.0,
            "track": track if track is not None else 0.0
        }

    def update_and_predict(self, flight_record):
        if not self.available:
            return []

        hex_code = str(flight_record.get("hex") or "").strip().upper()
        if not hex_code:
            return []

        observation = self._extract_observation(flight_record)
        if observation is None:
            return []

        history = self.raw_history[hex_code]
        if history:
            if observation["timestamp"] - history[-1]["timestamp"] > 600:
                history.clear()
            elif observation["timestamp"] <= history[-1]["timestamp"]:
                return []

        history.append(observation)
        if len(history) > 120:
            history.pop(0)

        # Minimum 4 points are required for prediction (extrapolation will run),
        # but 35+ points are recommended for robust trajectory model accuracy.
        if len(history) < 1:
            return []

        history_96 = extrapolate_history_backwards(history)
        
        try:
            features, latest_dict, (lat0, lon0) = build_96_step_inference_features(history_96)
        except Exception as exc:
            self.last_error = f"Feature generation error: {exc}"
            return []

        # Normalize features
        f_mean = np.asarray(self.norm_stats.feature_mean, dtype=np.float32)
        f_std = np.asarray(self.norm_stats.feature_std, dtype=np.float32)
        norm_features = (features - f_mean) / np.maximum(f_std, 1e-6)

        model_input = torch.from_numpy(norm_features).unsqueeze(0).to(self.device)
        with torch.no_grad():
            norm_preds = self.model(model_input).detach().cpu().numpy()[0]

        t_mean = np.asarray(self.norm_stats.target_mean, dtype=np.float32)
        t_std = np.asarray(self.norm_stats.target_std, dtype=np.float32)
        preds_m = (norm_preds * t_std) + t_mean

        curr_lat, curr_lon = latest_dict["lat"], latest_dict["lon"]
        curr_n, curr_e = latlon_to_ne(curr_lat, curr_lon, lat0, lon0)

        generated_at = datetime.now(timezone.utc).isoformat()
        prediction_rows = []

        for idx, horizon_min in enumerate(HORIZONS_MINUTES):
            offset_idx = idx * 2
            pred_res_n = preds_m[offset_idx]
            pred_res_e = preds_m[offset_idx + 1]

            base_n = latest_dict[f"kalman_pred_delta_north_m_{horizon_min}"]
            base_e = latest_dict[f"kalman_pred_delta_east_m_{horizon_min}"]

            offset_n = pred_res_n + base_n
            offset_e = pred_res_e + base_e

            final_n = curr_n + offset_n
            final_e = curr_e + offset_e

            predicted_lat, predicted_lon = ne_to_latlon(final_n, final_e, lat0, lon0)

            prediction_rows.append(
                {
                    "hex": hex_code,
                    "callsign": str(flight_record.get("callsign") or "").strip(),
                    "source_timestamp": flight_record.get("timestamp"),
                    "prediction_generated_at": generated_at,
                    "model_run_tag": os.path.basename(self.run_dir.rstrip(os.sep)),
                    "horizon_minutes": int(horizon_min),
                    "current_lat": float(flight_record.get("lat")),
                    "current_lon": float(flight_record.get("lon")),
                    "predicted_lat": float(predicted_lat),
                    "predicted_lon": float(predicted_lon),
                    "delta_north_m": float(offset_n),
                    "delta_east_m": float(offset_e),
                }
            )

        return prediction_rows
