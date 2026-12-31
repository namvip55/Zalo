# Kho Tri Thức NeVPS Cho Bot Zalo (Văn phong ngắn gọn, không markdown)

## Chọn gói VPS theo nhu cầu (Treo game 2D Java, Chrome, Bot)
- Treo game 2D/Java nhẹ (NRO, Ninja School, Avatar, Hiệp Sĩ Online): dùng file .jar trên MicroEmulator hoặc AngelChipEmulator (cài sẵn trên Windows, ~35-60MB RAM/tab, không cần cài KEmulator). Nên dùng Java JRE 8 32-bit, giới hạn 10-15 FPS và bật Pagefile 3GB.
- Gói 512MB RAM Windows chạy tối đa 1 tab rất nhẹ; gói 1GB RAM Windows chạy ổn 1-2 tab (chọn Ubuntu Minimal sẽ nhẹ hơn, treo được 3-4 tab). Gói 2GB-4GB RAM chạy mượt 4-8 tab 24/7.
- Treo game 24/7 trên Windows tuyệt đối KHÔNG bấm dấu X để thoát Remote Desktop (sẽ đóng băng màn hình), hãy thu nhỏ cửa sổ hoặc dùng lệnh chuyển về Console.
- Chạy trình duyệt Chrome và Extension: 512MB không đủ, 1GB chỉ 1 tab cực nhẹ, 2GB chạy ổn 2-3 tab, 4GB+ chạy mượt 4-8 tab.
- Chạy bot Telegram, Discord, Python, Node.js không giao diện: chọn Ubuntu Linux 512MB-1GB là tiết kiệm nhất (nếu có Puppeteer/Playwright nên từ 2GB RAM).
- Chạy server game nhỏ hoặc web/database: chọn Ubuntu Minimal từ 2GB RAM trở lên (có thể dùng sslh để ghép SSH và cổng game trên 1 cổng NAT).

## Tác vụ không hỗ trợ và quy định sử dụng (chống mua nhầm)
- Các gói VPS IP NAT thường KHÔNG hỗ trợ giả lập Android nặng (LDPlayer, BlueStacks, NoxPlayer, MEmu nhiều tab), game 3D nặng, render video hay đào coin vì thiếu GPU rời. Chỉ các gói VPS có GPU mới hỗ trợ rê chuột/giả lập mượt.
- Tuyệt đối cấm DDoS/DoS, quét port, brute-force, phát tán mã độc, đào tiền ảo hoặc gửi spam hàng loạt. Vi phạm sẽ bị tạm ngưng hoặc chấm dứt ngay để bảo vệ dải IP dùng chung.
- VPS IP NAT dùng dải IP dùng chung nội địa (Viettel, VNPT, FPT), không mở port tự do chạy web public. Nếu game hoặc dịch vụ chặn IP NAT dùng chung, khách vui lòng chuẩn bị Proxy riêng.
- Hệ thống không có Auto-Backup nên khách hàng chủ động sao lưu dữ liệu quan trọng trước khi hết hạn.

## Bảng giá VPS tham khảo và báo có hàng
- Giá chính thức và tồn kho mới nhất luôn xem tại https://nevps.cloud/ (hệ thống tự cập nhật theo thời gian thực khi API catalog sẵn sàng).
- Các gói phổ biến tham khảo: 512MB RAM (~1.100đ/ngày, 16.800đ/tháng), 1-1 IP NAT (~1.200đ/ngày, 24.000đ/tháng), 2-2 IP NAT (~2.400đ/ngày, 42.000đ/tháng), 4-4 IP NAT (~6.000đ/ngày, 78.000đ/tháng), 4-8 IP NAT (~8.400đ/ngày, 114.000đ/tháng), 8-8 IP NAT (~10.800đ/ngày, 180.000đ/tháng), GPU 0.5G (~8.400đ/ngày, 118.800đ/tháng), GPU 1G (~15.600đ/ngày, 237.600đ/tháng).
- Với gói tạm hết hàng, khách có thể bấm nút "Nhận mail khi có hàng" ngay tại bảng giá trang chủ để nhận email tự động khi có hàng lại (thường có VPS mới lúc 9h sáng).

