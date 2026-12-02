---
description: Thực hiện một task theo đúng quy trình (dev → review → QA)
---
> `<mgmt>` = thư mục quản lý của dự án (mặc định `management/`, cấu hình ở `.agent-ops.toml` mục `[paths]`).
Thực hiện task $ARGUMENTS theo đúng quy trình trong `<mgmt>/README.md`:

0. Đi theo làn ghi ở `lane:` của task (L1/L2/L3, quy tắc làn ở `<mgmt>/README.md`); chưa có `lane:` thì `agent-ops:pm` chọn rồi ghi vào. L3 bỏ qua bước thiết kế, review `effort: "medium"`, QA chỉ kiểm AC liên quan.
1. `agent-ops:pm` kiểm tra task đạt Definition of Ready. Không đạt → dừng, báo tôi thiếu gì.
2. Giao subtask cho agent (một agent chỉ nhận **chuỗi subtask liên tiếp khi chúng sửa chung file** (D-257, sửa D-256 điểm 4): brief giao chuỗi S0x→S0y, mỗi subtask một commit và một lần `task_step.py`; subtask sửa file khác nhau thì spawn agent mới; ngữ cảnh lên ~120K thì commit, ghi tiến trình, trả về; review và QA ở cấp task) được ghi ở `assignee` (model mặc định `sonnet`). Nhóm subtask có `plan: opus` đi **hai lượt** (một kế hoạch opus chung cho cả nhóm): (a) cùng agent, `model: opus`, brief mở bằng `Chế độ: lập kế hoạch` → viết mục "Kế hoạch" trong file subtask; (b) agent mới, `model: sonnet`, code theo kế hoạch. Brief theo skill `agent-ops:task-management` § Giao việc. Sau mỗi subtask kiểm tra đã ghi tiến trình + commit.
3. Giao `agent-ops:code-reviewer` (hoặc reviewer ghi trong task). Changes requested → quay lại dev (tối đa 2 vòng, quá thì dừng và báo tôi).
4. Giao `agent-ops:qa` nghiệm thu theo AC, lưu bằng chứng.
5. `agent-ops:pm` chạy `python3 "${CLAUDE_PLUGIN_ROOT}/tools/dod_report.py" <task>`, kiểm Definition of Done từ báo cáo đó (chỉ mở tài liệu khi báo cáo thiếu), cập nhật trạng thái rồi chạy `python3 "${CLAUDE_PLUGIN_ROOT}/tools/build_board.py"`.
6. Báo tôi kết quả ngắn gọn và mọi điểm cần tôi quyết định.
