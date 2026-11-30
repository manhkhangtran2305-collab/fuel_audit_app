import sqlite3

DB_FILE = "fuel_logs.db"

def make_group_key(loai_xe, khu_vuc, dia_hinh):
    return f"{loai_xe} | {khu_vuc} | {dia_hinh}"

def seed_pro_dataset():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    # Xóa bảng cũ để cập nhật schema mới sạch sẽ
    c.execute("DROP TABLE IF EXISTS explanations")
    c.execute("DROP TABLE IF EXISTS fuel_logs")
    c.execute("DROP TABLE IF EXISTS vehicles")
    c.execute("DROP TABLE IF EXISTS norm_groups")

    # Tạo lại 4 bảng chuẩn
    c.execute("""
        CREATE TABLE norm_groups (
            group_key TEXT PRIMARY KEY,
            loai_xe TEXT NOT NULL,
            khu_vuc TEXT NOT NULL,
            dia_hinh TEXT NOT NULL,
            dinh_muc_thiet_ke REAL NOT NULL
        )
    """)
    c.execute("""
        CREATE TABLE vehicles (
            bien_so TEXT PRIMARY KEY,
            loai_xe TEXT NOT NULL,
            khu_vuc_mac_dinh TEXT NOT NULL,
            dia_hinh_mac_dinh TEXT NOT NULL,
            dung_tich_binh REAL NOT NULL
        )
    """)
    c.execute("""
        CREATE TABLE fuel_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            thoi_gian TEXT NOT NULL,
            bien_so TEXT NOT NULL,
            loai_log TEXT NOT NULL,
            tai_xe_chay TEXT NOT NULL,
            tai_xe_nhan TEXT,
            khu_vuc TEXT NOT NULL,
            dia_hinh TEXT NOT NULL,
            odo REAL NOT NULL,
            lit_do_pvoil REAL NOT NULL,
            lit_con_adsun REAL NOT NULL,
            km_fms REAL NOT NULL,
            don_gia_dau REAL NOT NULL DEFAULT 20500,
            ghi_chu TEXT
        )
    """)
    c.execute("""
        CREATE TABLE explanations (
            log_id INTEGER PRIMARY KEY,
            trang_thai TEXT NOT NULL,
            nhom_ly_do TEXT,
            noi_dung_tai_xe TEXT,
            phan_hoi_ops TEXT,
            lit_truy_thu REAL NOT NULL DEFAULT 0.0,
            cap_nhat_luc TEXT
        )
    """)

    # 1. Ma trận Định mức thiết kế ban đầu (L/100km)
    norms = [
        ("VAN", "Intra-City", "Đồng bằng", 10.5),
        ("Xe tải 2T", "Intra-City", "Đồng bằng", 12.5),
        ("Xe tải 5T", "Intra-Region", "Đồng bằng", 16.0),
        ("Xe tải 8T", "Intra-Region", "Đồng bằng", 21.0),
        ("Xe tải 8T", "Cross-Region", "Miền núi / Đèo dốc", 26.0),
        ("Xe tải 15T", "Cross-Region", "Hỗn hợp", 28.5),
    ]
    c.executemany(
        "INSERT INTO norm_groups VALUES (?, ?, ?, ?, ?)",
        [(make_group_key(t, s, d), t, s, d, v) for t, s, d, v in norms]
    )

    # 2. Danh mục 7 xe (nhiều xe chung nhóm để thấy Peer-Group Median hoạt động)
    vehicles = [
        ("51C-888.01", "Xe tải 8T", "Cross-Region", "Miền núi / Đèo dốc", 220.0),
        ("51C-888.09", "Xe tải 8T", "Cross-Region", "Miền núi / Đèo dốc", 220.0),
        ("51C-779.15", "Xe tải 5T", "Intra-Region", "Đồng bằng", 150.0),
        ("51C-779.22", "Xe tải 5T", "Intra-Region", "Đồng bằng", 150.0),
        ("51D-666.02", "Xe tải 2T", "Intra-City", "Đồng bằng", 80.0),
        ("51D-666.18", "Xe tải 2T", "Intra-City", "Đồng bằng", 80.0),
        ("50H-456.78", "Xe tải 15T", "Cross-Region", "Hỗn hợp", 300.0),
    ]
    c.executemany("INSERT INTO vehicles VALUES (?, ?, ?, ?, ?)", vehicles)

    # 3. Log mẫu (Mode mặc định: Adsun chốt TRƯỚC khi đổ)
    # (thoi_gian, bien_so, loai_log, tai_xe_chay, tai_xe_nhan, khu_vuc, dia_hinh, odo, lit_do_pvoil, lit_con_adsun, km_fms, don_gia_dau, ghi_chu)
    logs = [
        # === NHÓM 1: Xe tải 8T | Cross-Region | Miền núi / Đèo dốc (ĐM thiết kế 26L, Thực tế nhóm ~26.5L) ===
        ("2026-11-10 05:30", "51C-888.01", "Đổ dầu", "Nguyễn Văn Hùng", "", "Cross-Region", "Miền núi / Đèo dốc", 120000, 160, 40, 0, 20400, "HĐ #PV1001 - Tuyến HCM - Bảo Lộc - Đà Lạt"),
        ("2026-11-12 19:00", "51C-888.01", "Bàn giao xe", "Nguyễn Văn Hùng", "Trần Minh Tuấn", "Cross-Region", "Miền núi / Đèo dốc", 120550, 0, 54, 545, 20400, "Leo đèo Bảo Lộc ~26.5L/100km (Chuẩn nhóm đèo)"),
        ("2026-11-14 06:00", "51C-888.01", "Đổ dầu", "Trần Minh Tuấn", "", "Cross-Region", "Miền núi / Đèo dốc", 120710, 170, 12, 158, 20500, "HĐ #PV1024 - Đổ cây PVOil Đồng Nai"),
        ("2026-11-16 20:30", "51C-888.01", "Bàn giao xe", "Trần Minh Tuấn", "Lê Quốc Bảo", "Cross-Region", "Miền núi / Đèo dốc", 121210, 0, 10, 495, 20500, "Hụt nặng ~34.4L/100km -> NGHI HÚT DẦU"),
        ("2026-11-18 06:00", "51C-888.01", "Đổ dầu", "Lê Quốc Bảo", "", "Cross-Region", "Miền núi / Đèo dốc", 121215, 165, 8.5, 5, 20600, "HĐ #PV1048 - Đưa xe ra cây dầu gần bãi"),
        ("2026-11-20 21:00", "51C-888.01", "Bàn giao xe", "Lê Quốc Bảo", "Nguyễn Văn Hùng", "Cross-Region", "Miền núi / Đèo dốc", 121715, 0, 41, 496, 20600, "Chạy chuẩn ~26.5L/100km"),
        # Xe 8T cùng nhóm (để đóng góp mẫu vào trung vị nhóm Miền núi)
        ("2026-11-11 06:00", "51C-888.09", "Đổ dầu", "Đặng Văn Khoa", "", "Cross-Region", "Miền núi / Đèo dốc", 95000, 170, 30, 0, 20400, "HĐ #PV1009 - Tuyến Tây Nguyên"),
        ("2026-11-14 18:00", "51C-888.09", "Bàn giao xe", "Đặng Văn Khoa", "Nguyễn Văn Hùng", "Cross-Region", "Miền núi / Đèo dốc", 95600, 0, 40, 592, 20400, "26.7L/100km - Chuẩn đèo dốc"),
        ("2026-11-17 07:00", "51C-888.09", "Đổ dầu", "Nguyễn Văn Hùng", "", "Cross-Region", "Miền núi / Đèo dốc", 95720, 160, 8, 118, 20500, "HĐ #PV1041"),
        ("2026-11-20 19:00", "51C-888.09", "Bàn giao xe", "Nguyễn Văn Hùng", "Đặng Văn Khoa", "Cross-Region", "Miền núi / Đèo dốc", 96270, 0, 22, 544, 20500, "26.5L/100km - Rất đều"),
        # Chặng điều động đột xuất xuống Intra-Region Đồng bằng (override nhóm ngay trên log!)
        ("2026-11-23 19:00", "51C-888.09", "Đổ dầu", "Đặng Văn Khoa", "", "Intra-Region", "Đồng bằng", 96350, 120, 5, 78, 20600, "Chạy đồng bằng 80km hết 17L (~21.2L/100km)"),

        # === NHÓM 2: Xe tải 5T | Intra-Region | Đồng bằng (ĐM thiết kế 16L, Thực tế nhóm ~15.8L) ===
        ("2026-11-11 07:00", "51C-779.15", "Đổ dầu", "Phạm Hoàng Nam", "", "Intra-Region", "Đồng bằng", 85000, 100, 25, 0, 20400, "HĐ #PV1011"),
        ("2026-11-13 18:30", "51C-779.15", "Bàn giao xe", "Phạm Hoàng Nam", "Võ Tấn Phát", "Intra-Region", "Đồng bằng", 85400, 0, 62, 395, 20400, "15.75L/100km - Bình Dương/Long An"),
        ("2026-11-15 07:00", "51C-779.15", "Đổ dầu", "Võ Tấn Phát", "", "Intra-Region", "Đồng bằng", 85720, 95, 11, 240, 20500, "HĐ #PV1033 - Dầu ổn nhưng dôi +80km ngoài FMS"),
        ("2026-11-18 19:00", "51C-779.15", "Bàn giao xe", "Võ Tấn Phát", "Phạm Hoàng Nam", "Intra-Region", "Đồng bằng", 86120, 0, 42, 396, 20500, "16.0L/100km - Bình thường"),
        ("2026-11-21 18:00", "51C-779.15", "Đổ dầu", "Phạm Hoàng Nam", "", "Intra-Region", "Đồng bằng", 86320, 105, 10.5, 198, 20600, "HĐ #PV1072 - 15.75L/100km"),
        # Xe 5T thứ 2 chung nhóm
        ("2026-11-12 06:30", "51C-779.22", "Đổ dầu", "Võ Tấn Phát", "", "Intra-Region", "Đồng bằng", 64000, 100, 20, 0, 20400, "HĐ #PV1015"),
        ("2026-11-15 19:30", "51C-779.22", "Bàn giao xe", "Võ Tấn Phát", "Phạm Hoàng Nam", "Intra-Region", "Đồng bằng", 64450, 0, 49, 445, 20500, "15.8L/100km"),
        ("2026-11-19 18:00", "51C-779.22", "Đổ dầu", "Phạm Hoàng Nam", "", "Intra-Region", "Đồng bằng", 64680, 110, 6, 226, 20600, "HĐ #PV1060 - Nổ máy lạnh chờ dock -> 18.7L/100km (+18%)"),

        # === NHÓM 3: Xe tải 2T | Intra-City | Đồng bằng (ĐM thiết kế 12.5L, Thực tế nhóm nội thành ~13.2L) ===
        ("2026-11-12 06:00", "51D-666.02", "Đổ dầu", "Huỳnh Gia Huy", "", "Intra-City", "Đồng bằng", 52000, 55, 15, 0, 20400, "HĐ #PV1017"),
        ("2026-11-14 19:00", "51D-666.02", "Bàn giao xe", "Huỳnh Gia Huy", "Bùi Đức Tài", "Intra-City", "Đồng bằng", 52300, 0, 30.5, 292, 20400, "Nội thành HCM kẹt xe ~13.2L/100km"),
        ("2026-11-16 18:00", "51D-666.02", "Đổ dầu", "Bùi Đức Tài", "", "Intra-City", "Đồng bằng", 52460, 60, 9.5, 156, 20500, "HĐ #PV1038 - 13.1L/100km"),
        ("2026-11-18 20:00", "51D-666.02", "Bàn giao xe", "Bùi Đức Tài", "Huỳnh Gia Huy", "Intra-City", "Đồng bằng", 52720, 0, 25, 252, 20500, "17.1L/100km -> Chạy ẩu +30% so với nhóm nội thành"),
        ("2026-11-20 17:30", "51D-666.02", "Bàn giao xe", "Huỳnh Gia Huy", "Bùi Đức Tài", "Intra-City", "Đồng bằng", 52770, 0, 18.5, 0, 20600, "Đi đăng kiểm + thay nhớt không có trip FMS (50km)"),
        # Xe 2T thứ 2 chung nhóm
        ("2026-11-13 07:00", "51D-666.18", "Đổ dầu", "Huỳnh Gia Huy", "", "Intra-City", "Đồng bằng", 31000, 55, 12, 0, 20400, "HĐ #PV1021"),
        ("2026-11-16 19:00", "51D-666.18", "Bàn giao xe", "Huỳnh Gia Huy", "Bùi Đức Tài", "Intra-City", "Đồng bằng", 31320, 0, 24.5, 314, 20500, "13.3L/100km - Mặt bằng nội thành"),
        ("2026-11-19 18:30", "51D-666.18", "Đổ dầu", "Bùi Đức Tài", "", "Intra-City", "Đồng bằng", 31430, 58, 10, 108, 20600, "HĐ #PV1064 - 13.2L/100km"),

        # === NHÓM 4: Xe tải 15T | Cross-Region | Hỗn hợp (ĐM thiết kế 28.5L) ===
        ("2026-11-13 05:00", "50H-456.78", "Đổ dầu", "Ngô Thành Long", "", "Cross-Region", "Hỗn hợp", 210000, 230, 45, 0, 20400, "HĐ #PV1022 - Tuyến HCM - Nha Trang"),
        ("2026-11-16 21:00", "50H-456.78", "Bàn giao xe", "Ngô Thành Long", "Trần Minh Tuấn", "Cross-Region", "Hỗn hợp", 210680, 0, 82, 672, 20500, "28.4L/100km - Chuẩn tuyến Bắc Nam"),
        ("2026-11-18 06:00", "50H-456.78", "Đổ dầu", "Trần Minh Tuấn", "", "Cross-Region", "Hỗn hợp", 210880, 240, 25, 198, 20500, "HĐ #PV1051 - Đổ QL1A"),
        ("2026-11-21 22:00", "50H-456.78", "Bàn giao xe", "Trần Minh Tuấn", "Ngô Thành Long", "Cross-Region", "Hỗn hợp", 211480, 0, 35, 592, 20600, "Mất 230L cho 600km (38.3L/100km) -> KHỐNG HÓA ĐƠN / HÚT ~59L"),
        ("2026-11-24 19:00", "50H-456.78", "Đổ dầu", "Ngô Thành Long", "", "Cross-Region", "Hỗn hợp", 211560, 210, 12, 79, 20600, "HĐ #PV1095 - 28.7L/100km"),
    ]

    c.executemany("""
        INSERT INTO fuel_logs (
            thoi_gian, bien_so, loai_log, tai_xe_chay, tai_xe_nhan,
            khu_vuc, dia_hinh, odo, lit_do_pvoil, lit_con_adsun, km_fms, don_gia_dau, ghi_chu
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, logs)

    # 4. Nạp sẵn một số Case Giải trình để test ngay View Giải trình & View Finance
    # Lấy ID chính xác của các dòng vi phạm vừa insert
    def find_log_id(plate, ts):
        row = c.execute("SELECT id FROM fuel_logs WHERE bien_so=? AND thoi_gian=?", (plate, ts)).fetchone()
        return row[0] if row else None

    explanations_seed = [
        # Case 1: Trần Minh Tuấn hút dầu xe 8T ngày 16/11 -> Từ chối, chốt truy thu 39.5L
        (
            find_log_id("51C-888.01", "2026-11-16 20:30"),
            "❌ Từ chối - Chốt truy thu",
            "Tài xế thừa nhận vi phạm / Không giải trình được",
            "Báo kẹt xe đèo nhưng check GPS Adsun dừng bãi hoang 45 phút lúc 2h sáng, mức dầu tụt thẳng đứng 40L.",
            "Đã lập biên bản đối chất cùng quản lý đội xe. Chốt truy thu 39.5L dầu trừ lương kỳ T11.",
            39.5,
            "2026-11-18 10:15"
        ),
        # Case 2: Võ Tấn Phát chạy việc riêng +80km ngày 15/11 -> Từ chối, chốt truy thu 12.6L
        (
            find_log_id("51C-779.15", "2026-11-15 07:00"),
            "❌ Từ chối - Chốt truy thu",
            "Tài xế thừa nhận vi phạm / Không giải trình được",
            "Tài xế tự ý đánh xe tải về nhà riêng ở Long An chở đồ gia đình ngoài giờ.",
            "Check lộ trình GPS khớp vi phạm. Chốt truy thu tiền dầu cho 80km chạy việc riêng (12.6L).",
            12.6,
            "2026-11-17 14:20"
        ),
        # Case 3: Huỳnh Gia Huy đi đăng kiểm 50km không có trip FMS -> Chấp nhận hợp lệ
        (
            find_log_id("51D-666.02", "2026-11-20 17:30"),
            "✅ Chấp nhận (Hợp lệ)",
            "Đi bảo dưỡng / Đăng kiểm (Không có trip FMS)",
            "Đã gửi phiếu thu trạm đăng kiểm và biên bản bảo dưỡng 50.000km lên group Zalo đội xe.",
            "Đã xác nhận với bộ phận Bảo trì, duyệt hợp lệ không truy thu.",
            0.0,
            "2026-11-21 09:00"
        ),
        # Case 4: Phạm Hoàng Nam hao dầu xe 5T ngày 19/11 -> Đã giải trình, đang chờ Ops duyệt
        (
            find_log_id("51C-779.22", "2026-11-19 18:00"),
            "📩 Đã giải trình - Chờ duyệt",
            "Nổ máy lạnh chờ dock quá giờ",
            "Kẹt dock nhập hàng tại Hub Bình Dương hơn 4 tiếng giữa trưa nên phải nổ máy bật lạnh trên cabin.",
            "",
            0.0,
            "2026-11-20 16:40"
        ),
        # Case 5: Bùi Đức Tài (18/11) & Trần Minh Tuấn xe 15T (21/11) cố tình để trống -> Tự hiện 'Chờ giải trình'
    ]

    for item in explanations_seed:
        if item[0] is not None:
            c.execute("INSERT INTO explanations VALUES (?, ?, ?, ?, ?, ?, ?)", item)

    conn.commit()
    conn.close()
    print(f"✅ Đã nạp thành công {len(norms)} nhóm định mức, {len(vehicles)} xe, {len(logs)} log và {len(explanations_seed)} case giải trình vào {DB_FILE}!")

if __name__ == "__main__":
    seed_pro_dataset()