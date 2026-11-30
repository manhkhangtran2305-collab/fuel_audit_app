import base64
import io
import json
import random
import sqlite3
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st

DB_FILE = "fuel_logs.db"

VEHICLE_TYPES = ["VAN", "Xe tải 2T", "Xe tải 3.5T", "Xe tải 5T", "Xe tải 8T", "Xe tải 15T", "Container"]
ROUTE_SCOPES = ["Intra-City", "Intra-Region", "Cross-Region"]
TERRAINS = ["Đồng bằng", "Hỗn hợp", "Miền núi / Đèo dốc"]

EXPLANATION_STATUSES = [
    "⏳ Chờ giải trình",
    "📩 Đã giải trình - Chờ duyệt",
    "✅ Chấp nhận (Hợp lệ)",
    "❌ Từ chối - Chốt truy thu",
]

EXPLANATION_REASONS = [
    "Chưa có lý do",
    "Kẹt xe kéo dài / Tắc cảng, kho",
    "Nổ máy lạnh chờ dock quá giờ",
    "Đi đường vòng / Tránh ngập, cấm tải",
    "Chạy đường đèo dốc / Full tải nặng",
    "Đi bảo dưỡng / Đăng kiểm (Không có trip FMS)",
    "Quên chụp Log ngay tại cây dầu (Gửi bổ sung muộn)",
    "Lỗi cảm biến dầu Adsun / Lệch sóng",
    "Nhập nhầm ODO / Hóa đơn PVOil",
    "Tài xế thừa nhận vi phạm / Không giải trình được",
    "Lý do khác",
]


# ==========================================
# 1. KHỞI TẠO & AUTO-MIGRATE DATABASE (SQLITE)
# ==========================================
def get_conn():
    return sqlite3.connect(DB_FILE, check_same_thread=False)


