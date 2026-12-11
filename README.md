# eb-trading-news

**Đề tài:** Triển khai ứng dụng Python lên AWS Elastic Beanstalk
Đồ án cuối kỳ môn Điện toán đám mây - Ro Cham Nguyen Y Khoa - 22110003

## Mô tả
Web app viết bằng Flask để cập nhật tin tức về hợp đồng tương lai chỉ số (ES, NQ), chỉ số biến động (VIX)
và một số mã cổ phiếu (AAPL, NVDA, TSLA). Dữ liệu tin tức và ghi chú lưu trong Amazon RDS MySQL.
Ứng dụng chạy trên môi trường Elastic Beanstalk có cân bằng tải và tự mở rộng.

## Sơ đồ kiến trúc
![Sơ đồ kiến trúc](docs/so-do-kien-truc.png)

Luồng request: người dùng → Internet Gateway → Application Load Balancer (public subnet, 2 AZ) → EC2 t3.micro chạy Flask trong Auto Scaling group (min 1, max 3) → Amazon RDS MySQL trong private subnet qua cổng 3306. Code được đóng gói lên S3 (application version) rồi Elastic Beanstalk triển khai xuống các EC2. EC2 lấy tin từ RSS các trang tin tài chính.

## Cấu trúc hiện tại (Tuần 1)
```
application.py        # Khung Flask, biến WSGI tên "application" (Beanstalk tìm mặc định)
requirements.txt      # Thư viện Python
.ebextensions/
  01-environment.config   # Load balanced, ALB, t3.micro, Auto Scaling 1-3 instance, LabRole
docs/so-do-kien-truc.png  # Sơ đồ kiến trúc (draw.io)
```

## Kế hoạch
- **Tuần 1:** nghiên cứu dịch vụ, thiết kế kiến trúc, vẽ sơ đồ, thiết lập nền tảng, gắn thẻ tài nguyên.
- **Tuần 2:** triển khai tính năng cốt lõi trên AWS (tin tức, ghi chú, kết nối RDS, deploy Beanstalk).

Tags tài nguyên: `Project = eb-trading-news`, `Owner = RoChamNguyenYKhoa`.
