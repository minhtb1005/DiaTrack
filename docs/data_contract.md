# Hợp đồng dữ liệu — DiaTrack

> Nguồn hiện hành: `src/shared/config.py`, `src/shared/corpus_provenance.json`, `src/shared/corpus_provenance.py`, `scripts/build_verified_corpus_index.py` và `deployment/README.md`.

> Đọc xong tài liệu này, bạn có thể phân biệt corpus lưu trên đĩa với corpus đang phục vụ, giải thích cổng provenance và kiểm tra index trước khi chạy API.

## 1. Phạm vi dữ liệu

DiaTrack chỉ phục vụ đái tháo đường týp 2. Dữ liệu tăng huyết áp, hô hấp hoặc tâm thần còn trong repo là dữ liệu legacy/thử nghiệm; chúng không tự mở rộng phạm vi sản phẩm. `docs/project_requirements.json#scope_rules` là nguồn quyết định phạm vi và câu từ chối.

Các DB auth, vitals, tracing và monitoring nằm trong `metadata/`. Không dùng DB/index sản phẩm cho test có ghi; fixture phải trỏ tới bản sao hoặc thư mục thử cô lập.

## 2. Corpus lưu trên đĩa và corpus đang phục vụ

`data/raw/pdfs/` có thể chứa nhiều tài liệu hơn index serving. Việc file tồn tại trên đĩa không có nghĩa tài liệu được phép retrieval hoặc gửi ra provider.

Index serving hiện hành lấy từ `NVIDIA_PDF_DB_DIR`, mặc định là `embeddings/pdf_db_nvidia_verified_20261102`. Manifest hiện duyệt bốn binary cho external send:

| Source ID | Vai trò |
|---|---|
| `who_classification_diabetes_2019` | Phân loại đái tháo đường của WHO |
| `who_hearts_d_diabetes_2020` | Quản lý đái tháo đường trong HEARTS-D |
| `who_pen_2020_ncd` | Can thiệp NCD tuyến ban đầu; chỉ dùng phần phù hợp phạm vi |
| `byt_qd3319_hd_chandoan_dtd_type2_2017` | Hướng dẫn đái tháo đường týp 2 của Bộ Y tế |

ADA 2024 và BYT QĐ5481 có binary đã đối chiếu trong manifest nhưng `approved_for_external_send=false`; chúng là ứng viên cho index tiếp theo, chưa thuộc active index. QĐ3192 và tài liệu các bệnh khác không dùng để trả lời như nguồn DiaTrack.

GHO là tool aggregate riêng (`data/processed/gho_stats.db`), không phải PDF chunk. Hash và quyền gửi của tool cũng được khai báo trong manifest.

## 3. Embedding và kho vector

Runtime chat chỉ hỗ trợ NVIDIA. Embedding mặc định dùng `nvidia/nemotron-3-embed-1b`, 2048 chiều; local `all-MiniLM-L6-v2`, 384 chiều chỉ là lựa chọn cấu hình cục bộ. Query phải dùng đúng model/dimension đã tạo index; không trộn vector store giữa provider hoặc model.

Strategy phục vụ mặc định là `hybrid_section_semantic`. Index verified được build vào thư mục version mới và script từ chối ghi đè thư mục không rỗng.

Các thư mục `pdf_db`/`pdf_db_openai` và số row 11.428 trong tài liệu/benchmark cũ là artifact lịch sử, không phải hợp đồng serving hiện hành.

## 4. Kiểm tra nguồn gốc và dữ liệu riêng tư

Mỗi chunk verified mang ít nhất `source_id`, `source_sha256`, `page_numbers`, `content_sha256`, `chunking_strategy` và `provenance_version`. Sidecar `verified_manifest.json` liệt kê hash nội dung theo nguồn/trang.

API kiểm tra lúc startup:

1. `NVIDIA_PDF_DB_DIR` và strategy resolve đúng bên trong thư mục index.
2. Hash sidecar khớp manifest.
3. Source binary còn khớp SHA-256 và được duyệt.
4. Mọi Chroma row khớp bộ `(source_id, page_numbers, content_sha256)` trong sidecar.

Ngay trước chat sync/stream, context lại được kiểm provenance; payload đi qua privacy gate trước SDK NVIDIA. Memory riêng theo owner là nguồn private có chủ đích nhưng vẫn phải qua redaction.

## 5. Tạo index và đưa tài liệu vào sử dụng

Guideline monitor tải bản mới vào `data/raw/staging/<source>/<version>/`, kiểm PDF/dedup rồi tạo review. Chỉ bản được role phù hợp duyệt mới được promote vào corpus.

Promotion vào corpus không tự biến tài liệu thành source serving. Muốn thay index:

1. Cập nhật manifest với binary/hash/quyền gửi đã được xác minh.
2. Chạy `scripts/build_verified_corpus_index.py --output <thư-mục-version-mới>`; không dùng active directory.
3. Audit source, chunk, sidecar và benchmark retrieval/scope.
4. Chỉ đổi `NVIDIA_PDF_DB_DIR` sau khi các cổng đạt; giữ index cũ để rollback.

Không chạy build live chỉ để sửa tài liệu. Script gọi NVIDIA embeddings và có thể gửi nội dung corpus đã duyệt ra provider.

## 6. Kiểm chứng nhanh trên Windows

