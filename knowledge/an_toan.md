# Hướng dẫn an toàn SentinelIoT

## ro_gas
Nghi rò gas: không bật/tắt công tắc điện hoặc thiết bị điện, không dùng lửa hay bật lửa. Nếu còn an toàn, mở cửa để thông thoáng rồi rời khu vực nguy hiểm. Liên hệ BQL từ nơi an toàn bên ngoài. Hướng dẫn tham khảo này không xác nhận có rò gas và không thay thế lực lượng chuyên trách.

## chay_khoi
Khi phát hiện cháy hoặc khói nguy hiểm, báo động và rời khu vực theo lối thoát hiểm còn an toàn, dùng cầu thang bộ, không dùng thang máy. Gọi 114 khi ở nơi an toàn; nếu bị kẹt, báo vị trí chính xác cho lực lượng cứu hộ. Không tự quay lại khu vực nguy hiểm.

## ngap_nuoc
Khi sàn ngập nước, tránh xa ổ cắm và thiết bị điện đang cắm. Báo kỹ thuật BQL. Không tự đi vào vùng ngập khi chưa được bảo đảm an toàn điện. Chỉ nâng đồ đạc lên cao nếu việc đó an toàn.

## muc_canh_bao
Mức nguy hiểm của SentinelIoT do luật T1/T2/T3 quyết định: mỗi cảm biến có hai nhãn mức 0–4 sau khi xét cửa sổ T3, điểm s = T1 + T2/2; ánh xạ [0,1)=An toàn, [1,2)=Thấp, [2,3)=Trung bình, [3,4)=Cao, ≥4=Khẩn cấp. Rò gas và ngập dùng điểm gas/nước; cháy dùng căn bậc hai của s nhiệt × s khói. Thiếu đúng một đầu nhiệt/khói và không giữ được mức thì điểm cháy = s còn lại + 2; thiếu cả hai thì điểm cháy = 0 nhưng không xác nhận An toàn. Mức vị trí là mức cao nhất của ba loại sau khi gộp, không phải max hai nhãn T1/T2 hay max bốn mức cảm biến. Độ dốc 60 giây chỉ để tham khảo; Isolation Forest chỉ bổ sung độ lạ, không tự thay đổi mức. Mức Cao cần BQL phê duyệt hành động; mức vị trí Khẩn cấp tự chạy các lệnh được luật cho phép theo loại sự cố. LLM chỉ giải thích và đề xuất, không có quyền tự điều khiển thiết bị. Chi tiết: [logic cảm biến](../../docs/detection_architecture.md#31-ba-đại-lượng-t1-t2-t3).
