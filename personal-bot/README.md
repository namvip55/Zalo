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
  vào lịch sử hội thoại và tự tạm dừng AI cho người đó trong `AI_HUMAN_HANDOVER_MIN` phút (mặc định 10).
- **Lệnh điều khiển nhanh ngay trên Zalo**:
  - **Trong `Cloud của tôi` (`My Documents`)** — điều khiển toàn cục từ điện thoại/máy khác (lưu bền vào SQLite kể cả khi restart VPS):
    - `/bot on` (hoặc `/bot bat`, `/ai on`) — bật bot tự động trả lời toàn cục.
    - `/bot off` (hoặc `/bot tat`, `/ai off`) — tắt bot toàn cục.
    - `/bot resume` (hoặc `/bot now`) — bật lại ngay & gỡ hết chờ handover 10 phút / tắt riêng.
    - `/bot status` (hoặc `/bot`) — xem trạng thái, số handover chờ, lượt trả lời hôm nay, số sticker.
    - `/bot help` — hiện bảng lệnh nhanh.
  - **Trong từng đoạn chat với người khác**:
    - Bạn (chủ tài khoản) gõ `/ai off` → tắt AI vĩnh viễn cho người đó.
    - Bạn gõ `/ai on` → bật lại AI cho người đó.
    - Người nhắn gõ `/reset` hoặc `/clear` → làm mới ngữ cảnh trò chuyện (nếu `AI_ALLOW_USER_RESET=1`).
- **Phím tắt ngay trong terminal Windows đang chạy bot**:
  - **`R`**: kích hoạt lại AI **ngay lập tức** (xóa mọi thời gian chờ handover / tắt thủ công).
  - **`P`**: tạm dừng / bật lại AI toàn cục.
  - **`S`**: xem nhanh trạng thái (handover đang chờ, tắt thủ công, số lượt đã trả lời hôm nay).
- **Gửi kèm sticker Zalo yêu thích**:
  - Khi bot đang chạy, bạn thả các sticker hay dùng vào **Cloud của tôi (`My Documents`)** trên Zalo → bot tự bắt `(id, catId, type)` lưu vào `personal-bot/stickers.json`.
  - Xem / đặt tên gợi nhớ (không cần restart bot):
    - `start-windows.bat stickers list`
    - `start-windows.bat stickers rename 1 cuoi "cười vui, trêu nhẹ"`
    - `start-windows.bat stickers remove 1`
  - Chỉnh tỷ lệ gửi kèm qua `AI_STICKER_CHANCE` (mặc định `0.5`) hoặc tắt bằng `AI_STICKERS_ENABLED=0`.
- **Trải nghiệm tự nhiên**: gom tin liên tiếp (`AI_DEBOUNCE_MS`), đánh dấu đã xem (`markAsRead`),
  gửi trạng thái đang soạn (`setTyping`), delay tự nhiên + jitter, reply kèm quote tin gốc (tự fallback gửi thường).
- **An toàn PM2**: khi `AI_REPLY_ENABLED=0` hoặc chưa điền cookies/IMEI, tiến trình đứng chờ sạch sẽ
  thay vì crash-loop.

## Phân loại 3 tầng (Khách NeVPS vs Bạn bè/Gia đình) & RAG NeVPS

Bot tự nhận diện ngữ cảnh người nhắn để **bật RAG NeVPS cho khách mua VPS** và **giữ giọng trò chuyện tự nhiên (tắt RAG) cho bạn bè/người nhà**:

- **3 tầng định tuyến (`app/nevps_rag.py` + `app/ai_router.py`):** `customer` (khách NeVPS, có BM25 RAG + giá live, tắt sticker), `personal` (**mặc định** cho bạn bè/gia đình và mọi tin chưa nhắc tới VPS — nhập vai "thằng đệ trung thành của anh Nam", tự lễ phép với người lớn/tếu táo với bạn bè, dùng nhiều sticker / lặp 2 sticker giống nhau / đôi khi chỉ gửi sticker).
- **Nhận thức giờ Hà Nội (GMT+7) & trạng thái tay:** Bot tự gắn ngữ cảnh giờ Hà Nội cố định `UTC+7` (không phụ thuộc timezone VPS; đêm `23:30–07:30` báo anh Nam đang ngủ, trưa `11:30–13:30` nghỉ trưa...) để nhắc thi thoảng tự nhiên. Chủ máy gõ trong **`Cloud của tôi` (`My Documents`)**:
  - `/status <việc đang làm>` — đặt trạng thái ưu tiên (vd `/status đang đi cafe`).
  - `/status auto` — quay lại đoán theo lịch giờ Hà Nội GMT+7.
