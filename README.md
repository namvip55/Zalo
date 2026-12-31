# Bot Member Zalo

Bot tự vận hành cho Zalo group/community: thu thập tương tác, lưu tin nhắn text,
xếp hạng thành viên ít hoạt động và thực hiện cleanup sau khi admin duyệt qua
Telegram.

> Dự án dùng `zca-js`, một API Zalo không chính thức. Tài khoản có thể bị giới
> hạn hoặc khóa. Chỉ nên dùng tài khoản phụ có quyền co-admin, tự đánh giá rủi ro
> và tuân thủ điều khoản của Zalo.

## Tính năng

- Đăng nhập Zalo bằng QR ngay trên dashboard.
- Listener 24/7 cho message, reaction và sự kiện thành viên.
- Lưu text message, gồm cả self-message; không lưu ảnh, audio hay file.
- Đồng bộ lượt vote từ poll khi Zalo cho phép đọc voter.
- Giai đoạn warmup trước khi cleanup để tránh đánh giá thiếu dữ liệu.
- Loại trừ owner, admin, VIP và các trường hợp được bảo vệ.
- Gửi danh sách cleanup qua Telegram để Duyệt/Hủy.
- Dashboard xem thành viên, tương tác, lịch sử, tin nhắn và cấu hình.
- PM2 và cron setup tự động cho VPS.

## Kiến trúc

```text
Bot-Member-Zalo/
├── bot/           TypeScript worker, SQLite, Zalo listener (zca-js, co-admin), Telegram, cron
├── personal-bot/  Python worker (Its-VrxxDev/zlapi, tài khoản cá nhân) tự động trả lời DM bằng AI miễn phí
└── web/           Next.js dashboard, đọc chung dữ liệu trong bot/data
```

Xem hướng dẫn cấu hình và chạy bot trả lời DM tự động trên **VPS hoặc máy tính cá nhân** (`start-windows.bat` / `start-local.sh`) tại [personal-bot/README.md](personal-bot/README.md).

Bot và web cần chạy trên cùng máy hoặc dùng chung persistent volume.

## Yêu cầu

- Node.js 20 trở lên
- npm
- PM2 cho production
- Tài khoản Zalo phụ đang là co-admin của group
- Telegram bot và chat ID nếu dùng cleanup approval

## Chạy local

```bash
git clone <repository-url>
cd Bot-Member-Zalo/bot
cp .env.example .env
npm install

cd ../web
npm install
npm run dev
```

Chạy bot ở terminal khác:

```bash
cd bot
npm start
```

Mở `http://localhost:3000/login`, bấm **Bắt đầu đăng nhập** và quét QR.

## Deploy VPS

Clone nguyên repository, giữ cả `bot/` và `web/`:

```bash
git clone <repository-url>
cd Bot-Member-Zalo/bot
npm run setup-vps
```

Sau đó:

1. Mở dashboard `/login` và đăng nhập Zalo.
2. Chạy `npm run list-groups` một lần để lấy `GROUP_ID`.
3. Điền `bot/.env`.
4. Chạy lại `npm run setup-vps`.
5. Chạy `pm2 startup` một lần nếu VPS chưa cấu hình PM2 startup.

Dashboard chạy ở `WEB_PORT` (mặc định `5831` trong `.env.example`; để trống = `3000`).
Đổi sang port trống khác trong `bot/.env` nếu cần, và sửa cấu hình Nginx proxy cho khớp.

Checklist đầy đủ: [bot/VPS_SETUP.md](bot/VPS_SETUP.md).
Cách hoạt động của từng luồng (kèm ASCII diagram): [DOCUMENTATION.md](DOCUMENTATION.md).

## An toàn

- Giữ `DRY_RUN=1` trong lần chạy thử đầu tiên.
- Chỉ xoá sau khi duyệt đúng tin nhắn Telegram. Quá hạn mặc định 48 giờ thì huỷ.
- Khi nâng cấp VPS, cài lại lịch bằng `npm run install-cron` trong `bot/` để bỏ cấu hình ép chạy thật. Kế hoạch cũ thiếu mã tin nhắn sẽ bị huỷ, cần lập và duyệt lại.
- Không public dashboard trực tiếp; đặt sau HTTPS và authentication/VPN.
- Không commit `.env`, `bot/data/`, session, SQLite database hoặc log.
- Backup định kỳ `bot/.env` và `bot/data/`.

Trước khi public fork hoặc báo lỗi bảo mật, xem [SECURITY.md](SECURITY.md).

## Kiểm tra

```bash
cd bot && npm run typecheck && npm test
cd ../web && npm run typecheck && npm run build
cd ../personal-bot && python -m unittest discover -s tests
```

## Tài liệu

- [Bot commands và nghiệp vụ](bot/README.md)
- [VPS setup](bot/VPS_SETUP.md)
- [Web dashboard](web/README.md)
- [AGENTS.md — Hướng dẫn liên kết hệ sinh thái](AGENTS.md)

## Liên kết hệ sinh thái NeVPS

- Bản đồ 6 repo liên kết: `../Đại lý VPS- vps1k.net/docs/13-HE-SINH-THAI-VA-LIEN-KET-DU-AN.md`
- Trên VPS Linux **`#36083`** (`vps-621-6nwhdrtx`), chỉ **`personal-bot/`** đang chạy thật (PM2 `zalo-personal-ai`, dùng chung với `nevps-customer-agent-runner.service` và `fb-bot`/`fb-tunnel`); `bot/` và `web/` chưa triển khai lên máy này.
- `personal-bot` dùng tri thức `personal-bot/knowledge/nevps_kb.md` + API live `https://nevps.cloud/api/catalog`, và hỗ trợ nhập cookies/IMEI từ file `.nvault` của extension `multi-account-vault` (`../template-extension-chorme/`).

## License

[MIT](LICENSE)
