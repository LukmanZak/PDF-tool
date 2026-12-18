# Layout Inspector API

Upload a PDF -> layout blocks per page (label, bbox, confidence, text) + PNG overlay.
Model: `docling-project/docling-layout-heron` (downloaded automatically on first run), CPU is fine.

## Setup (already done in .venv)
    uv venv --python 3.12 .venv
    uv pip install --python .venv/Scripts/python.exe --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple torch torchvision
    uv pip install --python .venv/Scripts/python.exe docling fastapi "uvicorn[standard]" python-multipart

## Run
    .venv\Scripts\python.exe -m uvicorn app:app --port 8000
Swagger UI: http://localhost:8000/docs

## Endpoints
- `POST /preview` (form field `file`) -> instant: `doc_id` and page sizes, no model. The page image is served by PyMuPDF.
- `POST /analyze` (form field `file`, optional `?min_confidence=0.5`) -> JSON with `doc_id` and per-page `blocks`
- `GET /documents/{doc_id}/pages/{page_no}/image.png` -> plain page image
- `GET /documents/{doc_id}/pages/{page_no}/overlay.png` -> page image with boxes
- `GET /documents/{doc_id}/pages/{page_no}/edit-data` | `edit-bg.png` -> text items for the Edit mode / page without that text
- `POST /documents/{doc_id}/export` (JSON `{pages:[{page_no, items}]}`) -> PDF with the edits written in (used by the viewer's "Ekspor PDF")
- `GET /health`

## Notes
- Digital PDFs only (OCR is off); scanned PDFs return blocks without text.
- Labels are Docling's 17 classes (superset of DocLayNet's 11), not exactly DocLayNet's.
- Max 50 MB per upload, first 50 pages analysed; last 20 documents kept in memory for overlays and export.
- The layout model is loaded in the background when the server starts, so the first upload does not wait for it.
- `out/` holds sample results for the 6 PDFs in `../doclaynet_samples`.

## Viewer

- **Upload.** The PDF appears at once (`/preview`); the layout model runs in the background. Blocks (Inspect) show up automatically when it is done, and Edit mode waits for it only to detect formulas.
- **Inspect:** layout blocks with label and confidence; filter by label; copy or download the JSON.

## Viewer: Edit teks

- Teks dan rumus bisa diedit di browser. Rumus diedit secara visual dengan MathLive (`static/mathlive/`, MIT) dan dirender dengan KaTeX (`static/katex/`); kode LaTeX tidak pernah ditampilkan.
- Margin dideteksi per kolom dari tepi kiri/kanan baris teks dan ditampilkan sebagai garis putus-putus (bisa disembunyikan). Segitiga di garis kanan bisa digeser.
- **Reflow seperti Word.** Baris yang kamu ubah dilipat saat melewati margin kanan. Dalam satu paragraf (baris berurutan dengan font dan indentasi sama, tiap baris penuh sampai margin), kata yang tumpah menyambung di awal baris berikutnya, bukan dipindah sebagai baris sendiri. Baris di bawah paragraf yang bertambah ikut turun; baris yang tidak diubah tetap di posisi PDF aslinya.
- Batas: kata tidak ditarik naik saat teks dihapus, dan paragraf yang berisi rumus memakai aturan lama (bagian yang tidak muat pindah ke baris bawahnya).

### Ekspor PDF

Tombol **Ekspor PDF** di header menyimpan semua halaman yang kamu ubah ke `<nama>-edit.pdf`. File asli di server tidak berubah.

- Hanya item yang berubah atau tergeser oleh reflow yang ditulis ulang: teks lamanya dihapus dari PDF (garis, gambar, dan teks lain tetap vektor), lalu teks baru digambar di posisi akhirnya seperti yang tampil di layar.
- Teks baru memakai font standar PDF yang paling mirip (Times / Helvetica / Courier, tebal dan miring ikut), dengan lebar diregangkan agar cocok dengan tampilan. Font asli PDF tidak dipakai ulang, jadi tampilannya mirip tapi tidak identik.
- Rumus diekspor sebagai gambar PNG (3x), bukan teks yang bisa dipilih.
- Karakter di luar Latin-1 (mis. huruf Yunani di luar rumus) diganti `?`.
- Halaman yang tidak diubah ikut persis seperti aslinya. PDF yang diputar (rotasi halaman) belum diuji.
- Pemrosesan PDF memakai PyMuPDF (lisensi AGPL); periksa lisensinya sebelum dipakai komersial.