- **Lệnh chủ tài khoản ngay trong đoạn chat 1-1:**
  - `/mode vps` (hoặc `/mode khach`, `/mode customer`) — khóa là khách NeVPS (bật RAG).
  - `/mode ban` (hoặc `/mode personal`, `/mode family`, `/mode gd`) — khóa là bạn bè/người nhà (tắt RAG).
  - `/mode auto` — trả về tự nhận diện (mặc định `personal`, hỏi VPS tự bật RAG).
- **Biến `.env` chính:** `AI_TEMPERATURE=0.85`, `AI_MAX_STICKERS_PER_REPLY=3`, `AI_RAG_ENABLED=1`, `AI_RAG_KNOWLEDGE_PATH=./knowledge/nevps_kb.md`, `AI_RAG_CATALOG_URL=https://nevps.cloud/api/catalog`, `AI_RAG_CATALOG_TTL_SEC=600`, `AI_RAG_TOP_K=3`, `AI_AUTO_MODE_TTL_DAYS=7`, `AI_PERSONAL_USER_IDS`.
- **Hạ tầng live & đồng bộ:** Đang chạy live trên VPS Linux **`#36083`** (`vps-621-6nwhdrtx`) bằng PM2 `zalo-personal-ai`. Khi `../Đại lý VPS- vps1k.net/src/lib/rag/knowledge-base.ts` đổi chính sách/tính năng, cập nhật lại `knowledge/nevps_kb.md` (xem thêm `../Đại lý VPS- vps1k.net/docs/13-HE-SINH-THAI-VA-LIEN-KET-DU-AN.md`).

## Triển khai trên máy tính cá nhân (Windows / macOS / Linux)

Không cần VPS hay PM2 — bạn có thể chạy trực tiếp trên máy tính cá nhân:

### Windows (1-click chạy thẳng & quản lý qua terminal)

1. **Chạy ngay (1-click)**: nhấp đúp [start-windows.bat](start-windows.bat) — tự tạo `.venv`, cài thư viện lần đầu và **chạy bot trực tiếp**.
2. **Menu quản lý nhanh**: nhấp đúp [manage-windows.bat](manage-windows.bat) (hoặc chạy `start-windows.bat menu`).
3. **Thao tác trực tiếp trong terminal** (trong thư mục `personal-bot`):

```bat
start-windows.bat groq          # mở quản lý nhiều API key Groq (thêm / xóa / test tất cả)
start-windows.bat groq add k1 k2
start-windows.bat groq test
start-windows.bat ai-test "Xin chào, trả lời ngắn gọn 1 câu"
start-windows.bat check-session
start-windows.bat import-nvault
start-windows.bat test
```

> **Lưu cookie có cần đăng nhập lại không?** Không — cookie và IMEI đã lưu trong `personal-bot/cookies.json` + `.env` sẽ được tái dùng ở mọi lần mở sau. Bạn chỉ cần nhập lại khi cookie hết hạn phía Zalo, bạn đổi mật khẩu, hoặc chủ động đăng xuất phiên Zalo Web.

> Lưu ý: Nếu chạy độc lập trên máy tính cá nhân (không dùng `bot/`), bạn có thể đổi `SQLITE_DB_PATH=./data/personal-bot.db` trong `personal-bot/.env`.

**Tự chạy nền khi mở máy (tuỳ chọn, không cần quyền Admin):**

```powershell
# Cài tự khởi động (ghi log vào personal-bot\logs\personal-bot.log)
powershell -ExecutionPolicy Bypass -File scripts\autostart-windows.ps1

# Gỡ tự khởi động
powershell -ExecutionPolicy Bypass -File scripts\autostart-windows.ps1 -Uninstall
```

