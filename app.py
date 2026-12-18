"""Layout Inspector API.

Upload a PDF -> get every page's layout blocks (label, bbox, confidence, text)
and a PNG overlay with the blocks drawn on top.

Run:  .venv\\Scripts\\python.exe -m uvicorn app:app --port 8000
Docs: http://localhost:8000/docs
"""
import hashlib
import io
import threading
from pathlib import Path
from collections import OrderedDict
from contextlib import asynccontextmanager

import edit
import pymupdf
from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption
from fastapi import Body, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_PAGES = 50           # pages analysed per upload
MAX_CACHED_DOCS = 20     # analysed docs kept in memory for the overlay endpoint
IMAGES_SCALE = 1.5

PALETTE = {
    "title": "#e6194b", "section_header": "#f58231", "text": "#3cb44b",
    "list_item": "#808000", "table": "#4363d8", "picture": "#911eb4",
    "caption": "#f032e6", "footnote": "#9a6324", "formula": "#008080",
    "page_header": "#808080", "page_footer": "#808080", "code": "#000075",
    "document_index": "#469990", "form": "#800000", "key_value_region": "#aaffc3",
    "checkbox_selected": "#bfef45", "checkbox_unselected": "#bfef45",
}

_converter: DocumentConverter | None = None
_convert_lock = threading.Lock()   # the layout model is not thread-safe
_fitz_lock = threading.Lock()
_docs: "OrderedDict[str, dict]" = OrderedDict()
_previews: "OrderedDict[str, dict]" = OrderedDict()   # PDFs shown before the model has analysed them


@asynccontextmanager
async def lifespan(_: FastAPI):
    global _converter
    opts = PdfPipelineOptions()
    opts.do_ocr = False              # digital PDFs only: text comes from the PDF itself
    opts.do_table_structure = False  # we only want layout boxes
    opts.generate_page_images = True
    opts.images_scale = IMAGES_SCALE
    _converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
    )
    # Load the layout model now, in the background, so the first upload doesn't pay for it.
    def _warm():
        try:
            with _convert_lock:
                _converter.initialize_pipeline(InputFormat.PDF)
        except Exception:
            pass   # falls back to loading on first use
    threading.Thread(target=_warm, daemon=True).start()
    yield