def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS norm_groups (
            group_key TEXT PRIMARY KEY,
            loai_xe TEXT NOT NULL,
            khu_vuc TEXT NOT NULL,
            dia_hinh TEXT NOT NULL,
            dinh_muc_thiet_ke REAL NOT NULL
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS vehicles (
            bien_so TEXT PRIMARY KEY,
            loai_xe TEXT NOT NULL,
            khu_vuc_mac_dinh TEXT NOT NULL DEFAULT 'Intra-Region',
            dia_hinh_mac_dinh TEXT NOT NULL DEFAULT 'Đồng bằng',
            dung_tich_binh REAL NOT NULL DEFAULT 150.0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS fuel_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thoi_gian TEXT NOT NULL,
            bien_so TEXT NOT NULL,
            loai_log TEXT NOT NULL,
            tai_xe_chay TEXT NOT NULL,
            tai_xe_nhan TEXT,
            khu_vuc TEXT NOT NULL DEFAULT 'Intra-Region',
            dia_hinh TEXT NOT NULL DEFAULT 'Đồng bằng',
            odo REAL NOT NULL,
            lit_do_pvoil REAL NOT NULL,
            lit_con_adsun REAL NOT NULL,
            km_fms REAL NOT NULL,
            don_gia_dau REAL NOT NULL DEFAULT 20500,
            so_hoa_don TEXT DEFAULT '',
            thoi_gian_hoa_don TEXT DEFAULT '',
            lech_gio_hd_phut REAL DEFAULT 0.0,
            fms_trip_ids TEXT DEFAULT '',
            ghi_chu TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS explanations (
            log_id INTEGER PRIMARY KEY,
            trang_thai TEXT NOT NULL,
            nhom_ly_do TEXT,
            noi_dung_tai_xe TEXT,
            phan_hoi_ops TEXT,
            lit_truy_thu REAL NOT NULL DEFAULT 0.0,
            cap_nhat_luc TEXT
        )
    """)

    # Tự động vá cột còn thiếu nếu đang chạy trên file fuel_logs.db phiên bản cũ
    migrations = {
        "vehicles": [
            ("khu_vuc_mac_dinh", "TEXT NOT NULL DEFAULT 'Intra-Region'"),
            ("dia_hinh_mac_dinh", "TEXT NOT NULL DEFAULT 'Đồng bằng'"),
            ("dung_tich_binh", "REAL NOT NULL DEFAULT 150.0"),
        ],
        "fuel_logs": [
            ("khu_vuc", "TEXT NOT NULL DEFAULT 'Intra-Region'"),
            ("dia_hinh", "TEXT NOT NULL DEFAULT 'Đồng bằng'"),
            ("don_gia_dau", "REAL NOT NULL DEFAULT 20500"),
            ("so_hoa_don", "TEXT DEFAULT ''"),
            ("thoi_gian_hoa_don", "TEXT DEFAULT ''"),
            ("lech_gio_hd_phut", "REAL DEFAULT 0.0"),
            ("fms_trip_ids", "TEXT DEFAULT ''"),
        ],
    }
    for table, cols in migrations.items():
        existing = {row[1] for row in c.execute(f"PRAGMA table_info({table})").fetchall()}
        for col_name, col_def in cols:
            if col_name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

    conn.commit()
    conn.close()


def make_group_key(loai_xe, khu_vuc, dia_hinh):
    return f"{loai_xe} | {khu_vuc} | {dia_hinh}"


def get_norm_groups():
    conn = get_conn()
    df = pd.read_sql_query("SELECT * FROM norm_groups ORDER BY loai_xe, khu_vuc, dia_hinh", conn)
    conn.close()
    return df


def upsert_norm_group(loai_xe, khu_vuc, dia_hinh, dinh_muc):
    key = make_group_key(loai_xe, khu_vuc, dia_hinh)
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO norm_groups (group_key, loai_xe, khu_vuc, dia_hinh, dinh_muc_thiet_ke)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(group_key) DO UPDATE SET dinh_muc_thiet_ke = excluded.dinh_muc_thiet_ke
    """, (key, loai_xe, khu_vuc, dia_hinh, dinh_muc))
    conn.commit()
    conn.close()


def get_vehicles():
    conn = get_conn()
    df = pd.read_sql_query("SELECT * FROM vehicles ORDER BY bien_so", conn)
    conn.close()
    return df


def upsert_vehicle(bien_so, loai_xe, khu_vuc, dia_hinh, dung_tich):
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO vehicles (bien_so, loai_xe, khu_vuc_mac_dinh, dia_hinh_mac_dinh, dung_tich_binh)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(bien_so) DO UPDATE SET
            loai_xe = excluded.loai_xe,
            khu_vuc_mac_dinh = excluded.khu_vuc_mac_dinh,
            dia_hinh_mac_dinh = excluded.dia_hinh_mac_dinh,
            dung_tich_binh = excluded.dung_tich_binh
    """, (bien_so.strip().upper(), loai_xe, khu_vuc, dia_hinh, dung_tich))
    conn.commit()
    conn.close()


def insert_log(
    thoi_gian, bien_so, loai_log, tai_xe_chay, tai_xe_nhan,
    khu_vuc, dia_hinh, odo, lit_do, lit_adsun, km_fms, don_gia,
    so_hoa_don, thoi_gian_hoa_don, lech_gio_hd_phut, fms_trip_ids, ghi_chu
):
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO fuel_logs (
            thoi_gian, bien_so, loai_log, tai_xe_chay, tai_xe_nhan,
            khu_vuc, dia_hinh, odo, lit_do_pvoil, lit_con_adsun, km_fms, don_gia_dau,
            so_hoa_don, thoi_gian_hoa_don, lech_gio_hd_phut, fms_trip_ids, ghi_chu
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        thoi_gian, bien_so, loai_log, tai_xe_chay.strip(), tai_xe_nhan.strip(),
        khu_vuc, dia_hinh, odo, lit_do, lit_adsun, km_fms, don_gia,
        so_hoa_don.strip(), thoi_gian_hoa_don.strip(), float(lech_gio_hd_phut),
        fms_trip_ids.strip(), ghi_chu.strip()
    ))
    conn.commit()
    conn.close()


def delete_log(log_id):
    conn = get_conn()
    c = conn.cursor()
    c.execute("DELETE FROM explanations WHERE log_id = ?", (log_id,))
    c.execute("DELETE FROM fuel_logs WHERE id = ?", (log_id,))
    conn.commit()
    conn.close()


def get_all_logs():
    conn = get_conn()
    df = pd.read_sql_query("SELECT * FROM fuel_logs ORDER BY bien_so ASC, thoi_gian ASC, id ASC", conn)
    conn.close()
    return df


def get_explanations():
    conn = get_conn()
    df = pd.read_sql_query("SELECT * FROM explanations", conn)
    conn.close()
    return df


def upsert_explanation(log_id, trang_thai, nhom_ly_do, noi_dung_tai_xe, phan_hoi_ops, lit_truy_thu):
    conn = get_conn()
    c = conn.cursor()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    c.execute("""
        INSERT INTO explanations (log_id, trang_thai, nhom_ly_do, noi_dung_tai_xe, phan_hoi_ops, lit_truy_thu, cap_nhat_luc)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(log_id) DO UPDATE SET
            trang_thai = excluded.trang_thai,
            nhom_ly_do = excluded.nhom_ly_do,
            noi_dung_tai_xe = excluded.noi_dung_tai_xe,
            phan_hoi_ops = excluded.phan_hoi_ops,
            lit_truy_thu = excluded.lit_truy_thu,
            cap_nhat_luc = excluded.cap_nhat_luc
    """, (int(log_id), trang_thai, nhom_ly_do, noi_dung_tai_xe.strip(), phan_hoi_ops.strip(), float(lit_truy_thu), now_str))
    conn.commit()
    conn.close()


def get_last_log_for_vehicle(bien_so):
    conn = get_conn()
    df = pd.read_sql_query(
        "SELECT * FROM fuel_logs WHERE bien_so = ? ORDER BY thoi_gian DESC, id DESC LIMIT 1",
        conn, params=(bien_so,)
    )
    conn.close()
    return df.iloc[0] if not df.empty else None


def parse_dt_safe(dt_str):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(dt_str.strip(), fmt)
        except Exception:
            continue
    return None


# ==========================================
# 2. MODULE OCR 2 ẢNH (PVOIL + ODO), ADSUN MIN-WINDOW & FMS TRIPS
# ==========================================
def ocr_images_gemini(pvoil_file, odo_file, api_key):
    """Gọi thẳng Gemini 2.5 Flash REST API (không cần cài thêm SDK) để bóc tách 2 ảnh."""
    parts = [
        {
            "text": (
                "Bạn là hệ thống OCR kiểm toán vận tải Việt Nam. Hãy đọc các ảnh đính kèm "
                "(gồm ảnh hóa đơn/phiếu bơm dầu PVOil và ảnh đồng hồ ODO trên taplo xe tải) "
                "và trả về DUY NHẤT một chuỗi JSON hợp lệ theo schema sau (không kèm giải thích):\n"
                "{\n"
                '  "odo": <số km ODO trên taplo dạng số thực hoặc null>,\n'
                '  "lit_do_pvoil": <số lít dầu đã bơm trên hóa đơn dạng số thực hoặc null>,\n'
                '  "don_gia_dau": <đơn giá VNĐ/lít trên hóa đơn dạng số nguyên hoặc null>,\n'
                '  "thoi_gian_hoa_don": <thời gian in trên hóa đơn định dạng "YYYY-MM-DD HH:MM" hoặc "">,\n'
                '  "so_hoa_don": <số phiếu/mã hóa đơn PVOil dạng chuỗi hoặc "">\n'
                "}"
            )
        }
    ]
    for label, fobj in [("Ảnh hóa đơn PVOil", pvoil_file), ("Ảnh đồng hồ ODO", odo_file)]:
        if fobj is not None:
            raw_bytes = fobj.getvalue()
            b64 = base64.b64encode(raw_bytes).decode("utf-8")
            mime = fobj.type or "image/jpeg"
            parts.append({"text": f"--- {label} ---"})
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    resp = requests.post(url, json=payload, timeout=30)
    resp.raise_for_status()
    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    if text.startswith("```"):
        text = text.strip("`").replace("json", "", 1).strip()
    return json.loads(text)


def ocr_images_demo(log_type, log_dt, last_odo, default_price, simulate_late_invoice=False):
    """Chế độ Demo show feature OCR (không cần API key)."""
    base_odo = float(last_odo) if last_odo else 100000.0
    delta_km = random.choice([185, 240, 310, 420])
    result = {
        "odo": round(base_odo + delta_km, 0),
        "lit_do_pvoil": 0.0,
        "don_gia_dau": int(default_price),
        "thoi_gian_hoa_don": "",
        "so_hoa_don": "",
    }
    if log_type == "Đổ dầu":
        offset_min = random.randint(75, 160) if simulate_late_invoice else random.randint(2, 12)
        inv_dt = log_dt - timedelta(minutes=offset_min)
        result["lit_do_pvoil"] = round(random.uniform(75.0, 155.0), 1)
        result["don_gia_dau"] = random.choice([20350, 20500, 20680])
        result["thoi_gian_hoa_don"] = inv_dt.strftime("%Y-%m-%d %H:%M")
        result["so_hoa_don"] = f"PVOIL-{inv_dt.strftime('%m%d')}-{random.randint(1000, 9999)}"
    return result


def fetch_adsun_min_fuel_window(
    bien_so, log_dt, lit_do_hint=100.0, log_type="Đổ dầu",
    window_before_min=30, window_after_min=15, api_url="", api_token=""
):
    """
    Đối chiếu API Adsun trong cửa sổ [log_dt - window_before_min, log_dt + window_after_min]
    để tìm mức dầu THẤP NHẤT (ngay trước thời điểm bơm dầu).
    """
    start_dt = log_dt - timedelta(minutes=window_before_min)
    end_dt = log_dt + timedelta(minutes=window_after_min)

    if api_url and api_token:
        try:
            headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
            params = {
                "plate": bien_so,
                "from": start_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "to": end_dt.strftime("%Y-%m-%d %H:%M:%S"),
            }
            resp = requests.get(api_url, headers=headers, params=params, timeout=8)
            resp.raise_for_status()
            # Kỳ vọng JSON: [{"time": "YYYY-MM-DD HH:MM:SS", "fuel_level": 24.5}, ...]
            records = resp.json()
            df_ts = pd.DataFrame(records)
            if df_ts.empty or "fuel_level" not in df_ts.columns:
                return None, None, pd.DataFrame(), "API Adsun trả về rỗng hoặc sai cấu trúc JSON."
            min_idx = df_ts["fuel_level"].idxmin()
            return (
                round(float(df_ts.loc[min_idx, "fuel_level"]), 1),
                str(df_ts.loc[min_idx, "time"]),
                df_ts,
                "Đã đồng bộ chuỗi cảm biến thực từ API Adsun."
            )
        except Exception as e:
            return None, None, pd.DataFrame(), f"Lỗi gọi API Adsun: {e}"

    # --- DEMO SIMULATOR: Mô phỏng biểu đồ cảm biến dầu nhảy lên khi bơm ---
    timestamps = []
    levels = []
    min_fuel = round(random.uniform(14.0, 42.0), 1)
    jump_lit = float(lit_do_hint) if (log_type == "Đổ dầu" and lit_do_hint > 0) else 0.0

    # Tạo điểm dữ liệu mỗi 5 phút trong cửa sổ
    total_mins = window_before_min + window_after_min
    min_point_offset = max(5, window_before_min - 5)  # Điểm thấp nhất rơi ngay sát trước lúc chụp Log

    for m in range(0, total_mins + 1, 5):
        t = start_dt + timedelta(minutes=m)
        timestamps.append(t.strftime("%H:%M"))
        if m < min_point_offset:
            # Xe đang chạy tới cây xăng -> dầu giảm dần về đáy
            remaining_steps = (min_point_offset - m) / 5
            levels.append(round(min_fuel + remaining_steps * 0.8 + random.uniform(-0.2, 0.3), 1))
        elif m == min_point_offset:
            # Đúng điểm thấp nhất ngay trước lúc mở nắp bơm
            levels.append(min_fuel)
        elif m <= window_before_min:
            # Đang bơm dầu
            levels.append(round(min_fuel + jump_lit * 0.65, 1))
        else:
            # Bơm xong, mức dầu ổn định ở mức mới
            levels.append(round(min_fuel + jump_lit + random.uniform(-0.5, 0.5), 1))

    df_ts = pd.DataFrame({"time": timestamps, "fuel_level": levels})
    min_idx = df_ts["fuel_level"].idxmin()
    return (
        float(df_ts.loc[min_idx, "fuel_level"]),
        str(df_ts.loc[min_idx, "time"]),
        df_ts,
        f"Demo Adsun ({start_dt.strftime('%H:%M')} → {end_dt.strftime('%H:%M')}): Đã bắt điểm đáy dầu trước khi đổ."
    )


def fetch_fms_trips_between(bien_so, prev_ts_str, curr_dt, odo_delta_hint=None, api_url="", api_token=""):
    """
    Tra cứu các Linehaul Trip trên FMS công ty nằm trong khoảng [prev_ts_str -> curr_dt].
    """
    curr_ts_str = curr_dt.strftime("%Y-%m-%d %H:%M")
    if not prev_ts_str:
        return 0.0, "", pd.DataFrame(), "Xe chưa có mốc Log trước đó (Mốc đầu kỳ → KM FMS = 0)."

    if api_url and api_token:
        try:
            headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
            params = {"plate": bien_so, "from": prev_ts_str, "to": curr_ts_str}
            resp = requests.get(api_url, headers=headers, params=params, timeout=8)
            resp.raise_for_status()
            trips = resp.json()
            df_trips = pd.DataFrame(trips)
            if df_trips.empty:
                return 0.0, "", df_trips, f"Không tìm thấy trip FMS nào trong khoảng {prev_ts_str} → {curr_ts_str}."
            total_km = round(float(df_trips["km"].sum()), 1)
            trip_ids = ", ".join(df_trips["trip_id"].astype(str).tolist())
            return total_km, trip_ids, df_trips, f"Đã kéo {len(df_trips)} trip từ API FMS."
        except Exception as e:
            return 0.0, "", pd.DataFrame(), f"Lỗi gọi API FMS: {e}"

    # --- DEMO SIMULATOR: Tạo 2–3 Linehaul trip thực tế giữa 2 mốc Log ---
    prev_dt = parse_dt_safe(prev_ts_str) or (curr_dt - timedelta(hours=24))
    target_km = float(odo_delta_hint) if (odo_delta_hint and odo_delta_hint > 20) else random.choice([210.0, 295.0, 380.0])
    # Làm lệch nhẹ tự nhiên 1–3% so với ODO thực tế
    total_fms_km = round(target_km * random.uniform(0.96, 0.99), 0)

    routes_pool = [
        "SOC Củ Chi → Hub Bình Dương",
        "Hub Bình Dương → Hub Biên Hòa",
        "SOC Tân Tạo → Hub Cần Thơ",
        "Hub Thủ Đức → SOC Long Thành",
        "SOC Bắc Sài Gòn → Hub Mỹ Tho",
    ]
    n_trips = 2 if total_fms_km < 300 else 3
    span_mins = max(60, int((curr_dt - prev_dt).total_seconds() / 60))
    rows = []
    remaining_km = total_fms_km

    for i in range(n_trips):
        t_start = prev_dt + timedelta(minutes=int(span_mins * (i / n_trips)) + 15)
        t_end = prev_dt + timedelta(minutes=int(span_mins * ((i + 1) / n_trips)) - 15)
        km_i = round(remaining_km / (n_trips - i), 0) if i < n_trips - 1 else remaining_km
        remaining_km -= km_i
        rows.append({
            "trip_id": f"LH-{t_start.strftime('%m%d')}-{random.randint(100, 999)}",
            "tuyen": random.choice(routes_pool),
            "bat_dau": t_start.strftime("%Y-%m-%d %H:%M"),
            "ket_thuc": t_end.strftime("%Y-%m-%d %H:%M"),
            "km": km_i,
        })

    df_trips = pd.DataFrame(rows)
    trip_ids = ", ".join(df_trips["trip_id"].tolist())
    return (
        float(df_trips["km"].sum()),
        trip_ids,
        df_trips,
        f"Demo FMS ({prev_ts_str} → {curr_ts_str}): Khớp {len(df_trips)} Linehaul trip."
    )


# ==========================================
# 3. ENGINE ĐỊNH MỨC NHÓM TỰ ĐỘNG & BẮT GIAN LẬN
# ==========================================
def evaluate_logs(
    df_logs, df_vehicles, df_norms, df_expl,
    adsun_mode, norm_strategy, min_group_samples,
    km_tol_abs, km_tol_pct, pct_reckless, pct_siphon, siphon_min_liters, invoice_time_tol_min
):
    if df_logs.empty:
        return pd.DataFrame(), pd.DataFrame()

    df = df_logs.copy()
    v_cols = ["bien_so", "loai_xe", "dung_tich_binh"]
    df = df.merge(df_vehicles[v_cols], on="bien_so", how="left")
    df["loai_xe"] = df["loai_xe"].fillna("Chưa phân loại")
    df["khu_vuc"] = df["khu_vuc"].fillna("Intra-Region")
    df["dia_hinh"] = df["dia_hinh"].fillna("Đồng bằng")
    df["don_gia_dau"] = df["don_gia_dau"].fillna(20500.0)
    df["lech_gio_hd_phut"] = df["lech_gio_hd_phut"].fillna(0.0)
    df["so_hoa_don"] = df["so_hoa_don"].fillna("")
    df["thoi_gian_hoa_don"] = df["thoi_gian_hoa_don"].fillna("")
    df["fms_trip_ids"] = df["fms_trip_ids"].fillna("")
    df["group_key"] = df.apply(lambda r: make_group_key(r["loai_xe"], r["khu_vuc"], r["dia_hinh"]), axis=1)

    norm_map = dict(zip(df_norms["group_key"], df_norms["dinh_muc_thiet_ke"])) if not df_norms.empty else {}
    default_type_norms = {
        "VAN": 10.0, "Xe tải 2T": 12.0, "Xe tải 3.5T": 14.0,
        "Xe tải 5T": 16.5, "Xe tải 8T": 22.0, "Xe tải 15T": 28.0, "Container": 35.0
    }
    df["dinh_muc_thiet_ke"] = df.apply(
        lambda r: norm_map.get(r["group_key"], default_type_norms.get(r["loai_xe"], 20.0)), axis=1
    )

    df = df.sort_values(["bien_so", "thoi_gian", "id"]).reset_index(drop=True)
    g = df.groupby("bien_so")
    df["odo_truoc"] = g["odo"].shift(1)
    df["adsun_truoc"] = g["lit_con_adsun"].shift(1)
    df["do_truoc"] = g["lit_do_pvoil"].shift(1)

    df["km_thuc_te"] = df["odo"] - df["odo_truoc"]
    df["km_lech_fms"] = df["km_thuc_te"] - df["km_fms"]
    df["pct_lech_fms"] = df.apply(
        lambda r: (r["km_lech_fms"] / r["km_fms"] * 100) if pd.notna(r["km_thuc_te"]) and r["km_fms"] > 0 else None,
        axis=1
    )

    if adsun_mode == "TRƯỚC khi đổ dầu":
        df["dau_tieu_hao"] = (df["adsun_truoc"] + df["do_truoc"]) - df["lit_con_adsun"]
    else:
        df["dau_tieu_hao"] = df["adsun_truoc"] + df["lit_do_pvoil"] - df["lit_con_adsun"]

    df["l_100km_thuc_te"] = df.apply(
        lambda r: (r["dau_tieu_hao"] / r["km_thuc_te"] * 100)
        if pd.notna(r["km_thuc_te"]) and r["km_thuc_te"] > 0 and pd.notna(r["dau_tieu_hao"]) and r["dau_tieu_hao"] >= 0
        else None,
        axis=1
    )

    # Peer-Group Benchmark (Trung vị nhóm sạch)
    valid_mask = (
        df["l_100km_thuc_te"].notna() &
        (df["l_100km_thuc_te"] > 0) &
        (df["l_100km_thuc_te"] <= df["dinh_muc_thiet_ke"] * 1.35)
    )
    df_clean = df[valid_mask]
    peer_stats = df_clean.groupby("group_key", as_index=False).agg(
        so_chang_sach=("id", "count"),
        peer_median=("l_100km_thuc_te", "median"),
        peer_mean=("l_100km_thuc_te", "mean"),
    )

    all_groups = df.groupby(["group_key", "loai_xe", "khu_vuc", "dia_hinh", "dinh_muc_thiet_ke"], as_index=False).agg(
        tong_chang=("km_thuc_te", lambda s: s.notna().sum()),
        tb_thuc_te_toan_nhom=("l_100km_thuc_te", "mean")
    )
    df_group_summary = all_groups.merge(peer_stats, on="group_key", how="left")
    df_group_summary["so_chang_sach"] = df_group_summary["so_chang_sach"].fillna(0).astype(int)

    def pick_applied_norm(r):
        if norm_strategy.startswith("Tự động theo Trung vị nhóm") and r["so_chang_sach"] >= min_group_samples:
            return round(float(r["peer_median"]), 2)
        return round(float(r["dinh_muc_thiet_ke"]), 2)

    df_group_summary["dinh_muc_ap_dung"] = df_group_summary.apply(pick_applied_norm, axis=1)
    df_group_summary["nguon_dinh_muc"] = df_group_summary.apply(
        lambda r: f"Tự động nhóm (n={r['so_chang_sach']})"
        if (norm_strategy.startswith("Tự động theo Trung vị nhóm") and r["so_chang_sach"] >= min_group_samples)
        else "Định mức thiết kế",
        axis=1
    )

    df = df.merge(
        df_group_summary[["group_key", "peer_median", "dinh_muc_ap_dung", "nguon_dinh_muc"]],
        on="group_key", how="left"
    )

    df["dau_chuan_chang"] = (df["km_thuc_te"] * df["dinh_muc_ap_dung"]) / 100.0
    df["dau_vuot_dinh_muc"] = df["dau_tieu_hao"] - df["dau_chuan_chang"]
    df["pct_vuot_dinh_muc"] = df.apply(
        lambda r: ((r["l_100km_thuc_te"] - r["dinh_muc_ap_dung"]) / r["dinh_muc_ap_dung"] * 100)
        if pd.notna(r["l_100km_thuc_te"]) and r["dinh_muc_ap_dung"] > 0 else None,
        axis=1
    )

    def classify_row(r):
        flags = []
        # Kiểm tra lệch giờ hóa đơn PVOil (kể cả mốc đầu)
        if r["loai_log"] == "Đổ dầu" and abs(float(r["lech_gio_hd_phut"])) > invoice_time_tol_min:
            flags.append(f"🟣 LỆCH GIỜ HÓA ĐƠN ({int(abs(r['lech_gio_hd_phut']))}p)")

        if pd.isna(r["odo_truoc"]):
            return " | ".join(flags) if flags else "⚪ Chốt mốc đầu"
        if r["km_thuc_te"] <= 0:
            flags.append("⚠️ Lỗi ODO (<= 0)")
            return " | ".join(flags)

        if pd.notna(r["dau_tieu_hao"]) and r["dau_tieu_hao"] < 0:
            flags.append("⚠️ Dầu âm (Lỗi cảm biến/Nhập sai)")

        pct_over = r["pct_vuot_dinh_muc"]
        lit_over = r["dau_vuot_dinh_muc"]
        if pd.notna(pct_over):
            if pct_over >= pct_siphon or (pd.notna(lit_over) and lit_over >= siphon_min_liters):
                flags.append("🔴 NGHI HÚT DẦU / KHỐNG HÓA ĐƠN")
            elif pct_over >= pct_reckless:
                flags.append("🟠 CHẠY ẨU / HAO DẦU")

        if r["km_fms"] == 0 and r["km_thuc_te"] > km_tol_abs:
            flags.append("🟡 CHẠY KHÔNG TRIP FMS (VIỆC RIÊNG)")
        elif pd.notna(r["km_lech_fms"]) and r["km_lech_fms"] > km_tol_abs:
            if pd.isna(r["pct_lech_fms"]) or r["pct_lech_fms"] > km_tol_pct:
                flags.append("🟡 NGHI CHẠY VIỆC RIÊNG")

        return " | ".join(flags) if flags else "🟢 Bình thường"

    df["canh_bao"] = df.apply(classify_row, axis=1)
    df["is_flagged"] = ~df["canh_bao"].isin(["🟢 Bình thường", "⚪ Chốt mốc đầu"])

    def suggest_deduction(r):
        if not r["is_flagged"]:
            return 0.0
        lit_from_fuel = max(0.0, float(r["dau_vuot_dinh_muc"])) if pd.notna(r["dau_vuot_dinh_muc"]) else 0.0
        lit_from_km = 0.0
        if ("VIỆC RIÊNG" in r["canh_bao"]) and pd.notna(r["km_lech_fms"]) and r["km_lech_fms"] > 0:
            lit_from_km = float(r["km_lech_fms"]) * float(r["dinh_muc_ap_dung"]) / 100.0
        return round(lit_from_fuel + lit_from_km, 1)

    df["goi_y_truy_thu_lit"] = df.apply(suggest_deduction, axis=1)

    if not df_expl.empty:
        df = df.merge(df_expl, left_on="id", right_on="log_id", how="left")
    else:
        for col in ["trang_thai", "nhom_ly_do", "noi_dung_tai_xe", "phan_hoi_ops", "lit_truy_thu", "cap_nhat_luc"]:
            df[col] = None

    df["trang_thai_case"] = df.apply(
        lambda r: r["trang_thai"] if pd.notna(r["trang_thai"]) else ("⏳ Chờ giải trình" if r["is_flagged"] else "-"),
        axis=1
    )
    df["lit_truy_thu"] = df["lit_truy_thu"].fillna(0.0)
    df["lit_truy_thu_chot"] = df.apply(
        lambda r: r["lit_truy_thu"] if r["trang_thai_case"] == "❌ Từ chối - Chốt truy thu" else 0.0,
        axis=1
    )
    df["tien_hoa_don_pvoil"] = df["lit_do_pvoil"] * df["don_gia_dau"]
    df["tien_truy_thu_chot"] = df["lit_truy_thu_chot"] * df["don_gia_dau"]

    return df, df_group_summary


# ==========================================
# 4. GIAO DIỆN STREAMLIT
# ==========================================
st.set_page_config(page_title="Fleet Fuel Audit Pro", layout="wide")
init_db()

# Khởi tạo session_state cho luồng Auto-fill OCR + Adsun + FMS
if "form_ver" not in st.session_state:
    st.session_state.form_ver = 0
if "last_plate_ui" not in st.session_state:
    st.session_state.last_plate_ui = None
if "draft" not in st.session_state:
    st.session_state.draft = {}
if "adsun_series" not in st.session_state:
    st.session_state.adsun_series = pd.DataFrame()
if "adsun_msg" not in st.session_state:
    st.session_state.adsun_msg = ""
if "fms_trips_df" not in st.session_state:
    st.session_state.fms_trips_df = pd.DataFrame()
if "fms_msg" not in st.session_state:
    st.session_state.fms_msg = ""

st.title("🚛 Fleet Fuel Audit — OCR Hóa Đơn/ODO, Đối Soát Adsun/FMS & Finance")

# --- SIDEBAR ---
with st.sidebar:
    st.header("⚙️ Cấu hình Đối soát")
    adsun_mode = st.radio(
        "Thời điểm đọc cảm biến dầu Adsun:",
        ["TRƯỚC khi đổ dầu", "SAU khi đổ dầu"],
        index=0,
        help="Khuyên dùng 'TRƯỚC khi đổ dầu' kết hợp tính năng quét Min dầu Adsun trong cửa sổ thời gian."
    )
    norm_strategy = st.radio(
        "Cơ chế định mức bắt cheating:",
        [
            "Tự động theo Trung vị nhóm (Peer Benchmark)",
            "Cố định theo Bảng định mức thiết kế",
        ],
        index=0
    )
    min_group_samples = st.number_input("Số chặng sạch tối thiểu tính ĐM nhóm", min_value=2, max_value=20, value=3, step=1)

    st.subheader("Ngưỡng bắt gian lận")
    pct_reckless = st.slider("Ngưỡng Chạy ẩu (% vượt ĐM nhóm)", 5, 30, 12)
    pct_siphon = st.slider("Ngưỡng Hút dầu (% vượt ĐM nhóm)", 15, 60, 25)
    siphon_min_liters = st.number_input("Hoặc hụt đột biến từ (Lít/chặng)", min_value=5.0, value=18.0, step=1.0)
    km_tol_abs = st.number_input("Độ lệch KM FMS cho phép (km)", min_value=0.0, value=15.0, step=5.0)
    km_tol_pct = st.slider("Và vượt quá (% KM FMS)", 1, 30, 10)
    invoice_time_tol_min = st.number_input("Lệch giờ Hóa đơn PVOil tối đa (phút)", min_value=5, max_value=240, value=45, step=5)
    default_fuel_price = st.number_input("Đơn giá dầu mặc định (VNĐ/Lít)", min_value=10000, max_value=40000, value=20500, step=100)

    st.divider()
    with st.expander("🔑 Cấu hình API (OCR / Adsun / FMS)", expanded=False):
        gemini_api_key = st.text_input("Gemini API Key (Để OCR ảnh thật)", type="password")
        adsun_api_url = st.text_input("Adsun History API URL", placeholder="[https://api.adsun.vn/fuel/history](https://api.adsun.vn/fuel/history)")
        adsun_api_token = st.text_input("Adsun API Token", type="password")
        fms_api_url = st.text_input("FMS Trips API URL", placeholder="[https://fms.internal/api/trips](https://fms.internal/api/trips)")
        fms_api_token = st.text_input("FMS API Token", type="password")

    st.divider()
    st.subheader("🚚 Thêm / Sửa Xe & Nhóm mặc định")
    with st.form("vehicle_form", clear_on_submit=True):
        v_plate = st.text_input("Biển số xe (VD: 51C-888.01)")
        v_type = st.selectbox("Loại xe", VEHICLE_TYPES)
        v_scope = st.selectbox("Khu vực mặc định", ROUTE_SCOPES)
        v_terrain = st.selectbox("Địa hình mặc định", TERRAINS)
        v_cap = st.number_input("Dung tích bình dầu (Lít)", min_value=30.0, max_value=600.0, value=200.0, step=10.0)
        if st.form_submit_button("Lưu thông tin xe"):
            if v_plate.strip():
                upsert_vehicle(v_plate, v_type, v_scope, v_terrain, v_cap)
                st.success(f"Đã lưu xe {v_plate.upper()}")
                st.rerun()
            else:
                st.error("Vui lòng nhập biển số.")

# Load & evaluate
df_norms = get_norm_groups()
df_vehicles = get_vehicles()
df_raw_logs = get_all_logs()
df_expl = get_explanations()

df_eval, df_group_summary = evaluate_logs(
    df_raw_logs, df_vehicles, df_norms, df_expl,
    adsun_mode, norm_strategy, min_group_samples,
    km_tol_abs, km_tol_pct, pct_reckless, pct_siphon, siphon_min_liters, invoice_time_tol_min
)

pending_cases_cnt = 0
if not df_eval.empty:
    pending_cases_cnt = int(df_eval["trang_thai_case"].isin(["⏳ Chờ giải trình", "📩 Đã giải trình - Chờ duyệt"]).sum())

tab1, tab2, tab3, tab4, tab5 = st.tabs([
    "📝 Nhập Log & Quét Ảnh",
    "🚨 Dashboard & Nhóm Định Mức",
    f"📋 Giải Trình Tài Xế ({pending_cases_cnt})",
    "💰 Bảng Kê Finance",
    "⚙️ Ma Trận ĐM & Dữ Liệu"
])

# ==========================================
# TAB 1: NHẬP LOG TAG (OCR 2 ẢNH + ADSUN MIN + FMS AUTO-LOOKUP)
# ==========================================
with tab1:
    if df_vehicles.empty:
        st.warning("Chưa có dữ liệu xe. Chạy `python seed_db.py` trong Terminal hoặc thêm xe ở thanh bên trái.")
    else:
        # --- BƯỚC 1: THÔNG TIN CƠ BẢN DO TÀI XẾ NHẬP ---
        with st.container(border=True):
            st.markdown("### Bước 1: Thông tin cơ bản (Form tài xế gửi lên)")
            r1c1, r1c2, r1c3, r1c4 = st.columns(4)
            with r1c1:
                selected_plate = st.selectbox("Biển số xe", df_vehicles["bien_so"].tolist())
            with r1c2:
                log_type = st.radio("Loại Log Tag", ["Đổ dầu", "Bàn giao xe"], horizontal=True)
            with r1c3:
                log_date = st.date_input("Ngày chụp Log", value=datetime.now().date())
            with r1c4:
                log_time = st.time_input("Giờ chụp Log", value=datetime.now().time().replace(second=0, microsecond=0))

            v_row = df_vehicles[df_vehicles["bien_so"] == selected_plate].iloc[0]
            last_log = get_last_log_for_vehicle(selected_plate)
            log_dt = datetime.combine(log_date, log_time)

            # Reset bản nháp mỗi khi đổi xe
            if st.session_state.last_plate_ui != selected_plate:
                st.session_state.last_plate_ui = selected_plate
                st.session_state.draft = {
                    "odo": float(last_log["odo"]) if last_log is not None else 0.0,
                    "lit_do": 0.0,
                    "don_gia": int(default_fuel_price),
                    "lit_adsun": 0.0,
                    "km_fms": 0.0,
                    "so_hoa_don": "",
                    "thoi_gian_hoa_don": "",
                    "lech_gio_hd_phut": 0.0,
                    "fms_trip_ids": "",
                    "ghi_chu": "",
                }
                st.session_state.adsun_series = pd.DataFrame()
                st.session_state.adsun_msg = ""
                st.session_state.fms_trips_df = pd.DataFrame()
                st.session_state.fms_msg = ""
                st.session_state.form_ver += 1

            default_driver = ""
            if last_log is not None:
                st.info(
                    f"📌 **Kỳ gần nhất ({last_log['thoi_gian']} | {last_log['loai_log']}):** "
                    f"ODO = **{last_log['odo']:,.0f} km** | Dầu Adsun = **{last_log['lit_con_adsun']:.1f} L** | "
                    f"Đã đổ = **{last_log['lit_do_pvoil']:.1f} L** | Tài xế = **{last_log['tai_xe_chay']}**"
                    + (f" → Bàn giao **{last_log['tai_xe_nhan']}**" if last_log["tai_xe_nhan"] else "")
                )
                default_driver = last_log["tai_xe_nhan"] if last_log["tai_xe_nhan"] else last_log["tai_xe_chay"]
            else:
                st.info("📌 Xe chưa có log trước đó. Lần nhập này sẽ là **Mốc đầu (Baseline)**.")

            r2c1, r2c2, r2c3, r2c4 = st.columns(4)
            with r2c1:
                tai_xe_chay = st.text_input("Tài xế chạy / đi đổ", value=default_driver, key=f"tx_chay_{selected_plate}")
            with r2c2:
                tai_xe_nhan = st.text_input("Tài xế nhận xe (Nếu bàn giao)", disabled=(log_type == "Đổ dầu"))
            with r2c3:
                khu_vuc = st.selectbox(
                    "Khu vực hoạt động",
                    ROUTE_SCOPES,
                    index=ROUTE_SCOPES.index(v_row["khu_vuc_mac_dinh"]) if v_row["khu_vuc_mac_dinh"] in ROUTE_SCOPES else 0
                )
            with r2c4:
                dia_hinh = st.selectbox(
                    "Địa hình chặng",
                    TERRAINS,
                    index=TERRAINS.index(v_row["dia_hinh_mac_dinh"]) if v_row["dia_hinh_mac_dinh"] in TERRAINS else 0
                )

        # --- BƯỚC 2: UPLOAD 2 ẢNH (OCR) + ĐỐI CHIẾU TỰ ĐỘNG ADSUN & FMS ---
        with st.container(border=True):
            st.markdown("### Bước 2: Đọc ảnh tự động (Hóa đơn PVOil & ODO) + Đồng bộ API Adsun & FMS")

            oc1, oc2 = st.columns([2, 1])
            with oc1:
                ocr_engine = st.radio(
                    "Chế độ đọc ảnh OCR:",
                    ["🧪 Demo giả lập (Show feature không cần API Key)", "🤖 Gemini Vision AI (Đọc ảnh thật)"],
                    horizontal=True
                )
            with oc2:
                sim_late_inv = st.checkbox(
                    "Giả lập hóa đơn lệch giờ > 60p (Test bắt gian lận)",
                    value=False,
                    disabled=not ocr_engine.startswith("🧪")
                )

            u1, u2 = st.columns(2)
            with u1:
                img_pvoil = st.file_uploader(
                    "1. Ảnh Hóa đơn PVOil (Bóc tách Lít đổ, Đơn giá, Giờ in hóa đơn)",
                    type=["jpg", "jpeg", "png", "webp"],
                    disabled=(log_type == "Bàn giao xe"),
                    key="up_pvoil"
                )
                if img_pvoil is not None:
                    st.image(img_pvoil, caption="Ảnh hóa đơn PVOil tài xế gửi", width=260)
            with u2:
                img_odo = st.file_uploader(
                    "2. Ảnh đồng hồ ODO ngay tại lúc đổ dầu / bàn giao",
                    type=["jpg", "jpeg", "png", "webp"],
                    key="up_odo"
                )
                if img_odo is not None:
                    st.image(img_odo, caption="Ảnh taplo ODO tài xế gửi", width=260)

            b1, b2, b3 = st.columns(3)
            with b1:
                btn_ocr = st.button("🔍 1. Quét ảnh OCR & Điền Form", use_container_width=True, type="primary")
            with b2:
                btn_api = st.button("📡 2. Đối chiếu Adsun (Min dầu) & FMS (Trips)", use_container_width=True)
            with b3:
                btn_all = st.button("⚡ Chạy tự động TẤT CẢ (OCR + Adsun + FMS)", use_container_width=True)

            def run_ocr_pipeline():
                if ocr_engine.startswith("🤖"):
                    if not gemini_api_key:
                        st.error("Vui lòng nhập **Gemini API Key** ở mục `🔑 Cấu hình API` bên thanh trái.")
                        return False
                    if img_odo is None and (log_type == "Đổ dầu" and img_pvoil is None):
                        st.warning("Vui lòng tải lên ít nhất 1 ảnh (Hóa đơn PVOil hoặc ODO) để AI đọc.")
                        return False
                    with st.spinner("Đang gọi Gemini Vision đọc ảnh hóa đơn PVOil và đồng hồ ODO..."):
                        parsed = ocr_images_gemini(img_pvoil if log_type == "Đổ dầu" else None, img_odo, gemini_api_key)
                else:
                    # Demo mode vẫn cho chạy kể cả khi chưa upload ảnh để demo nhanh
                    parsed = ocr_images_demo(
                        log_type, log_dt,
                        last_log["odo"] if last_log is not None else 100000.0,
                        default_fuel_price,
                        simulate_late_invoice=sim_late_inv
                    )

                if parsed.get("odo") is not None:
                    st.session_state.draft["odo"] = float(parsed["odo"])
                if log_type == "Đổ dầu":
                    if parsed.get("lit_do_pvoil") is not None:
                        st.session_state.draft["lit_do"] = float(parsed["lit_do_pvoil"])
                    if parsed.get("don_gia_dau") is not None:
                        st.session_state.draft["don_gia"] = int(parsed["don_gia_dau"])
                    inv_ts = parsed.get("thoi_gian_hoa_don") or ""
                    st.session_state.draft["thoi_gian_hoa_don"] = inv_ts
                    st.session_state.draft["so_hoa_don"] = parsed.get("so_hoa_don") or ""
                    inv_dt = parse_dt_safe(inv_ts)
                    if inv_dt is not None:
                        diff_min = round((log_dt - inv_dt).total_seconds() / 60.0, 1)
                        st.session_state.draft["lech_gio_hd_phut"] = diff_min
                    else:
                        st.session_state.draft["lech_gio_hd_phut"] = 0.0
                else:
                    st.session_state.draft["lit_do"] = 0.0
                    st.session_state.draft["thoi_gian_hoa_don"] = ""
                    st.session_state.draft["so_hoa_don"] = ""
                    st.session_state.draft["lech_gio_hd_phut"] = 0.0

                st.session_state.form_ver += 1
                return True

            def run_adsun_fms_pipeline():
                # 1. Tra cứu Adsun Min-Window (điểm dầu thấp nhất ngay trước khi bơm)
                min_fuel, min_t, df_ts, adsun_msg = fetch_adsun_min_fuel_window(
                    selected_plate, log_dt,
                    lit_do_hint=st.session_state.draft.get("lit_do", 100.0),
                    log_type=log_type,
                    window_before_min=30, window_after_min=15,
                    api_url=adsun_api_url, api_token=adsun_api_token
                )
                st.session_state.adsun_series = df_ts
                st.session_state.adsun_msg = adsun_msg
                if min_fuel is not None:
                    st.session_state.draft["lit_adsun"] = float(min_fuel)

                # 2. Tra cứu FMS Linehaul trips giữa [Log kỳ trước -> Log hiện tại]
                prev_ts = str(last_log["thoi_gian"]) if last_log is not None else ""
                odo_hint = (st.session_state.draft.get("odo", 0) - float(last_log["odo"])) if last_log is not None else 0
                total_km, trip_ids, df_trips, fms_msg = fetch_fms_trips_between(
                    selected_plate, prev_ts, log_dt,
                    odo_delta_hint=odo_hint if odo_hint > 0 else None,
                    api_url=fms_api_url, api_token=fms_api_token
                )
                st.session_state.fms_trips_df = df_trips
                st.session_state.fms_msg = fms_msg
                st.session_state.draft["km_fms"] = float(total_km)
                st.session_state.draft["fms_trip_ids"] = trip_ids

                # Gộp tự động Số HĐ + Mã Trip vào ghi chú
                parts_note = []
                if st.session_state.draft.get("so_hoa_don"):
                    parts_note.append(f"HĐ {st.session_state.draft['so_hoa_don']}")
                if trip_ids:
                    parts_note.append(f"FMS [{trip_ids}]")
                st.session_state.draft["ghi_chu"] = " | ".join(parts_note)
                st.session_state.form_ver += 1

            if btn_ocr:
                if run_ocr_pipeline():
                    st.toast("Đã bóc tách dữ liệu từ ảnh và điền vào form!", icon="✅")
                    st.rerun()
            if btn_api:
                run_adsun_fms_pipeline()
                st.toast("Đã đối chiếu Adsun Min-Window & FMS Linehaul Trips!", icon="📡")
                st.rerun()
            if btn_all:
                if run_ocr_pipeline():
                    run_adsun_fms_pipeline()
                    st.toast("Đã hoàn tất OCR + Adsun + FMS!", icon="⚡")
                    st.rerun()

            # Cảnh báo kiểm tra độ lệch thời gian hóa đơn PVOil vs thời gian chụp Log
            draft = st.session_state.draft
            if log_type == "Đổ dầu" and draft.get("thoi_gian_hoa_don"):
                diff_m = float(draft.get("lech_gio_hd_phut", 0.0))
                if abs(diff_m) > invoice_time_tol_min:
                    st.error(
                        f"🚨 **CẢNH BÁO LỆCH GIỜ HÓA ĐƠN PVOIL:** Hóa đơn `{draft.get('so_hoa_don')}` in lúc "
                        f"**{draft['thoi_gian_hoa_don']}**, lệch **{abs(diff_m):.0f} phút** so với giờ chụp Log "
                        f"(vượt ngưỡng {invoice_time_tol_min} phút). Log này sẽ tự động gắn cờ kiểm tra gian lận!"
                    )
                else:
                    st.success(
                        f"✅ **Hóa đơn PVOil hợp lệ thời gian:** `{draft.get('so_hoa_don')}` lúc "
                        f"**{draft['thoi_gian_hoa_don']}** (chênh lệch {abs(diff_m):.0f} phút ≤ {invoice_time_tol_min} phút)."
                    )

            # Hiển thị trực quan kết quả đối chiếu Adsun Min-Window & FMS Trips
            if not st.session_state.adsun_series.empty or not st.session_state.fms_trips_df.empty:
                vis1, vis2 = st.columns(2)
                with vis1:
                    if not st.session_state.adsun_series.empty:
                        st.caption(f"📡 {st.session_state.adsun_msg}")
                        df_a = st.session_state.adsun_series
                        min_row = df_a.loc[df_a["fuel_level"].idxmin()]
                        fig_a = go.Figure()
                        fig_a.add_trace(go.Scatter(x=df_a["time"], y=df_a["fuel_level"], mode="lines+markers", name="Cảm biến Adsun (L)"))
                        fig_a.add_trace(go.Scatter(
                            x=[min_row["time"]], y=[min_row["fuel_level"]],
                            mode="markers+text", text=[f"Đáy: {min_row['fuel_level']}L"],
                            textposition="bottom center",
                            marker=dict(color="red", size=12), name="Mức dầu thấp nhất trước đổ"
                        ))
                        fig_a.update_layout(height=230, margin=dict(l=10, r=10, t=25, b=10), yaxis_title="Lít dầu")
                        st.plotly_chart(fig_a, use_container_width=True)
                with vis2:
                    if not st.session_state.fms_trips_df.empty:
                        st.caption(f"🗺️ {st.session_state.fms_msg}")
                        st.dataframe(st.session_state.fms_trips_df, use_container_width=True, hide_index=True, height=200)
                    elif st.session_state.fms_msg:
                        st.info(st.session_state.fms_msg)

        # --- BƯỚC 3: XÁC NHẬN THÔNG SỐ ĐÃ AUTO-FILL & LƯU LOG ---
        ver = st.session_state.form_ver
        with st.form(f"confirm_log_form_{ver}"):
            st.markdown("### Bước 3: Kiểm tra số liệu đã tự điền & Lưu Log Tag")
            m1, m2, m3, m4, m5 = st.columns(5)
            with m1:
                odo_val = st.number_input("1. ODO (Từ ảnh ODO)", min_value=0.0, value=float(draft.get("odo", 0.0)), step=1.0)
            with m2:
                lit_do_val = st.number_input(
                    "2. Lít đổ PVOil (Từ HĐ)", min_value=0.0,
                    value=0.0 if log_type == "Bàn giao xe" else float(draft.get("lit_do", 0.0)),
                    step=0.5, disabled=(log_type == "Bàn giao xe")
                )
            with m3:
                lit_adsun_val = st.number_input(
                    f"3. Dầu Adsun ({adsun_mode})", min_value=0.0,
                    value=float(draft.get("lit_adsun", 0.0)), step=0.5
                )
            with m4:
                km_fms_val = st.number_input("4. KM Linehaul (Từ FMS)", min_value=0.0, value=float(draft.get("km_fms", 0.0)), step=1.0)
            with m5:
                don_gia_val = st.number_input(
                    "Đơn giá dầu (Auto từ HĐ)", min_value=0,
                    value=int(draft.get("don_gia", default_fuel_price)), step=100
                )

            ex1, ex2, ex3 = st.columns(3)
            with ex1:
                so_hd_val = st.text_input("Số hóa đơn PVOil", value=str(draft.get("so_hoa_don", "")), disabled=(log_type == "Bàn giao xe"))
            with ex2:
                tg_hd_val = st.text_input("Giờ in hóa đơn (YYYY-MM-DD HH:MM)", value=str(draft.get("thoi_gian_hoa_don", "")), disabled=(log_type == "Bàn giao xe"))
            with ex3:
                fms_ids_val = st.text_input("Danh sách mã Trip FMS", value=str(draft.get("fms_trip_ids", "")))

            ghi_chu = st.text_input("Ghi chú bổ sung", value=str(draft.get("ghi_chu", "")))

            if st.form_submit_button("💾 Xác nhận & Lưu Log Tag", type="primary", use_container_width=True):
                if not tai_xe_chay.strip():
                    st.error("Vui lòng nhập tên tài xế chịu trách nhiệm ở Bước 1.")
                elif log_type == "Bàn giao xe" and not tai_xe_nhan.strip():
                    st.error("Loại 'Bàn giao xe' bắt buộc nhập Tài xế nhận xe ở Bước 1.")
                else:
                    ts_str = log_dt.strftime("%Y-%m-%d %H:%M")
                    # Tính lại độ lệch giờ hóa đơn lần cuối nếu người dùng có sửa tay
                    final_diff_min = 0.0
                    if log_type == "Đổ dầu" and tg_hd_val.strip():
                        inv_dt_chk = parse_dt_safe(tg_hd_val)
                        if inv_dt_chk is not None:
                            final_diff_min = round((log_dt - inv_dt_chk).total_seconds() / 60.0, 1)

                    insert_log(
                        ts_str, selected_plate, log_type, tai_xe_chay,
                        "" if log_type == "Đổ dầu" else tai_xe_nhan,
                        khu_vuc, dia_hinh, odo_val,
                        0.0 if log_type == "Bàn giao xe" else lit_do_val,
                        lit_adsun_val, km_fms_val, don_gia_val,
                        "" if log_type == "Bàn giao xe" else so_hd_val,
                        "" if log_type == "Bàn giao xe" else tg_hd_val,
                        final_diff_min, fms_ids_val, ghi_chu
                    )
                    # Reset draft sau khi lưu thành công
                    st.session_state.last_plate_ui = None
                    st.success(f"Đã lưu Log thành công cho xe {selected_plate} lúc {ts_str}!")
                    st.rerun()

# ==========================================
# TAB 2: DASHBOARD BẮT GIAN LẬN & NHÓM ĐỊNH MỨC
# ==========================================
with tab2:
    if df_eval.empty:
        st.info("Chưa có dữ liệu log để phân tích.")
    else:
        st.subheader("🎯 Bảng Định Mức Tự Động Theo Tập Nhóm (Loại xe × Khu vực × Địa hình)")
        st.dataframe(
            df_group_summary.rename(columns={
                "group_key": "Tập Nhóm",
                "dinh_muc_thiet_ke": "ĐM Thiết kế",
                "so_chang_sach": "Số chặng sạch",
                "peer_median": "Trung vị nhóm",
                "tb_thuc_te_toan_nhom": "TB toàn nhóm",
                "dinh_muc_ap_dung": "ĐM Áp dụng bắt lỗi",
                "nguon_dinh_muc": "Nguồn ĐM"
            })[["Tập Nhóm", "ĐM Thiết kế", "Số chặng sạch", "Trung vị nhóm", "TB toàn nhóm", "ĐM Áp dụng bắt lỗi", "Nguồn ĐM"]].style.format({
                "ĐM Thiết kế": "{:.1f}", "Trung vị nhóm": "{:.2f}",
                "TB toàn nhóm": "{:.2f}", "ĐM Áp dụng bắt lỗi": "{:.2f}"
            }, na_rep="-"),
            use_container_width=True,
            hide_index=True
        )

        st.divider()
        f1, f2, f3, f4 = st.columns(4)
        with f1:
            sel_groups = st.multiselect("Lọc Tập Nhóm", sorted(df_eval["group_key"].unique().tolist()), default=sorted(df_eval["group_key"].unique().tolist()))
        with f2:
            sel_plates = st.multiselect("Lọc Biển số", sorted(df_eval["bien_so"].unique().tolist()), default=sorted(df_eval["bien_so"].unique().tolist()))
        with f3:
            sel_drivers = st.multiselect("Lọc Tài xế", sorted(df_eval["tai_xe_chay"].unique().tolist()), default=sorted(df_eval["tai_xe_chay"].unique().tolist()))
        with f4:
            only_alerts = st.checkbox("Chỉ hiện ca bất thường", value=False)

        df_view = df_eval[
            df_eval["group_key"].isin(sel_groups) &
            df_eval["bien_so"].isin(sel_plates) &
            df_eval["tai_xe_chay"].isin(sel_drivers)
        ].copy()
        if only_alerts:
            df_view = df_view[df_view["is_flagged"]]

        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("🔴 Nghi Hút dầu", int(df_view["canh_bao"].str.contains("HÚT DẦU").sum()))
        k2.metric("🟠 Chạy ẩu", int(df_view["canh_bao"].str.contains("CHẠY ẨU").sum()))
        k3.metric("🟡 Việc riêng (FMS)", int(df_view["canh_bao"].str.contains("VIỆC RIÊNG").sum()))
        k4.metric("🟣 Lệch giờ HĐ", int(df_view["canh_bao"].str.contains("LỆCH GIỜ").sum()))
        k5.metric("⛽ Dầu vượt ĐM nhóm", f"{df_view['dau_vuot_dinh_muc'].clip(lower=0).sum():.1f} L")

        st.subheader("Bảng Đối Soát Chi Tiết Từng Chặng")
        cols_map = {
            "id": "ID", "thoi_gian": "Thời gian", "bien_so": "Biển số", "group_key": "Tập Nhóm",
            "tai_xe_chay": "Tài xế", "km_thuc_te": "KM ODO", "km_fms": "KM FMS", "km_lech_fms": "Lệch KM",
            "dau_tieu_hao": "Tiêu hao (L)", "dinh_muc_ap_dung": "ĐM Nhóm",
            "l_100km_thuc_te": "Thực tế (L/100)", "dau_vuot_dinh_muc": "Vượt ĐM (L)",
            "canh_bao": "Cảnh báo", "trang_thai_case": "Giải trình"
        }
        st.dataframe(
            df_view[list(cols_map.keys())].rename(columns=cols_map).style.format({
                "KM ODO": "{:,.0f}", "KM FMS": "{:,.0f}", "Lệch KM": "{:+,.0f}",
                "Tiêu hao (L)": "{:.1f}", "ĐM Nhóm": "{:.2f}",
                "Thực tế (L/100)": "{:.1f}", "Vượt ĐM (L)": "{:+.1f}"
            }, na_rep="-"),
            use_container_width=True,
            hide_index=True
        )

        st.divider()
        c_ch1, c_ch2 = st.columns(2)
        df_chart = df_view.dropna(subset=["l_100km_thuc_te"])
        with c_ch1:
            st.subheader("📊 So sánh Thực tế vs Định mức theo Tập Nhóm")
            if not df_chart.empty:
                fig = px.strip(
                    df_chart, x="group_key", y="l_100km_thuc_te", color="canh_bao",
                    hover_data=["bien_so", "tai_xe_chay", "thoi_gian", "dinh_muc_ap_dung", "dau_vuot_dinh_muc"],
                    labels={"group_key": "Tập nhóm", "l_100km_thuc_te": "Thực tế (L/100km)", "canh_bao": "Cảnh báo"}
                )
                fig.update_traces(marker=dict(size=10))
                st.plotly_chart(fig, use_container_width=True)
        with c_ch2:
            st.subheader("👤 Xếp hạng Tài xế theo Tập Nhóm")
            if not df_chart.empty:
                df_drv = df_chart.groupby(["tai_xe_chay", "group_key"], as_index=False).agg(
                    so_chang=("id", "count"),
                    tb_ca_nhan=("l_100km_thuc_te", "mean"),
                    dm_nhom=("dinh_muc_ap_dung", "first"),
                    tong_dau_vuot=("dau_vuot_dinh_muc", "sum"),
                    tong_km_lech=("km_lech_fms", "sum")
                )
                df_drv["pct_lech_nhom"] = (df_drv["tb_ca_nhan"] - df_drv["dm_nhom"]) / df_drv["dm_nhom"] * 100
                df_drv = df_drv.sort_values("tong_dau_vuot", ascending=False)
                st.dataframe(
                    df_drv.rename(columns={
                        "tai_xe_chay": "Tài xế", "group_key": "Nhóm", "so_chang": "Chặng",
                        "tb_ca_nhan": "TB Tài xế", "dm_nhom": "ĐM Nhóm",
                        "pct_lech_nhom": "% Lệch nhóm", "tong_dau_vuot": "Vượt ĐM (L)", "tong_km_lech": "Lệch FMS (km)"
                    }).style.format({
                        "TB Tài xế": "{:.1f}", "ĐM Nhóm": "{:.1f}",
                        "% Lệch nhóm": "{:+.1f}%", "Vượt ĐM (L)": "{:+.1f}", "Lệch FMS (km)": "{:+,.0f}"
                    }),
                    use_container_width=True,
                    hide_index=True
                )

# ==========================================
# TAB 3: VIEW GIẢI TRÌNH CỦA TÀI XẾ (CASES)
# ==========================================
with tab3:
    st.subheader("📋 Quản lý Case Vi Phạm & Giải Trình Tài Xế")
    if df_eval.empty:
        st.info("Chưa có dữ liệu.")
    else:
        df_cases = df_eval[df_eval["is_flagged"]].copy()
        if df_cases.empty:
            st.success("🎉 Không có case bất thường nào cần giải trình!")
        else:
            s1, s2, s3, s4 = st.columns(4)
            s1.metric("⏳ Chờ giải trình", int((df_cases["trang_thai_case"] == "⏳ Chờ giải trình").sum()))
            s2.metric("📩 Chờ Ops duyệt", int((df_cases["trang_thai_case"] == "📩 Đã giải trình - Chờ duyệt").sum()))
            s3.metric("✅ Chấp nhận (Hợp lệ)", int((df_cases["trang_thai_case"] == "✅ Chấp nhận (Hợp lệ)").sum()))
            s4.metric("❌ Đã chốt truy thu", int((df_cases["trang_thai_case"] == "❌ Từ chối - Chốt truy thu").sum()))

            fc1, fc2 = st.columns([2, 1])
            with fc1:
                status_filter = st.multiselect("Lọc trạng thái xử lý", EXPLANATION_STATUSES, default=EXPLANATION_STATUSES)
            with fc2:
                driver_case_filter = st.multiselect("Lọc tài xế", sorted(df_cases["tai_xe_chay"].unique().tolist()), default=sorted(df_cases["tai_xe_chay"].unique().tolist()))

            df_cases_view = df_cases[
                df_cases["trang_thai_case"].isin(status_filter) &
                df_cases["tai_xe_chay"].isin(driver_case_filter)
            ].sort_values("thoi_gian", ascending=False)

            st.dataframe(
                df_cases_view[[
                    "id", "thoi_gian", "bien_so", "tai_xe_chay", "group_key",
                    "canh_bao", "dau_vuot_dinh_muc", "km_lech_fms",
                    "trang_thai_case", "nhom_ly_do", "lit_truy_thu_chot", "cap_nhat_luc"
                ]].rename(columns={
                    "id": "Log ID", "thoi_gian": "Thời gian", "bien_so": "Biển số",
                    "tai_xe_chay": "Tài xế", "group_key": "Nhóm", "canh_bao": "Lỗi phát hiện",
                    "dau_vuot_dinh_muc": "Vượt ĐM (L)", "km_lech_fms": "Lệch FMS (km)",
                    "trang_thai_case": "Trạng thái", "nhom_ly_do": "Nhóm lý do",
                    "lit_truy_thu_chot": "Chốt truy thu (L)", "cap_nhat_luc": "Cập nhật"
                }).style.format({
                    "Vượt ĐM (L)": "{:+.1f}", "Lệch FMS (km)": "{:+,.0f}", "Chốt truy thu (L)": "{:.1f}"
                }, na_rep="-"),
                use_container_width=True,
                hide_index=True
            )

            st.divider()
            st.subheader("✍️ Cập nhật Giải trình & Phê duyệt Case")

            df_cases_sorted = df_cases.sort_values("id", ascending=False)
            case_options = df_cases_sorted.apply(
                lambda r: f"ID #{r['id']} | {r['thoi_gian']} | {r['bien_so']} | {r['tai_xe_chay']} | {r['trang_thai_case']}",
                axis=1
            ).tolist()
            case_ids = df_cases_sorted["id"].tolist()

            selected_idx = st.selectbox("Chọn Case cần nhập giải trình / phê duyệt:", range(len(case_options)), format_func=lambda i: case_options[i])
            sel_case_id = case_ids[selected_idx]
            row_c = df_cases[df_cases["id"] == sel_case_id].iloc[0]

            km_tt_str = f"{row_c['km_thuc_te']:,.0f} km" if pd.notna(row_c["km_thuc_te"]) else "-"
            km_lech_str = f"{row_c['km_lech_fms']:+,.0f} km" if pd.notna(row_c["km_lech_fms"]) else "-"
            dau_th_str = f"{row_c['dau_tieu_hao']:.1f} L" if pd.notna(row_c["dau_tieu_hao"]) else "-"
            dau_vuot_str = f"{row_c['dau_vuot_dinh_muc']:+.1f} L" if pd.notna(row_c["dau_vuot_dinh_muc"]) else "-"

            st.warning(
                f"**Chi tiết Log #{row_c['id']} — {row_c['canh_bao']}**\n\n"
                f"- **Xe & Nhóm:** `{row_c['bien_so']}` ({row_c['group_key']}) | **Tài xế:** `{row_c['tai_xe_chay']}`\n"
                f"- **KM thực tế:** `{km_tt_str}` vs **KM FMS:** `{row_c['km_fms']:,.0f} km` (Lệch `{km_lech_str}`)\n"
                f"- **Dầu tiêu hao:** `{dau_th_str}` | **ĐM nhóm:** `{row_c['dinh_muc_ap_dung']:.2f} L/100km` "
                f"| **Vượt ĐM:** `{dau_vuot_str}` | **Gợi ý truy thu:** `{row_c['goi_y_truy_thu_lit']:.1f} L`"
            )

            with st.form(f"explain_form_{sel_case_id}"):
                e1, e2, e3 = st.columns(3)
                cur_status = row_c["trang_thai_case"] if row_c["trang_thai_case"] in EXPLANATION_STATUSES else EXPLANATION_STATUSES[0]
                cur_reason = row_c["nhom_ly_do"] if pd.notna(row_c["nhom_ly_do"]) and row_c["nhom_ly_do"] in EXPLANATION_REASONS else EXPLANATION_REASONS[0]
                default_deduct = float(row_c["lit_truy_thu"]) if float(row_c["lit_truy_thu"]) > 0 else float(row_c["goi_y_truy_thu_lit"])

                with e1:
                    new_status = st.selectbox("Trạng thái phê duyệt", EXPLANATION_STATUSES, index=EXPLANATION_STATUSES.index(cur_status))
                with e2:
                    new_reason = st.selectbox("Nhóm lý do giải trình", EXPLANATION_REASONS, index=EXPLANATION_REASONS.index(cur_reason))
                with e3:
                    new_deduct = st.number_input("Số lít truy thu (khi chốt Từ chối)", min_value=0.0, value=default_deduct, step=0.5)

                txt_driver = st.text_area(
                    "Nội dung tài xế giải trình (bằng chứng Zalo, ảnh kẹt xe, biên bản dock...)",
                    value="" if pd.isna(row_c["noi_dung_tai_xe"]) else str(row_c["noi_dung_tai_xe"])
                )
                txt_ops = st.text_area(
                    "Kết luận của Điều phối / Ops Audit",
                    value="" if pd.isna(row_c["phan_hoi_ops"]) else str(row_c["phan_hoi_ops"])
                )

                if st.form_submit_button("💾 Lưu kết quả giải trình", type="primary", use_container_width=True):
                    final_lit = new_deduct if new_status == "❌ Từ chối - Chốt truy thu" else 0.0
                    upsert_explanation(sel_case_id, new_status, new_reason, txt_driver, txt_ops, final_lit)
                    st.success(f"Đã cập nhật Case #{sel_case_id} → {new_status}")
                    st.rerun()

# ==========================================
# TAB 4: VIEW XUẤT BẢNG KÊ CHO FINANCE
# ==========================================
with tab4:
    st.subheader("💰 Bảng Kê Đối Soát Nhiên Liệu & Khấu Trừ (Finance Settlement)")
    if df_eval.empty:
        st.info("Chưa có dữ liệu log.")
    else:
        df_fin = df_eval.copy()
        df_fin["ngay"] = pd.to_datetime(df_fin["thoi_gian"], errors="coerce").dt.date
        valid_dates = df_fin["ngay"].dropna()
        min_d = valid_dates.min() if not valid_dates.empty else datetime.now().date()
        max_d = valid_dates.max() if not valid_dates.empty else datetime.now().date()

        fc_d1, fc_d2, fc_d3 = st.columns(3)
        with fc_d1:
            start_date = st.date_input("Từ ngày", value=min_d)
        with fc_d2:
            end_date = st.date_input("Đến ngày", value=max_d)
        with fc_d3:
            override_price = st.checkbox("Áp dụng đồng giá dầu theo kỳ (bỏ qua giá hóa đơn)", value=False)

        df_fin = df_fin[(df_fin["ngay"] >= start_date) & (df_fin["ngay"] <= end_date)].copy()
        df_fin["don_gia_tinh"] = float(default_fuel_price) if override_price else df_fin["don_gia_dau"]
        df_fin["tien_pvoil"] = df_fin["lit_do_pvoil"] * df_fin["don_gia_tinh"]
        df_fin["tien_truy_thu"] = df_fin["lit_truy_thu_chot"] * df_fin["don_gia_tinh"]

        open_in_period = int(df_fin["trang_thai_case"].isin(["⏳ Chờ giải trình", "📩 Đã giải trình - Chờ duyệt"]).sum())
        if open_in_period > 0:
            st.warning(
                f"⚠️ Lưu ý trước khi chốt sổ Finance: Trong kỳ **{start_date} → {end_date}** còn **{open_in_period} case vi phạm** "
                f"chưa được duyệt dứt điểm ở tab Giải trình. Các case này hiện đang tính **0 VNĐ** truy thu."
            )

        tot_lit_pvoil = df_fin["lit_do_pvoil"].sum()
        tot_tien_pvoil = df_fin["tien_pvoil"].sum()
        tot_lit_deduct = df_fin["lit_truy_thu_chot"].sum()
        tot_tien_deduct = df_fin["tien_truy_thu"].sum()
        net_cost = tot_tien_pvoil - tot_tien_deduct

        fk1, fk2, fk3, fk4 = st.columns(4)
        fk1.metric("⛽ Tổng lít hóa đơn PVOil", f"{tot_lit_pvoil:,.1f} L")
        fk2.metric("🧾 Tổng thanh toán PVOil", f"{tot_tien_pvoil:,.0f} đ")
        fk3.metric("💸 Tổng khấu trừ Tài xế", f"{tot_tien_deduct:,.0f} đ", delta=f"{tot_lit_deduct:.1f} Lít", delta_color="inverse")
        fk4.metric("🏢 Chi phí dầu thuần (Net)", f"{net_cost:,.0f} đ")

        st.markdown("### 1. Bảng kê Tổng hợp theo Xe (Đối soát NCC PVOil)")
        df_fin_veh = df_fin.groupby(["bien_so", "loai_xe"], as_index=False).agg(
            so_luot_do=("lit_do_pvoil", lambda s: int((s > 0).sum())),
            tong_km_odo=("km_thuc_te", "sum"),
            tong_km_fms=("km_fms", "sum"),
            tong_lit_pvoil=("lit_do_pvoil", "sum"),
            tong_tien_pvoil=("tien_pvoil", "sum"),
            tong_lit_truy_thu=("lit_truy_thu_chot", "sum"),
            tong_tien_truy_thu=("tien_truy_thu", "sum"),
        )
        df_fin_veh["chi_phi_thuan"] = df_fin_veh["tong_tien_pvoil"] - df_fin_veh["tong_tien_truy_thu"]
        df_fin_veh["vnd_per_km_fms"] = df_fin_veh.apply(
            lambda r: r["chi_phi_thuan"] / r["tong_km_fms"] if r["tong_km_fms"] > 0 else 0, axis=1
        )
        df_fin_veh_show = df_fin_veh.rename(columns={
            "bien_so": "Biển số", "loai_xe": "Loại xe", "so_luot_do": "Số lần đổ",
            "tong_km_odo": "Tổng KM ODO", "tong_km_fms": "Tổng KM FMS",
            "tong_lit_pvoil": "Tổng Lít PVOil", "tong_tien_pvoil": "Tiền HĐ PVOil (VNĐ)",
            "tong_lit_truy_thu": "Lít Truy thu", "tong_tien_truy_thu": "Tiền Truy thu (VNĐ)",
            "chi_phi_thuan": "Chi phí thuần (VNĐ)", "vnd_per_km_fms": "Chi phí/KM FMS (VNĐ)"
        })
        st.dataframe(
            df_fin_veh_show.style.format({
                "Tổng KM ODO": "{:,.0f}", "Tổng KM FMS": "{:,.0f}",
                "Tổng Lít PVOil": "{:,.1f}", "Tiền HĐ PVOil (VNĐ)": "{:,.0f}",
                "Lít Truy thu": "{:,.1f}", "Tiền Truy thu (VNĐ)": "{:,.0f}",
                "Chi phí thuần (VNĐ)": "{:,.0f}", "Chi phí/KM FMS (VNĐ)": "{:,.0f}"
            }),
            use_container_width=True,
            hide_index=True
        )

        st.markdown("### 2. Bảng kê Khấu trừ Lương Tài xế (Chuyển HR / Payroll)")
        df_deduct_rows = df_fin[df_fin["trang_thai_case"] == "❌ Từ chối - Chốt truy thu"].copy()
        if df_deduct_rows.empty:
            st.info("Không có khoản khấu trừ tài xế nào được chốt trong kỳ này.")
            df_fin_drv_show = pd.DataFrame(columns=["Tài xế", "Số case vi phạm", "Tổng Lít truy thu", "Tổng Tiền khấu trừ (VNĐ)", "Chi tiết Log ID"])
        else:
            df_fin_drv = df_deduct_rows.groupby("tai_xe_chay", as_index=False).agg(
                so_case=("id", "count"),
                tong_lit_truy_thu=("lit_truy_thu_chot", "sum"),
                tong_tien_truy_thu=("tien_truy_thu", "sum"),
                danh_sach_log=("id", lambda s: ", ".join([f"#{x}" for x in s]))
            ).sort_values("tong_tien_truy_thu", ascending=False)
            df_fin_drv_show = df_fin_drv.rename(columns={
                "tai_xe_chay": "Tài xế", "so_case": "Số case vi phạm",
                "tong_lit_truy_thu": "Tổng Lít truy thu",
                "tong_tien_truy_thu": "Tổng Tiền khấu trừ (VNĐ)",
                "danh_sach_log": "Chi tiết Log ID"
            })
            st.dataframe(
                df_fin_drv_show.style.format({
                    "Tổng Lít truy thu": "{:,.1f}", "Tổng Tiền khấu trừ (VNĐ)": "{:,.0f}"
                }),
                use_container_width=True,
                hide_index=True
            )

        df_fin_detail = df_fin[[
            "id", "thoi_gian", "bien_so", "loai_xe", "group_key", "loai_log", "tai_xe_chay",
            "so_hoa_don", "thoi_gian_hoa_don", "lech_gio_hd_phut", "fms_trip_ids",
            "odo", "km_thuc_te", "km_fms", "km_lech_fms",
            "lit_do_pvoil", "don_gia_tinh", "tien_pvoil", "lit_con_adsun",
            "dau_tieu_hao", "dinh_muc_ap_dung", "l_100km_thuc_te", "dau_vuot_dinh_muc",
            "canh_bao", "trang_thai_case", "nhom_ly_do", "lit_truy_thu_chot", "tien_truy_thu", "ghi_chu"
        ]].rename(columns={
            "id": "Log ID", "thoi_gian": "Thời gian Log", "bien_so": "Biển số", "loai_xe": "Loại xe",
            "group_key": "Tập Nhóm", "loai_log": "Loại Log", "tai_xe_chay": "Tài xế",
            "so_hoa_don": "Số HĐ PVOil", "thoi_gian_hoa_don": "Giờ in HĐ", "lech_gio_hd_phut": "Lệch giờ HĐ (phút)",
            "fms_trip_ids": "Mã Trip FMS", "odo": "ODO", "km_thuc_te": "KM Thực tế", "km_fms": "KM FMS",
            "km_lech_fms": "Lệch KM", "lit_do_pvoil": "Lít Đổ PVOil", "don_gia_tinh": "Đơn giá (VNĐ)",
            "tien_pvoil": "Thành tiền PVOil (VNĐ)", "lit_con_adsun": "Cảm biến Adsun (L)",
            "dau_tieu_hao": "Tiêu hao (L)", "dinh_muc_ap_dung": "ĐM Nhóm (L/100km)",
            "l_100km_thuc_te": "Thực tế (L/100km)", "dau_vuot_dinh_muc": "Vượt ĐM (L)",
            "canh_bao": "Đánh giá hệ thống", "trang_thai_case": "Trạng thái giải trình",
            "nhom_ly_do": "Lý do giải trình", "lit_truy_thu_chot": "Lít Truy thu",
            "tien_truy_thu": "Tiền Truy thu (VNĐ)", "ghi_chu": "Ghi chú"
        })

        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            df_fin_veh_show.to_excel(writer, index=False, sheet_name="1_DoiSoat_PVOil_Xe")
            df_fin_drv_show.to_excel(writer, index=False, sheet_name="2_KhauTru_TaiXe")
            df_fin_detail.to_excel(writer, index=False, sheet_name="3_ChiTiet_ChungTu")

        st.download_button(
            label="📥 Xuất Bảng Kê Finance (Excel 3 Sheet .xlsx)",
            data=buffer.getvalue(),
            file_name=f"BangKe_Finance_NhienLieu_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True
        )

# ==========================================
# TAB 5: MA TRẬN ĐỊNH MỨC NHÓM & QUẢN LÝ DỮ LIỆU
# ==========================================
with tab5:
    col_n1, col_n2 = st.columns([2, 1])
    with col_n1:
        st.subheader("📐 Ma trận Định mức thiết kế theo Nhóm")
        st.dataframe(df_norms, use_container_width=True, hide_index=True)
    with col_n2:
        st.subheader("➕ Thêm / Cập nhật Định mức Nhóm")
        with st.form("norm_form"):
            n_type = st.selectbox("Loại xe", VEHICLE_TYPES)
            n_scope = st.selectbox("Khu vực", ROUTE_SCOPES)
            n_terrain = st.selectbox("Địa hình", TERRAINS)
            n_val = st.number_input("Định mức thiết kế (L/100km)", min_value=5.0, max_value=60.0, value=20.0, step=0.5)
            if st.form_submit_button("Lưu định mức nhóm"):
                upsert_norm_group(n_type, n_scope, n_terrain, n_val)
                st.success("Đã cập nhật định mức nhóm!")
                st.rerun()

    st.divider()
    col_m1, col_m2 = st.columns([3, 1])
    with col_m1:
        st.subheader("🗄️ Danh sách Log thô (Raw Database)")
        st.dataframe(df_raw_logs, use_container_width=True, hide_index=True)
    with col_m2:
        st.subheader("🗑️ Xóa Log nhập nhầm")
        if not df_raw_logs.empty:
            del_id = st.selectbox("Chọn Log ID cần xóa", df_raw_logs["id"].tolist())
            if st.button("Xóa Log đã chọn"):
                delete_log(del_id)
                st.success(f"Đã xóa Log ID #{del_id}")
                st.rerun()