### macOS / Linux

```bash
cd personal-bot
chmod +x start-local.sh
./start-local.sh ai-test "Xin chào, trả lời ngắn gọn 1 câu"
./start-local.sh check-session
./start-local.sh start
```

## Đóng gói 1 file đẩy lên VPS (dùng luôn, không cần sửa gì)

Từ Windows PowerShell (trong thư mục gốc dự án):

```powershell
powershell -ExecutionPolicy Bypass -File personal-bot\scripts\pack-vps-bundle.ps1
```

Script tạo **2 bản đóng gói** gồm đầy đủ mã nguồn, installer tự động, cùng bản sao `.env`, `cookies.json`, `stickers.json` (tự chuẩn hóa đường dẫn tương đối `./data/personal-bot.db`, `./cookies.json`, `./stickers.json` chỉ trong bản đóng gói — **không sửa `.env` máy cá nhân** và không kèm `.venv`/`__pycache__`):

- **Windows VPS (`.zip`)**: `dist/personal-bot-windows-vps.zip`
- **Linux VPS (`.tar.gz`)**: `dist/personal-bot-vps-ready.tar.gz`

> **Cảnh báo bảo mật**: Cả 2 file có chứa API key và cookies Zalo cá nhân — **tuyệt đối không** upload công khai, gửi qua nhóm chat, hoặc commit vào Git.

### Windows VPS (1-click qua RDP)

1. Copy file `dist\personal-bot-windows-vps.zip` vào màn hình VPS qua RDP.
2. Chuột phải → **Extract All...** (giải nén ra thư mục `personal-bot`).
3. Nhấp đúp **`deploy-windows-vps.bat`** — tự cài Python 3.12 (nếu thiếu), tạo `.venv`, cài `requirements.txt`, chạy unit tests và đăng ký Windows Scheduled Task **`ZaloPersonalAI`** chạy 24/7 (tự chạy lại khi reboot VPS, không giới hạn 72h).

### Linux VPS (2 lệnh)

```bash
# Từ máy cá nhân
scp dist/personal-bot-vps-ready.tar.gz root@<IP_VPS>:~/

# Trên VPS (tự cài python3/venv/pip + ca-certificates, tạo .venv, cài requirements.txt, chạy test và bật dịch vụ 24/7)
tar -xzf personal-bot-vps-ready.tar.gz && cd personal-bot && bash scripts/deploy-vps.sh
```

Script `deploy-vps.sh` tự chọn **systemd** (thêm `--systemd` để ép dùng systemd) hoặc **PM2** (`ecosystem.config.cjs`), fallback `nohup` nếu VPS tối giản. Khi VPS đã chạy, nhớ **đóng bot local** trên máy tính (và tab Zalo Web trùng phiên) để tránh xung đột WebSocket (`cmd=3000`).

## Cài đặt nhanh (thủ công / VPS dùng chung `bot/`)

```bash
cd personal-bot
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

## Cấu hình `.env`

1. **Lấy IMEI và Cookies tài khoản cá nhân**:
   - **Cách 1 (Multi-Account Vault `.nvault`)**: trên tiện ích Multi-Account Vault → tab **Sao lưu .nvault** → đặt mật khẩu và bấm **Xuất Vault (.nvault)** (lưu về `Downloads`), sau đó chạy:
     ```bat
     start-windows.bat import-nvault
     ```
     (hoặc `./start-local.sh import-nvault` trên macOS/Linux). Bot tự giải mã file `.nvault` mới nhất trong `Downloads`, lấy profile `zalo.me`, trích xuất cookies + `z_uuid` (IMEI) vào `cookies.json` và tự cập nhật `personal-bot/.env`.
   - **Cách 2 (thủ công / F12 / extension)**: đăng nhập https://chat.zalo.me rồi điền `PERSONAL_ZALO_IMEI` và `PERSONAL_ZALO_COOKIES` (hoặc `PERSONAL_ZALO_COOKIES_PATH`). Hỗ trợ dict JSON, array cookies Chrome/EditThisCookie, chuỗi header `k=v; k2=v2`, hoặc file `session.json` kiểu `zca-js`.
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