app = FastAPI(title="Layout Inspector", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")


def _label(cluster) -> str:
    return getattr(cluster.label, "value", str(cluster.label))


def _analyze(data: bytes, filename: str) -> dict:
    stream = DocumentStream(name=filename, stream=io.BytesIO(data))
    with _convert_lock:
        result = _converter.convert(stream, page_range=(1, MAX_PAGES), raises_on_error=False)

    pages, images = [], {}
    for page in result.pages:
        if page.predictions.layout is None:
            continue
        w, h = page.size.width, page.size.height
        blocks = []
        for i, cl in enumerate(page.predictions.layout.clusters):
            b = cl.bbox.to_top_left_origin(h) if hasattr(cl.bbox, "to_top_left_origin") else cl.bbox
            text = " ".join(c.text.strip() for c in cl.cells if c.text.strip())
            blocks.append({
                "id": i,
                "label": _label(cl),
                "confidence": round(float(cl.confidence), 4),
                "bbox": {"l": round(b.l, 2), "t": round(b.t, 2), "r": round(b.r, 2), "b": round(b.b, 2)},
                "bbox_normalized": {"l": round(b.l / w, 4), "t": round(b.t / h, 4),
                                    "r": round(b.r / w, 4), "b": round(b.b / h, 4)},
                "text": text,
            })
        pages.append({"page_no": page.page_no, "width": w, "height": h, "blocks": blocks})
        if page.image is not None:
            images[page.page_no] = page.image.convert("RGB")
    return {"pages": pages, "images": images}


def _read_pdf(file: UploadFile) -> bytes:
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File larger than {MAX_UPLOAD_BYTES // 2**20} MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "Not a PDF file")
    return data


@app.post("/preview")
def preview(file: UploadFile = File(..., description="A PDF file")):
    """Instant: page sizes only, no layout model. The viewer shows the PDF straight away
    (page images come from PyMuPDF) while /analyze runs in the background."""
    data = _read_pdf(file)
    doc_id = hashlib.sha256(data).hexdigest()[:16]
    if doc_id not in _previews:
        try:
            with _fitz_lock, pymupdf.open(stream=data, filetype="pdf") as pdf:
                pages = [{"page_no": i + 1, "width": round(pg.rect.width, 2), "height": round(pg.rect.height, 2),
                          "blocks": []} for i, pg in enumerate(pdf) if i < MAX_PAGES]
        except Exception as e:
            raise HTTPException(422, f"Could not open PDF: {e}")
        _previews[doc_id] = {"pdf": data, "pages": pages}
        while len(_previews) > MAX_CACHED_DOCS:
            _previews.popitem(last=False)
    _previews.move_to_end(doc_id)
    return {"doc_id": doc_id, "filename": file.filename, "num_pages": len(_previews[doc_id]["pages"]),
            "pages": _previews[doc_id]["pages"], "analyzed": doc_id in _docs}


@app.post("/analyze")
def analyze(
    file: UploadFile = File(..., description="A PDF file"),
    min_confidence: float = Query(0.0, ge=0, le=1, description="Drop blocks below this confidence"),
):
    """Detect layout blocks on every page of a PDF. Returns JSON, plus a `doc_id` for the overlay endpoint."""
    data = _read_pdf(file)

    doc_id = hashlib.sha256(data).hexdigest()[:16]
    if doc_id not in _docs:
        try:
            _docs[doc_id] = _analyze(data, file.filename or "upload.pdf")
            _docs[doc_id]["pdf"] = data
            _docs[doc_id]["edit"] = {}
        except Exception as e:  # malformed / encrypted PDF etc.
            raise HTTPException(422, f"Could not process PDF: {e}")
        while len(_docs) > MAX_CACHED_DOCS:
            _docs.popitem(last=False)
    _docs.move_to_end(doc_id)

    pages = [
        {**p, "blocks": [b for b in p["blocks"] if b["confidence"] >= min_confidence]}
        for p in _docs[doc_id]["pages"]
    ]
    return {
        "doc_id": doc_id,
        "filename": file.filename,
        "num_pages": len(pages),
        "overlay_url": f"/documents/{doc_id}/pages/{{page_no}}/overlay.png",
        "pages": pages,
    }


@app.get("/", include_in_schema=False)
def viewer():
    return FileResponse(Path(__file__).with_name("viewer.html"))


@app.get("/palette", include_in_schema=False)
def palette():
    return PALETTE


@app.get("/documents/{doc_id}/pages/{page_no}/image.png")
def page_image(doc_id: str, page_no: int):
    """The plain page image, without boxes (the viewer draws its own)."""
    doc = _docs.get(doc_id)
    img = doc["images"].get(page_no) if doc else None
    if img is None:
        pv = _previews.get(doc_id)
        if pv is None or not 1 <= page_no <= len(pv["pages"]):
            raise HTTPException(404, "Unknown doc_id or page. Call /preview or /analyze again.")
        with _fitz_lock, pymupdf.open(stream=pv["pdf"], filetype="pdf") as pdf:   # model not ready yet
            png = pdf[page_no - 1].get_pixmap(matrix=pymupdf.Matrix(IMAGES_SCALE, IMAGES_SCALE), alpha=False).tobytes("png")
        return Response(png, media_type="image/png")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


def _edit_data(doc_id: str, page_no: int) -> dict:
    doc = _docs.get(doc_id)
    if doc is None:
        raise HTTPException(404, "Unknown doc_id (expired from cache?). Call /analyze again.")
    if page_no not in doc["edit"]:
        page = next((p for p in doc["pages"] if p["page_no"] == page_no), None)
        if page is None:
            raise HTTPException(404, f"No page {page_no}")
        formulas = [
            (b["bbox"]["l"], b["bbox"]["t"], b["bbox"]["r"], b["bbox"]["b"])
            for b in page["blocks"] if b["label"] == "formula"
        ]
        with _fitz_lock:
            doc["edit"][page_no] = {**edit.extract_page(doc["pdf"], page_no, formulas), "bg": {}}
    return doc["edit"][page_no]


@app.get("/documents/{doc_id}/pages/{page_no}/edit-data")
def edit_data(doc_id: str, page_no: int):
    """Single-line text spans with font, size, colour and baseline, for the Edit mode."""
    d = _edit_data(doc_id, page_no)
    return {k: v for k, v in d.items() if k != "bg"}


@app.get("/documents/{doc_id}/pages/{page_no}/edit-bg.png")
def edit_bg(doc_id: str, page_no: int, scale: float = Query(2.0, ge=1, le=4), original: bool = False):
    """The page rendered with the editable text removed (rules, images and math stay).
    `original=true` renders the untouched page with the same renderer, for comparison."""
    d = _edit_data(doc_id, page_no)
    key = (scale, original)
    if key not in d["bg"]:
        with _fitz_lock:
            d["bg"][key] = edit.render_without_text(
                _docs[doc_id]["pdf"], page_no, [] if original else d["spans"], scale)
    return Response(d["bg"][key], media_type="image/png")


@app.post("/documents/{doc_id}/export")
def export(doc_id: str, payload: dict = Body(...)):
    """The original PDF with the viewer's edits written in. Body: {pages: [{page_no, items: [...]}]}
    (see edit.export_pdf). Pages without items are returned untouched."""
    src = _docs.get(doc_id) or _previews.get(doc_id)
    if src is None:
        raise HTTPException(404, "Unknown doc_id (expired from cache?). Upload the PDF again.")
    pages = []
    for p in payload.get("pages", []):
        n = int(p["page_no"])
        pages.append({"page_no": n, "items": p.get("items", []), "spans": _edit_data(doc_id, n)["spans"]})
    try:
        with _fitz_lock:
            out = edit.export_pdf(src["pdf"], pages)
    except Exception as e:
        raise HTTPException(500, f"Export failed: {e}")
    return Response(out, media_type="application/pdf")


@app.get("/documents/{doc_id}/pages/{page_no}/overlay.png")
def overlay(doc_id: str, page_no: int, min_confidence: float = Query(0.0, ge=0, le=1)):
    """The page image with every detected block drawn in a label-specific colour."""
    doc = _docs.get(doc_id)
    if doc is None:
        raise HTTPException(404, "Unknown doc_id (expired from cache?). Call /analyze again.")
    page = next((p for p in doc["pages"] if p["page_no"] == page_no), None)
    img = doc["images"].get(page_no)
    if page is None or img is None:
        raise HTTPException(404, f"No page {page_no}")

    img = img.copy()
    scale = img.width / page["width"]
    draw = ImageDraw.Draw(img, "RGBA")
    for b in page["blocks"]:
        if b["confidence"] < min_confidence:
            continue
        colour = PALETTE.get(b["label"], "#000000")
        box = b["bbox"]
        xy = [box["l"] * scale, box["t"] * scale, box["r"] * scale, box["b"] * scale]
        draw.rectangle(xy, outline=colour, width=2, fill=colour + "26")
        tag = f'{b["label"]} {b["confidence"]:.2f}'
        tw = draw.textlength(tag)
        draw.rectangle([xy[0], xy[1] - 12, xy[0] + tw + 4, xy[1]], fill=colour)
        draw.text((xy[0] + 2, xy[1] - 12), tag, fill="white")

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Response(buf.getvalue(), media_type="image/png")


@app.get("/health")
def health():
    return {"ok": _converter is not None, "cached_docs": len(_docs)}