## Bước bắt buộc cho máy mới: kích hoạt mạng CHANGE IP 3.0
- Thứ tự chuẩn cho VPS mới tạo hoặc vừa cài lại OS là Bước 1 Kết nối vào VPS -> Bước 2 Kích hoạt IP và lấy mạng Internet lần đầu.
- VPS Windows mới mặc định chưa có Internet: sau khi đăng nhập Desktop, bấm đúp icon CHANGE IP 3.0 (hoặc ChangeINFO) bên trái Desktop để cấp IP và mở mạng.
- VPS Linux (Ubuntu/Debian IP NAT) mới tạo: làm Bước 2 trước khi SSH bằng cách vào https://nevps.cloud/vps -> Console ngoài -> noVNC Console -> đăng nhập root và gõ changip (hoặc /usr/local/bin/changeip).
- CHANGE IP 3.0 có 51 IP (5 IP đầu không giới hạn). Nếu đã đổi hết 51 IP mà game/web vẫn chặn thì khách nên chuẩn bị Proxy riêng.
- Desktop VPS Windows có cài sẵn: CHANGE IP 3.0, ChangeINFO, MicroEmulator (CHIP), AngelChipEmulator, Google Chrome, UniKey42RC, Sizer, AutoClicker và Macro Recorder.

## Cách kết nối Windows VPS và NeVPS Launcher
- Lấy đầy đủ IP:Port, User (Administrator) và Password tại https://nevps.cloud/vps (không nhập IP nội bộ 10.50.x.x).
- Trên máy tính Windows: khuyên dùng app miễn phí NeVPS Launcher (tải ở /vps hoặc /guides), đăng nhập tài khoản nevps.cloud là kết nối RDP/SSH 1-click không cần gõ mật khẩu, hoặc bấm "Copy nhanh cho Launcher" (chuỗi ip:port:user:pass).
- Kết nối thủ công trên Windows: nhấn Win+R -> gõ mstsc -> nhập remote.io.vn:<Port> -> nhập Administrator và mật khẩu -> chọn Yes nếu hỏi chứng chỉ.
- Trên điện thoại Android: tải Windows App (tên cũ Microsoft Remote Desktop) từ CH Play -> Add PC -> nhập PC name là adr.io.vn:<Port> (lấy ở /vps), User Administrator và mật khẩu.
- Trên iPhone/iPad (iOS) và macOS: cài Windows App từ App Store -> Add PC với remote.io.vn:<Port>. Khi vào VPS, chạm biểu tượng 4 ô vuông -> chọn bàn tay để chuyển sang chế độ cảm ứng.

## Kết nối Linux Ubuntu VPS (SSH) và xử lý Ubuntu mất mạng
- Kết nối SSH bằng PowerShell/Terminal/Termius: ssh root@remote.io.vn -p <Port>. Nhập mật khẩu root lấy ở https://nevps.cloud/vps (khi gõ mật khẩu SSH không hiện ký tự là bình thường).
- Khi Ubuntu mất mạng hoặc SSH timeout (nhất là máy mới hoặc vừa cài lại OS): vào https://nevps.cloud/vps -> chọn VPS -> Console ngoài -> noVNC Console -> đăng nhập root -> gõ changip rồi Enter, sau đó thử SSH lại.
- Lưu ý bảo mật: chỉ nhập mật khẩu trong cửa sổ noVNC Console hoặc SSH, KHÔNG gửi mật khẩu VPS công khai vào chat.
- Nếu khách đã thử chạy changip mà vẫn không kết nối được thì xin hostname/email tài khoản và báo anh Nam kiểm tra trực tiếp.