```powershell
.\.venv\Scripts\python.exe -c "from src.shared.config import NVIDIA_PDF_DB_DIR, DEFAULT_CHUNK_STRATEGY, NVIDIA_EMBEDDING_MODEL; print(NVIDIA_PDF_DB_DIR, DEFAULT_CHUNK_STRATEGY, NVIDIA_EMBEDDING_MODEL)"
.\.venv\Scripts\python.exe -c "from src.shared.corpus_provenance import validate_serving_index; print(validate_serving_index())"
```

Nếu checkout mới chưa có bundle, làm theo `deployment/README.md`. Không coi thư mục Chroma tồn tại là bằng chứng index hợp lệ; preflight phải pass.

## 7. Ràng buộc thường gặp

- Không commit DB, index, source binary, key hoặc dữ liệu bệnh nhân.
- Không dùng metadata row count lịch sử làm expected value cho checkout khác.
- Không thêm file vào corpus rồi giả định index tự cập nhật.
- Không gửi context khi source/hash/provenance chưa đạt; lỗi phải fail closed.
- Test crawl/seed/reindex phải xác nhận đường ghi trước và dùng dữ liệu cô lập.

### Tự kiểm tra

- [ ] Nói được vì sao file có trên đĩa chưa chắc được retrieval.
- [ ] Kể được bốn source của active serving index và hai source chưa được duyệt gửi.
- [ ] Chạy được `validate_serving_index()` hoặc giải thích chính xác vì sao checkout thiếu bundle.
- [ ] Phân biệt promotion corpus với chuyển active index.

### Lịch thuốc và truy vết Project 260

`MEDICATION_DB_PATH` chứa lịch và lịch sử. Giờ uống dùng UTC+07:00. Payload lịch cũ thiếu `max_retries` được đọc với giới hạn 0. Các bảng bổ sung được tạo khi mở cơ sở dữ liệu.

| Bảng | Nội dung và bất biến |
|---|---|
| `symptoms` | Mã báo cáo, lịch, người báo, bác sĩ nhận, triệu chứng, mức khẩn và giờ ghi. Hộp ca lọc theo người được giao. |
| `reminder_events` | Một bản ghi cho mỗi bộ lịch, giờ đến hạn, loại gửi (`due`, `retry_1`…). Đồng hồ scheduler cũng là giờ gửi đã ghi. Các liều đã xác nhận/bỏ qua hoặc lịch dừng ngừng nhận nhắc. |
| `family_permissions`, `family_decisions` | Nhật ký cấp/thu hồi theo lịch, loại ủy quyền, tác nhân, tài khoản nhận và thời điểm. Khi gửi, cả hai ủy quyền hiện hành phải trùng tài khoản người dùng đang hoạt động. Mỗi sự kiện lưu `sent`, `missing_consent` hoặc `missing_permission`. Quyền nhận thông báo độc lập với quyền đọc hồ sơ. |
| `schedule_changes` | Lưu nguyên payload trước và đề nghị, tác nhân, trạng thái, bản sau quyết định, bác sĩ, ngày quyết định và ngày áp dụng. Từ chối giữ bản sau bằng bản trước. Ràng buộc unique chỉ áp dụng cho yêu cầu pending. Giờ đến hạn lịch sử được dựng lại từ các phiên bản đã duyệt. |
| `daily_reports` | Một hàng cho mỗi lịch, ngày và phiên bản. Lưu số đến hạn, đã dùng, báo bỏ và chưa phản hồi, snapshot trước khi cập nhật và giờ ghi. Khi có xác nhận muộn, lần chạy kế tiếp ghi bản mới, giữ bản trước. |
| `notifications` (auth DB) | Kênh nhận thông báo trong ứng dụng. Ghi thông báo khi xử lý ca hoặc retry trong giao dịch SQLite có gắn auth DB. Người thân chỉ nhận lời nhắc liên hệ chung. |

Báo cáo chứa dữ liệu sức khỏe, chỉ hiển thị trong phạm vi bệnh nhân và bác sĩ phụ trách. Các ca khẩn và yêu cầu đổi giờ lưu tách biệt để báo tác dụng phụ không thể tự thay đổi đơn.

### Bản bàn giao SOAP

Khi tạo nháp, `soap_notes.evidence_json` lưu mục `clinical_checks` cùng transcript đã xác nhận và liên kết glucose. Đối chiếu dùng thuốc ở trạng thái approved của đúng bệnh nhân và HbA1c gần nhất theo ngày lấy mẫu (LOINC 4548-4, đơn vị %). Giá trị nghe được lưu riêng ở `hba1c_reported`. Review và PDF dùng cùng dữ kiện đã lưu kể cả khi có xét nghiệm mới. Với hồ sơ cũ thiếu snapshot, review ghi rõ giới hạn và PDF ghi “chưa ghi nhận”.

### triage_sessions

Bảng SQLite trong auth DB lưu id, requester_id, message nguyên văn, symptoms_json (triệu chứng đã nhận diện), latest_glucose_mgdl, symptom_onset, status, case_id, created_at và updated_at (UTC). Phiên collecting có case_id null. Khi đủ dữ kiện, cùng giao dịch tạo triage_reviews và chuyển phiên thành submitted với case_id duy nhất. Truy cập của bệnh nhân lọc theo requester_id đã xác thực. Phiên bỏ dở vẫn được lưu. Chính sách xóa và thời hạn lưu đang mở cho payload-privacy.
