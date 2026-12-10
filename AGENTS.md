# AGENTS.md - VN_TS_ONLINE (BẢN VIỆT HÓA TS ONLINE)

> Kế thừa toàn bộ quy chuẩn chung tại [`../AGENTS.md`](file:///d:/BOT_TS/AGENTS.md). File này chỉ bổ sung ràng buộc riêng cho `VN_TS_Online/`.

1. **Bảo vệ khóa ký ứng dụng**: Tuyệt đối không đọc, in ra log/chat, sao chép hay commit nội dung `keystore/*` cùng mật khẩu keystore/alias.
2. **Thư mục sinh ra khi build**: Không sửa tay `build/`, `dist/`; chỉ sửa nguồn ở `java/`, `scripts/`, `games.json`.
3. **Nội dung tới người chơi**: Mọi chữ hiển thị/bài viết cho người chơi theo skill [`gamer-friendly-copywriting`](file:///d:/BOT_TS/.agents/skills/gamer-friendly-copywriting/SKILL.md).