## Upload file game hoặc ZIP từ điện thoại lên VPS tại /vps
- Ngay tại thẻ từng VPS trên https://nevps.cloud/vps có nút Upload file / ZIP để đẩy file lẻ (.jar, .exe, .apk...) hoặc file nén .zip lên VPS.
- Giới hạn web: tối đa 80MB/file, tối đa 3 file đang lưu mỗi tài khoản, tự động xóa vĩnh viễn sau 1 giờ.
- Sau khi upload xong, hệ thống tạo link rút gọn dạng nevps.cloud/dl/<MÃ> (mở trình duyệt trên VPS tải thẳng về Downloads) kèm nút Copy lệnh tải và tự giải nén ZIP về Desktop\NeVPS-Files.
- Kho file web tách riêng với file upload qua AI MCP (file MCP không chiếm quota 3 file web và tự xóa ngay sau khi cài xong).

## Quy tắc mật khẩu khi tạo VPS mới và điều khiển nguồn
- Khi tự đặt mật khẩu lúc thuê VPS mới: dài từ 8 đến 64 ký tự, gồm chữ thường (a-z), ít nhất 1 chữ IN HOA (A-Z) và 1 ký tự đặc biệt hợp lệ (@ # ! * _ - .), không có khoảng trắng hoặc ký tự nguy hiểm (" ' ; | & \ $ < >). Hoặc để trống để hệ thống tự sinh mật khẩu chuẩn.
- Hostname khi tạo VPS chỉ dùng 2-63 ký tự gồm chữ cái không dấu, số và dấu gạch ngang (-), không có dấu chấm.
- Trên https://nevps.cloud/vps có sẵn nút Bật máy (Start), Khởi động lại (Reboot), Tắt máy (Stop), Tắt an toàn (Shutdown) và nút mở trang quản lý ngoài (đổi mật khẩu, cài lại/đổi OS, VNC Console, xem RAM, nhận cảnh báo Online qua Telegram).
- Nếu vừa đổi mật khẩu hoặc cài lại OS ở trang quản lý ngoài, bấm "Cập nhật trạng thái" ở /vps để đồng bộ ngay (tự đồng bộ mỗi 15 phút).

## Nạp tiền VietQR tự động (SePay và PayOS)
- Vào https://nevps.cloud/wallet để nạp tiền tự động, có thể để Tự động hoặc chọn thủ công cổng PayOS hoặc SePay (cổng hết lượt trong tháng sẽ tự khóa).
- Quét mã VietQR đúng số tài khoản và GIỮ NGUYÊN nội dung chuyển khoản hệ thống cấp. Hóa đơn chưa thanh toán tự động hủy sau 15 phút.
- Chuyển khoản nhanh thường tự cộng vào Ví sau 10-30 giây kèm email biên lai đối soát.
- Nếu đã chuyển khoản quá 5 phút mà Ví chưa cộng tiền, xin khách email tài khoản NeVPS và ảnh biên lai chuyển khoản để anh Nam đối soát cộng tay.

## Chính sách gói dùng thử, gói tháng và gia hạn
- Các gói dùng thử ngắn ngày (1d, 3d, 7d) KHÔNG hỗ trợ gia hạn nối tiếp và hết hạn đúng 09:00 sáng (GMT+7) sau số ngày tương ứng. Muốn dùng lâu dài thì thuê gói theo tháng (monthly).
- Gói tháng hỗ trợ gia hạn trực tiếp tại https://nevps.cloud/vps (trừ tiền từ Ví) và tự gửi email biên lai ghi rõ hạn mới.
- VPS gói tháng đang Suspended (tạm ngưng do mới quá hạn) khi gia hạn thành công sẽ tự mở khóa. Nếu đã Terminated (bị xóa hẳn do quá hạn lâu) thì không thể gia hạn hay khôi phục lại.

## Xử lý khi VPS Windows bị lag hoặc đầy RAM
- Mở Task Manager (Ctrl + Shift + Esc) để xem tiến trình nào ăn nhiều RAM/CPU (thường do mở nhiều tab Chrome, rò rỉ bộ nhớ hoặc Windows Update nền).
- Tắt bớt tab không dùng, khởi động lại trình duyệt, hoặc bấm nút Reboot trên https://nevps.cloud/vps.
- Nếu treo game Java nên dùng Java 8 32-bit, giảm còn 10-15 FPS và bật Pagefile 3GB. Nếu RAM thường xuyên đầy 90-100% thì nên nâng cấp lên gói RAM cao hơn.

## AI MCP tự động cài game và tool tại /customer-agent
- Mục AI MCP tại https://nevps.cloud/customer-agent cho phép kết nối Antigravity, Claude Code hoặc Codex thẳng vào VPS Windows Server 2012-2022 và Ubuntu/Linux.
- Mã kết nối nevps_ct_... dùng lâu dài (không tự hết hạn), cài 1 lần dùng mãi đến khi tự bấm Khóa mã; hệ thống chỉ lưu bản băm nên mã gốc chỉ hiện 1 lần khi tạo.
- Có 14 công cụ và 27 playbook 1-click: khám bệnh RAM/Disk/mạng/proxy/VLAN, tối ưu Pagefile/Swap, dọn ổ đĩa, sửa mạng changip, cài Chrome/Docker/PM2/bot Python-Node 22/Minecraft Paper, deploy và rollback hàng loạt, bật/tắt nguồn VPS đều qua duyệt 2 bước an toàn.
- Có 2 chế độ duyệt: duyệt ngay trong chat AI (mặc định) hoặc bắt buộc duyệt trên web /customer-agent. Tốc độ phản hồi nhanh nhờ Adaptive Polling 2s/5s (Linux) và 2s/10s (Windows).
- Upload qua AI MCP: tối đa 20MB trực tiếp, 20-80MB bằng script upload-large trong project mẫu nevps-workspace.zip, trên 80MB tải thẳng từ link ngoài trên VPS. Nếu vừa cài lại OS Linux bị đổi dấu vân tay SSH, bấm "Đặt lại khóa SSH" tại /customer-agent.

## Kho Chrome Extension đồng giá 10.000đ tại /extensions
- NeVPS có kho tiện ích Chrome Manifest V3 tại https://nevps.cloud/extensions (thanh toán bằng số dư Ví, tự cấp License Key và tải file .zip), hỗ trợ tự bấm "Đổi thiết bị / Cấp Key mới" ngay trên web.
- Các công cụ nổi bật: SSH-to-Proxy Bridge (biến VPS Linux thành SOCKS5 cục bộ 127.0.0.1 ngay trên Chrome, đồng bộ VPS 1-click), Multi-Account Vault (quản lý nhiều tài khoản, xuất/nhập .nvault mã hóa), AI Context Relay.
- Cách cài: giải nén file .zip -> mở chrome://extensions -> bật Developer mode -> bấm Load unpacked chọn thư mục vừa giải nén -> dán License Key để kích hoạt.

## Kênh hỗ trợ trực tiếp và chuyển anh Nam kiểm tra
- Trên web https://nevps.cloud/ luôn có nút Hỗ trợ (Hỗ trợ riêng 1-1 gửi thẳng Discord Admin và Chat chung cộng đồng) cùng nút Trợ lý AI ở góc dưới phải.
- Nhóm Zalo hỗ trợ NeVPS: https://zalo.me/g/xevoi0fslxmgu8r4okhk
- Admin hỗ trợ trực tiếp: Nguyễn Thành Nam - Zalo/Hotline 0898352160.
- Khi khách mất hoàn toàn quyền truy cập RDP/SSH, đã nạp tiền quá 5 phút chưa cộng, báo lỗi hệ thống hoặc cần đối soát/bù trừ đơn hàng: hỏi xin email tài khoản NeVPS (hoặc hostname/mã đơn) và hẹn anh Nam sẽ trực tiếp kiểm tra xử lý sớm nhất.
