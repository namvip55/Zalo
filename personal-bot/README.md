# Personal Zalo AI Auto-Reply (`zlapi`)

Dịch vụ Python riêng dùng thư viện [`Its-VrxxDev/zlapi`](https://github.com/Its-VrxxDev/zlapi)
(đã tích hợp sẵn tại `personal-bot/zlapi/`) để **tự động trả lời tin nhắn riêng (DM 1-1)**
trên **tài khoản Zalo cá nhân** bằng chuỗi **API AI miễn phí có tự động fallback**.

> Tách biệt hoàn toàn khỏi `bot/` (tài khoản phụ co-admin quản lý group), nên không
> bị xung đột session hay WebSocket giữa 2 tài khoản. Cả 2 cùng dùng chung SQLite
> `bot/data/bot.db` (WAL mode) và cùng được quản lý bởi PM2 (`bot/ecosystem.config.cjs`).

> **Lưu ý an toàn**: `zlapi` là API Zalo không chính thức. Tài khoản cá nhân có thể
> bị giới hạn nếu spam. Nên bật `AI_REPLY_DRY_RUN=1` hoặc giới hạn `AI_ALLOW_USER_IDS`
> khi thử nghiệm lần đầu.

## Tính năng chính

- **Đa nguồn AI miễn phí + Fallback tự động**:
  `Gemini (Google AI Studio Free)` → `Groq Free` → `OpenRouter (:free)` → `Custom OpenAI-compatible`.
  Tự tạm nghỉ (circuit breaker) khi nguồn gặp `429` (60s), `401/403` (300s), `5xx`/timeout (30s).
- **Chỉ trả lời DM 1-1 (`ThreadType.USER`)** — không bao giờ trả lời trong group.
- **Chống vòng lặp 3 lớp + dedupe**: chặn `uidFrom == "0"`, `author_id == own_uid`,
  tin tự gửi cho chính mình, tin cũ trước lúc khởi động, và dedupe bền vững trong SQLite.
- **Human Handover**: khi **bạn tự nhắn trả lời** bằng điện thoại/PC, bot ghi nhận nội dung
  vào lịch sử hội thoại và tự tạm dừng AI cho người đó trong `AI_HUMAN_HANDOVER_MIN` phút (mặc định 30).
- **Lệnh điều khiển nhanh ngay trên Zalo**:
  - Bạn (chủ tài khoản) gõ `/ai off` trong đoạn chat → tắt AI vĩnh viễn cho người đó.
  - Bạn gõ `/ai on` → bật lại AI cho người đó.
  - Người nhắn gõ `/reset` hoặc `/clear` → làm mới ngữ cảnh trò chuyện (nếu `AI_ALLOW_USER_RESET=1`).
- **Trải nghiệm tự nhiên**: gom tin liên tiếp (`AI_DEBOUNCE_MS`), đánh dấu đã xem (`markAsRead`),
  gửi trạng thái đang soạn (`setTyping`), delay tự nhiên + jitter, reply kèm quote tin gốc (tự fallback gửi thường).
- **An toàn PM2**: khi `AI_REPLY_ENABLED=0` hoặc chưa điền cookies/IMEI, tiến trình đứng chờ sạch sẽ
  thay vì crash-loop.

## Cài đặt nhanh

```bash
cd personal-bot
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

## Cấu hình `.env`

1. **Lấy IMEI và Cookies tài khoản cá nhân**:
   - Đăng nhập https://chat.zalo.me trên trình duyệt và dùng extension xuất IMEI/Cookies.
   - Điền `PERSONAL_ZALO_IMEI` và `PERSONAL_ZALO_COOKIES` (hoặc `PERSONAL_ZALO_COOKIES_PATH`).
   - Hỗ trợ mọi định dạng: dict JSON, array cookies Chrome/EditThisCookie, chuỗi header `k=v; k2=v2`,
     hoặc file `session.json` kiểu `zca-js`.
2. **Điền ít nhất 1 API key AI miễn phí**:
   - Google Gemini (AI Studio): https://aistudio.google.com/apikey → `GEMINI_API_KEY`
   - Groq Cloud: https://console.groq.com/keys → `GROQ_API_KEY`
   - OpenRouter (`openrouter/free`): https://openrouter.ai/keys → `OPENROUTER_API_KEY`
   - Custom OpenAI-compatible (Cerebras, Mistral, Ollama...): `CUSTOM_AI_BASE_URL` + `CUSTOM_AI_MODEL`

## Các lệnh

```bash
# 1. Test AI API + fallback (không cần đăng nhập Zalo)
python run.py ai-test "Xin chào, trả lời ngắn gọn trong 1 câu"

# 2. Kiểm tra cookies & IMEI tài khoản cá nhân
python run.py check-session

# 3. Chạy bot tự động trả lời DM 1-1
python run.py start

# 4. Chạy unit tests
python -m unittest discover -s tests -v
```

Khi sẵn sàng chạy thật: đặt `AI_REPLY_ENABLED=1` (nên thử `AI_REPLY_DRY_RUN=1` trước),
sau đó khởi động qua PM2:

```bash
cd ../bot
pm2 startOrReload ecosystem.config.cjs
pm2 logs zalo-personal-ai
```
