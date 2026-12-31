# AGENTS.md — `Bot-Member-Zalo`

Repo gồm 2 dịch vụ Zalo tách biệt hoàn toàn session và 1 dashboard web:
- **`personal-bot/`** — Python (`Its-VrxxDev/zlapi`) tự động trả lời DM 1-1 trên tài khoản Zalo cá nhân bằng chuỗi AI miễn phí có fallback, phân loại 3 tầng (`customer` / `personal` / `neutral`), BM25 RAG cục bộ (`knowledge/nevps_kb.md`, `app/nevps_rag.py`) và kéo giá/tồn kho live từ `https://nevps.cloud/api/catalog`. **Đang chạy live trên VPS NeVPS `#36083`** (PM2 `zalo-personal-ai`).
- **`bot/`** & **`web/`** — Worker Node.js (`zca-js`, co-admin quản lý group + cleanup duyệt Telegram) và dashboard Next.js. **Chưa deploy trên VPS `#36083`.**

## Liên kết hệ sinh thái NeVPS
- **Bản đồ 6 repo liên kết:** `../Đại lý VPS- vps1k.net/docs/13-HE-SINH-THAI-VA-LIEN-KET-DU-AN.md`
- **Nguồn tri thức NeVPS:** Khi `../Đại lý VPS- vps1k.net/src/lib/rag/knowledge-base.ts` đổi giá, chính sách hoặc tính năng, cần cập nhật lại `personal-bot/knowledge/nevps_kb.md` và chạy `python -m unittest discover -s tests` trong `personal-bot/`.
- **Liên kết `.nvault` với Extension:** `personal-bot` (`import-nvault`) giải mã trực tiếp file sao lưu `.nvault` xuất từ `multi-account-vault` trong `../template-extension-chorme/`.

## Quy tắc an toàn bắt buộc
1. Không commit `.env`, `cookies.json`, `stickers.json`, `bot/data/`, SQLite DB hoặc file đóng gói `dist/*vps*` chứa API key/cookie cá nhân.
2. Trên VPS `#36083`, `zalo-personal-ai` chạy chung với `nevps-customer-agent-runner.service` (systemd — `../nevps-customer-agent/`) và PM2 `fb-bot`/`fb-tunnel` (`../facebook-auto-reply/`). Chỉ restart đúng tiến trình `zalo-personal-ai`.
3. Khi test/chạy trên VPS, đóng bản local và tab Zalo Web trùng phiên để tránh xung đột WebSocket (`cmd=3000`).
