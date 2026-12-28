# Document loading to embeddings | Databricks development notebook

**One manual run; one validated vector per emitted chunk.** Copy Cell 1 into one Databricks Python cell. Put Cell 2 below it as a separate reporting cell. There are no separate project modules to create or import. Install approved versions of pymupdf, openpyxl, python-pptx, python-docx, Pillow, and databricks-sdk in the notebook environment beforehand. No scheduler, retrieval, BM25, generation, deployment, or modification to the original notebook.

**Shift+Enter runs the pipeline.** It invokes the Databricks embedding endpoint, sends images or scanned pages that need OCR to workspace-managed parsing, and writes new scratch JSON and Delta outputs. Confirm workspace approval, parser availability, and usage costs first. Check INPUT, JSON_OUT, and TABLE_OUT before running; use new scratch outputs, never the original table. Set ALLOW_MANAGED_OCR=False if your workspace has not approved it; inputs that require OCR will then stop the run rather than silently lose content.

For an offline check instead, set RUN=False and RUN_OFFLINE_CHECKS=True.

## Cell 1: Document-to-embedding pipeline

```python
# Clear the previous report even when this execution is configured not to run.
OCR_RUN = None

# --- Chunk model and pipeline ---
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from io import BytesIO
from collections import Counter
import json, math, re, hashlib, posixpath
from typing import Callable, Iterable, Protocol

def words(x):
    return "" if x is None else str(x).strip()

@dataclass
class Chunk:
    name: str
    section: str
    pages: list = field(default_factory=list)
    content: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    images: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)
    unreadable_image_refs: list = field(default_factory=list, repr=False)
    image_format_reviews: list = field(default_factory=list, repr=False)

    def add(self, value):
        value = words(value)
        if value:
            self.content.append(value)

    def table(self, rows, **attributes):
        rows = [list(row) for row in rows]
        self.tables.append(dict(data=rows, **attributes))
        if not rows:
            return
        # Preserve even single-row/headerless tables; don't assume every first row is a header.
        header = [words(v) for v in rows[0]]
        self.add(" | ".join(x for x in header if x))
        for row in rows[1:]:
            self.add(" | ".join(
                f"{header[i] if i < len(header) and header[i] else 'Column '+str(i+1)}: {words(v)}"
                for i, v in enumerate(row) if words(v)))

    def wire(self):
        if not self.content or not any(words(x) for x in self.content):
            raise ValueError(f"No searchable text: {self.name} / {self.section} / {self.pages}")
        record = dict(section=self.section, pages=self.pages, content=self.content,
                      tables=self.tables, images=self.images,
                      document_metadata={**self.metadata, "document_name": self.name}, **self.extra)
        if self.image_format_reviews:
            record["image_format_reviews"] = list(self.image_format_reviews)
        return record

class Reader(Protocol):
    def __call__(self, name: str, blob: bytes) -> Iterable[Chunk]: ...

class Pipeline:
    def __init__(self, readers, embed):
        self.readers, self.embed = readers, embed

    def run(self, sources):
        chunks, counts = [], Counter()
        image_format_reviews = []
        for name, blob in sources:
            suffix = PurePosixPath(name).suffix.lower()
            if suffix not in self.readers:
                raise ValueError(f"Unsupported source: {name}")
            extracted = list(self.readers[suffix](name, blob))
            if not extracted:
                raise ValueError(f"No chunks from {name}")
            emitted = []
            for c in extracted:
                image_format_reviews.extend(c.image_format_reviews)
                if suffix == ".pptx" and not any(words(x) for x in c.content):
                    print(f"WARNING: Excluded PowerPoint slide with no searchable text: "
                          f"{c.name} / slide {c.extra.get('slide_number', 'unknown')} / {c.section}. "
                          "Review the original slide for blank, visual-only or unsupported content "
                          "(e.g. SmartArt/charts).", flush=True)
                    continue
                if c.unreadable_image_refs and not any(words(x) for x in c.content):
                    print(f"WARNING: Excluded chunk with no searchable text: {c.name} / "
                          f"{c.section} / pages {c.pages or 'n/a'}. See image warnings above.", flush=True)
                    continue
                emitted.append(c.wire())
            if not emitted:
                raise ValueError(f"No searchable chunks from {name}; review the reported OCR regions or slides "
                                 "before rerunning. No embeddings were requested.")
            chunks.extend(emitted)
            counts[name] += len(emitted)
        if not chunks:
            raise ValueError("No documents or chunks")
        rows, dimension = [], None
        for i, c in enumerate(chunks):
            text = "\n".join(c["content"])
            try:
                vec = [float(x) for x in self.embed(text)]
                if not vec or not all(math.isfinite(x) and abs(x) <= 3.4028234e38 for x in vec):
                    raise ValueError("Empty/invalid float32 vector")
                if not any(vec) or (dimension is not None and len(vec) != dimension):
                    raise ValueError("Zero vector or inconsistent dimension")
                dimension = len(vec)
            except Exception as exc:
                raise RuntimeError(f"Embedding failed: chunk {i}, {c['document_metadata']['document_name']}") from exc
            rows.append((i, json.dumps(c, ensure_ascii=False), vec))
        if len(chunks) != len(rows):
            raise RuntimeError("Count mismatch; refusing publication")
        payload = {"chunks": chunks}
        if image_format_reviews:
            payload["image_format_reviews"] = image_format_reviews
        return payload, rows, dict(counts)

# --- Document readers ---
class ImageFormatRejected(ValueError):
    """Only a specific input image is unsupported; never an OCR service outage."""


def normalized_ocr_image(blob):
    """Decode actual raster bytes, validate dimensions, encode a bounded RGB PNG."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    import warnings
    if not blob:
        raise ImageFormatRejected("empty image bytes")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(blob)) as image:
                if image.format in {"WMF", "EMF", "EPS", "PDF"}:
                    raise ImageFormatRejected(f"{image.format} vector image requires a supported renderer")
                w, h = image.size
                if min(w, h) <= 0 or w*h > 50_000_000:
                    raise ImageFormatRejected(f"image dimensions outside decode limit: {w}x{h}")
                if getattr(image, "n_frames", 1) != 1:
                    raise ImageFormatRejected("multi-frame image requires manual review")
                image.load()  # Force decoding before submitting anything to OCR.
                image = ImageOps.exif_transpose(image)
                scale = min(1, 8192/max(image.size), math.sqrt(16_000_000/(image.width*image.height)))
                if scale < 1:
                    image.thumbnail((max(1,int(image.width*scale)),max(1,int(image.height*scale))),
                                    Image.Resampling.LANCZOS)
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                out = BytesIO()
                rgb.save(out, format="PNG")
                return out.getvalue()
    except ImageFormatRejected:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImageFormatRejected(f"invalid or unsupported image: {type(exc).__name__}: {exc}") from exc


def check_ocr_status(data):
    errors = data.get("error_status")
    if not errors:
        return
    # The parser may return per-page error objects. Do not swallow mixed or unknown failures.
    if isinstance(errors,list) and all(
            isinstance(e,dict) and isinstance(e.get("error_message"),str)
            and e["error_message"].strip().casefold().startswith("unsupported file format:")
            for e in errors):
        raise ImageFormatRejected(f"parser rejected normalized image: {errors}")
    raise RuntimeError(str(errors))


def image_text(chunk, ref, blob, recognize):
    chunk.images.append(ref)
    try:
        text = words(recognize(blob))
    except ImageFormatRejected as exc:
        chunk.unreadable_image_refs.append(ref)
        reason = str(exc)
        chunk.image_format_reviews.append({"document_name":chunk.name,"reference":ref,"reason":reason})
        print(f"WARNING: Image format rejected; manual review required: {chunk.name} / {ref}. "
              f"Reason: {reason}. Continuing with searchable document text.", flush=True)
        return
    except Exception as exc:
        raise RuntimeError(f"OCR failed for {chunk.name} / {ref}: {exc}") from exc
    if text:
        chunk.add(text)
    else:
        chunk.unreadable_image_refs.append(ref)
        print(f"WARNING: OCR returned no readable text for {chunk.name} / {ref}. "
              "Review the original region if it contains important information.", flush=True)

def pdf_image_text(chunk, page, region, ref, recognize, stats=None):
    """Render only the visible image area; OCR errors are not rendering errors."""
    import pymupdf as fitz

    def review(reason):
        chunk.images.append(ref)
        chunk.unreadable_image_refs.append(ref)
        if stats is not None:
            stats.pdf_render_skipped += 1
        print(f"WARNING: PDF region not rendered; OCR not attempted: {ref}. "
              f"Reason: {reason}. Review the original region.", flush=True)

    if not all(map(math.isfinite, region)) or region.is_empty or region.is_infinite:
        return review("invalid source rectangle")
    clip = (region * page.rotation_matrix) & page.rect
    if clip.is_empty or not all(map(math.isfinite, clip)):
        return review("region does not intersect this page")

    # Bound the raster before allocating it, leaving room for outward pixel rounding.
    w, h = clip.width, clip.height
    dpi = min(200, int(72 * min(8190 / w, 8190 / h, 3998 / math.sqrt(w * h))))
    if dpi < 1:
        return review("area exceeds raster size limit even at 1 DPI")
    reason = "empty or oversized raster"
    for resolution in dict.fromkeys((dpi, max(1, dpi // 2))):
        extent = (clip * fitz.Matrix(resolution / 72, resolution / 72)).irect
        if not (0 < extent.width <= 8192 and 0 < extent.height <= 8192
                and extent.width * extent.height <= 16_000_000):
            continue
        pix = None
        try:
            pix = page.get_pixmap(clip=clip, dpi=resolution)
            if not (0 < pix.width <= 8192 and 0 < pix.height <= 8192
                    and pix.width * pix.height <= 16_000_000):
                continue
            png = pix.tobytes("png")
        except Exception as exc:
            if "invalid bandwriter header dimensions/setup" not in str(exc).lower():
                raise RuntimeError(f"PDF render failed for {ref} at {resolution} DPI: {exc}") from exc
            reason = f"{type(exc).__name__} at {resolution} DPI: {exc}"
            continue
        finally:
            pix = None
        if resolution < 200:
            print(f"PDF region rendered at {resolution} DPI: {ref}", flush=True)
        image_text(chunk, ref, png, recognize)
        return
    review(reason)

def pdf_reader(recognize, stats=None):
    def read(name, blob):
        import pymupdf as fitz
        with fitz.open(stream=blob, filetype="pdf") as doc:
            current = Chunk(name, "Preamble", metadata={"document_type": "pdf"})
            for p, page in enumerate(doc, 1):
                events = []
                tables = list(page.find_tables().tables)
                for t in tables:
                    events.append((t.bbox[1], t.bbox[0], "table", (t.extract(), list(t.bbox))))
                for x0,y0,x1,y1,text,*tail in page.get_text("blocks"):
                    if tail and tail[-1] != 0: continue
                    if any(fitz.Rect(t.bbox).contains(fitz.Rect(x0,y0,x1,y1)) for t in tables): continue
                    events.append((y0,x0,"text",text))
                for info in page.get_image_info(xrefs=True):
                    rect = fitz.Rect(info["bbox"])
                    bounds = page.rect * page.derotation_matrix
                    if (not rect.is_empty and all(map(math.isfinite, rect)) and bounds.contains(rect)
                            and rect.y1 < bounds.height * .12): continue  # existing header-logo convention
                    events.append((rect.y0,rect.x0,"image",rect))
                if not events:
                    events.append((0,0,"image",page.rect * page.derotation_matrix))  # vector-only or scanned page; review blank results
                for _,__,kind,payload in sorted(events, key=lambda e:e[:2]):
                    if kind == "text":
                        for line in payload.splitlines():
                            if re.match(r"^\d+\s+\S", line.strip()):
                                if current.content or current.images or current.tables: yield current
                                current = Chunk(name,line.strip(),metadata={"document_type":"pdf"})
                            if words(line):
                                if p not in current.pages: current.pages.append(p)
                                current.add(line)
                    else:
                        if p not in current.pages: current.pages.append(p)
                        if kind == "table": current.table(payload[0], bbox=payload[1])
                        else:
                            ref = f"{name}#page={p}&bbox={tuple(payload)}"
                            pdf_image_text(current,page,payload,ref,recognize,stats)
            if current.pages or current.content: yield current
    return read

def excel_reader(name, blob):
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(blob),read_only=True,data_only=True)
    primary = {"name of alarm":"alarm_name","alarm text/description":"description","condition logic":"condition_logic"}
    try:
        for sh in wb.worksheets:
            it = iter(sh.values)
            headers = list(next(it, ()))
            for number,row in enumerate(it,2):
                pairs = [{"header":words(headers[i]) if i<len(headers) and words(headers[i]) else f"Column {i+1}",
                          "value":words(v)} for i,v in enumerate(row) if words(v)]
                if not pairs: continue
                c=Chunk(name,f"{sh.title} - Row {number}",extra=dict(sheet_name=sh.title,row_number=number,cells=pairs))
                c.add(f"Sheet: {sh.title}"); c.add(f"Row: {number}")
                for pair in pairs:
                    h,v=pair["header"],pair["value"]
                    c.add(f"{h}: {v}")
                    if h.casefold() in primary: c.extra[primary[h.casefold()]]=v
                yield c
    finally: wb.close()

def ppt_reader(recognize):
    def walk(shapes):
        from pptx.enum.shapes import MSO_SHAPE_TYPE as T
        for s in shapes:
            if s.shape_type == T.GROUP: yield from walk(s.shapes)
            else: yield s
    def read(name, blob):
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE as T
        for n,slide in enumerate(Presentation(BytesIO(blob)).slides,1):
            title = slide.shapes.title
            c=Chunk(name,(title.text if title is not None else "") or f"Slide {n}",
                    metadata={"document_type":"pptx"},extra={"slide_number":n})
            for s in walk(slide.shapes):
                if s.has_text_frame: c.add(s.text)
                if s.has_table: c.table([[x.text for x in row.cells] for row in s.table.rows])
                if s.shape_type == T.PICTURE:
                    image_text(c,f"{name}#slide={n}&shape={s.shape_id}",s.image.blob,recognize)
            yield c
    return read

def word_reader(recognize):
    # Direct DOCX conversion; avoids requiring Word/COM on serverless Linux.
    def read(name, blob):
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
        from docx.oxml.ns import qn
        doc = Document(BytesIO(blob))
        c = Chunk(name,"Document",metadata={"document_type":"docx"})
        for element in doc.element.body:
            if element.tag == qn("w:p"):
                p = Paragraph(element,doc)
                if p.style and p.style.name=="Heading 1" and words(p.text):
                    if c.content or c.images or c.tables: yield c
                    c=Chunk(name,p.text,metadata={"document_type":"docx"})
                c.add(p.text)
            elif element.tag == qn("w:tbl"):
                c.table([[cell.text for cell in row.cells] for row in Table(element,doc).rows])
            for img in element.iter(qn("a:blip")):
                rid=img.get(qn("r:embed"))
                if not rid: raise ValueError(f"Linked image in {name}: manual review required")
                part=doc.part.related_parts[rid]
                image_text(c,f"{name}#{part.partname}",part.blob,recognize)
        if c.content or c.images or c.tables: yield c
    return read

# --- Optional compatibility adapter ---
def existing_reader(build_records, read_image, recognize):
    def read(name, blob):
        for r in build_records(name,blob):
            meta=dict(r["document_metadata"])
            c=Chunk(meta.pop("document_name"),r.get("section",""),list(r.get("pages") or []),
                    metadata=meta,extra={k:v for k,v in r.items() if k not in {
                        "document_metadata","content","pages","section","images","tables"}})
            body=r.get("content") or []
            for line in ([body] if isinstance(body,str) else body): c.add(line)
            for t in r.get("tables") or []:
                if not isinstance(t,dict) or "data" not in t: raise ValueError("Unknown table schema")
                c.table(t["data"],**{k:v for k,v in t.items() if k!="data"})
            for ref in r.get("images") or []:
                image_text(c,ref,read_image(name,ref),recognize)
            c.content=list(dict.fromkeys(c.content))
            yield c
    return read

# --- Databricks adapters ---
from html.parser import HTMLParser
from contextlib import closing
class TableText(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts=[]
    def handle_data(self,data):
        self.parts.append(data)
    def handle_endtag(self,tag):
        if tag in ("td","th"): self.parts.append(" | ")
        if tag=="tr": self.parts.append("\n")

def create_gold_delta(spark, rows, table):
    # Use SQL CTAS: this Serverless workspace supports CREATE TABLE, not errorifexists.
    from uuid import uuid4
    if not re.fullmatch(r"[a-zA-Z_]\w*\.[a-zA-Z_]\w*\.scratch_\w+", table):
        raise ValueError("Expected catalog.schema.scratch_<new_run>")
    if not rows:
        raise ValueError("Refusing empty Delta write")
    if spark.catalog.tableExists(table):
        raise FileExistsError(table)
    quoted_table = ".".join(f"{chr(96)}{part}{chr(96)}" for part in table.split("."))
    view = "alarm_delta_input_" + uuid4().hex
    frame = spark.createDataFrame(rows, "chunk_number long, chunk_json string, embedding array<float>")
    frame.createOrReplaceTempView(view)
    try:
        # No REPLACE and no IF NOT EXISTS: a collision must fail, never overwrite or append.
        spark.sql(f"CREATE TABLE {quoted_table} USING DELTA AS SELECT chunk_number, chunk_json, embedding FROM {view}").collect()
    finally:
        spark.catalog.dropTempView(view)
    from pyspark.sql import functions as F
    snap = spark.table(table)
    result = snap.agg(F.count("*"), F.countDistinct("chunk_number"), F.count("embedding"),
                      F.min(F.size("embedding")), F.max(F.size("embedding"))).first()
    n = len(rows)
    d = len(rows[0][2])
    if tuple(result) != (n,n,n,d,d):
        raise RuntimeError("Reject scratch table: persisted parity failed")
    return n


class DatabricksIO:
    def __init__(self, client, spark, endpoint):
        self.client,self.spark,self.endpoint=client,spark,endpoint
    def sources(self, folder):
        # Walk the authoritative input only; keep outputs outside this tree.
        base=folder.rstrip("/")+"/"
        def visit(path):
            for e in sorted(self.client.files.list_directory_contents(path),key=lambda x:x.path):
                if e.is_directory: yield from visit(e.path)
                else:
                    with closing(self.client.files.download(e.path).contents) as stream:
                        yield e.path[len(base):],stream.read()
        yield from visit(base.rstrip("/"))
    def ocr(self,blob):
        from pyspark.sql import functions as F
        blob = normalized_ocr_image(blob)
        # Do not pass arbitrary document text into SQL.
        raw=self.spark.createDataFrame([(bytearray(blob),)],"content binary").select(
            F.expr("CAST(ai_parse_document(content) AS STRING)").alias("j")).first().j
        data=json.loads(raw)
        check_ocr_status(data)
        items=[]
        for e in data["document"]["elements"]:
            value=words(e.get("content"))
            if not value: continue
            if e["type"]=="table":
                parser=TableText(); parser.feed(value); value="".join(parser.parts).strip()
            if e["type"]!="figure": items.append(value)
        return "\n".join(items)
    def vector(self,text):
        r=self.client.serving_endpoints.query(name=self.endpoint,input=text)
        if not r.data or len(r.data)!=1: raise ValueError("Expected one endpoint result")
        return r.data[0].embedding
    def publish(self,payload,rows,json_path,table):
        # New output names only. Never append to or replace the reference table.
        if not re.fullmatch(r"[a-zA-Z_]\w*\.[a-zA-Z_]\w*\.scratch_\w+",table):
            raise ValueError("Expected catalog.schema.scratch_<new_run>")
        if "/scratch/" not in json_path or not json_path.startswith("/Volumes/"):
            raise ValueError("Expected a scratch volume subdirectory")
        if not rows or len(rows)!=len(payload["chunks"]):
            raise ValueError("Refusing to publish partial or empty results")
        if self.spark.catalog.tableExists(table): raise FileExistsError(table)
        encoded=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode()
        self.client.files.create_directory(posixpath.dirname(json_path))
        self.client.files.upload(json_path,BytesIO(encoded),overwrite=False)
        with closing(self.client.files.download(json_path).contents) as f:
            if f.read()!=encoded: raise IOError("JSON readback mismatch; no Delta write")
        return create_gold_delta(self.spark, rows, table)

# --- Per-run OCR accounting (not persisted) ---
@dataclass
class OcrRun:
    status: str = "incomplete"
    attempted: int = 0
    with_text: int = 0
    no_text: int = 0
    errors: int = 0
    input_format_rejected: int = 0
    published_image_occurrences: int = 0
    pdf_render_skipped: int = 0

    def recognize(self, reader, blob):
        self.attempted += 1
        try:
            text = words(reader(blob))
        except ImageFormatRejected:
            self.input_format_rejected += 1
            raise
        except Exception:
            self.errors += 1
            raise
        if text:
            self.with_text += 1
        else:
            self.no_text += 1
        return text

    def publish(self, checked_write):
        # Current readers add every nonblank OCR result to chunk content.
        # A chunk with OCR text cannot be excluded by the empty-chunk guard.
        count = checked_write()  # returns only after JSON and Delta verify
        self.published_image_occurrences = self.with_text
        self.status = "published"
        return count

# --- Run configuration and entry point ---
INPUT="/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents"
from uuid import uuid4
RUN_ID="pilot_" + uuid4().hex[:12]
JSON_OUT=f"/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/scratch/{RUN_ID}/chunks.json"
TABLE_OUT=f"wholesale_gold_rag_dev.rag_solution.scratch_embedded_chunks_{RUN_ID}"
RUN=True
RUN_OFFLINE_CHECKS=False
ALLOW_MANAGED_OCR=True

def run_notebook(spark):
    global OCR_RUN
    OCR_RUN = stats = OcrRun()
    print(f"Starting document-to-embedding pipeline. Scratch table: {TABLE_OUT}", flush=True)
    from databricks.sdk import WorkspaceClient

    io=DatabricksIO(WorkspaceClient(),spark,"databricks-bge-large-en")
    def recognize(blob):
        if not ALLOW_MANAGED_OCR: raise ValueError("Image needs OCR; managed OCR not approved")
        return stats.recognize(io.ocr, blob)
    readers={".pdf":pdf_reader(recognize,stats),".docx":word_reader(recognize),
             ".xlsx":excel_reader,".xlsm":excel_reader,".pptx":ppt_reader(recognize)}
    payload,rows,counts=Pipeline(readers,io.vector).run(io.sources(INPUT))
    print("Chunks by source:",counts)
    print("Image format reviews (saved in scratch JSON):",len(payload.get("image_format_reviews",[])))
    print("First chunk fields:",list(payload["chunks"][0]))
    print("Embedded and stored:",
          stats.publish(lambda:io.publish(payload,rows,JSON_OUT,TABLE_OUT)))
    spark.table(TABLE_OUT).printSchema()
    display(spark.table(TABLE_OUT).select("chunk_number","chunk_json").limit(3))

# --- Offline contract checks ---
def contract_checks():
    def fixture(name,blob):
        c=Chunk(name,"Alarm table",pages=[1])
        if blob==b"mixed": c.add("Operator notes")
        c.table([["Alarm","Limit"],["ABC","42"]])
        yield c
    p=Pipeline({".pdf":fixture},lambda text:[0.5,1.0])
    payload,rows,_=p.run([("a.pdf",b"mixed"),("b.pdf",b"table")])
    assert len(payload["chunks"])==len(rows)==2
    for c in payload["chunks"]:
        assert any("Limit: 42" in s for s in c["content"]) and c["tables"]
    assert "Operator notes" in payload["chunks"][0]["content"]
    c=Chunk("scan.pdf","scan"); image_text(c,"p1",b"img",lambda b:"Pump 9")
    assert c.wire()["content"]==["Pump 9"] and c.images==["p1"]
    for action in [lambda:Chunk("x","blank").wire(),
                   lambda:Pipeline({".pdf":fixture},lambda t:[]).run([("bad.pdf",b"")])]:
        try: action()
        except (RuntimeError,ValueError): pass
        else: raise AssertionError("Failure was not surfaced")
    from contextlib import redirect_stdout
    from io import StringIO

    def image_fixture(name, blob):
        blank = Chunk(name, "Visual-only", pages=[1])
        image_text(blank, f"{name}#page=1&bbox=(1,2,3,4)", b"img", lambda b:" ")
        yield blank
        if blob == b"mixed":
            mixed = Chunk(name, "Mixed", pages=[7])
            mixed.add("Operator notes")
            image_text(mixed, f"{name}#page=7&bbox=(1,2,3,4)", b"img", lambda b:" ")
            yield mixed

    seen = []
    def embedding_probe(text):
        seen.append(text)
        return [0.5]

    image_pipeline = Pipeline({".pdf":image_fixture}, embedding_probe)
    log = StringIO()
    with redirect_stdout(log):
        payload, rows, counts = image_pipeline.run([("mix.pdf",b"mixed")])
        try:
            image_pipeline.run([("scan.pdf",b"visual-only")])
        except ValueError as exc:
            assert "No searchable chunks from scan.pdf" in str(exc)
        else:
            raise AssertionError("A wholly unreadable source must block publication")
    assert seen == ["Operator notes"] and len(payload["chunks"]) == len(rows) == 1
    assert counts == {"mix.pdf":1}
    assert payload["chunks"][0]["images"] == ["mix.pdf#page=7&bbox=(1,2,3,4)"]
    assert "#page=7&bbox=" in log.getvalue() and "Excluded chunk" in log.getvalue()

    def slide_fixture(name, blob):
        yield Chunk(name, "Slide 1", metadata={"document_type": "pptx"},
                    extra={"slide_number": 1})
        if blob == b"mixed":
            c = Chunk(name, "Slide 2", metadata={"document_type": "pptx"},
                      extra={"slide_number": 2})
            c.add("Valid slide text")
            yield c

    seen.clear()
    slide_pipeline = Pipeline({".pptx": slide_fixture}, embedding_probe)
    log = StringIO()
    with redirect_stdout(log):
        payload, rows, counts = slide_pipeline.run([("mix.pptx", b"mixed")])
        try:
            slide_pipeline.run([("blank.pptx", b"blank")])
        except ValueError as exc:
            assert "No searchable chunks from blank.pptx" in str(exc)
        else:
            raise AssertionError("A wholly unsearchable presentation must block publication")
    assert seen == ["Valid slide text"]
    assert len(payload["chunks"]) == len(rows) == 1 and counts == {"mix.pptx": 1}
    assert payload["chunks"][0]["slide_number"] == 2
    assert "mix.pptx / slide 1" in log.getvalue() and "blank.pptx / slide 1" in log.getvalue()
    assert "unsupported content" in log.getvalue()

    def failed_ocr(blob):
        raise ValueError("endpoint unavailable")
    try:
        image_text(Chunk("scan.pdf","Scan"),"page 7",b"img",failed_ocr)
    except RuntimeError as exc:
        assert "OCR failed" in str(exc) and "page 7" in str(exc)
        assert isinstance(exc.__cause__, ValueError)
    else:
        raise AssertionError("An OCR error must not be treated as blank text")
    stats = OcrRun()
    assert stats.recognize(lambda b:"Pump 9", b"img") == "Pump 9"
    assert stats.recognize(lambda b:" ", b"img") == ""
    for fn in (lambda: stats.recognize(failed_ocr, b"img"),
               lambda: stats.publish(lambda: failed_ocr(b"write"))):
        try:
            fn()
        except ValueError:
            pass
        else:
            raise AssertionError("Expected failure")
    assert (stats.attempted, stats.with_text, stats.no_text, stats.errors) == (3, 1, 1, 1)
    assert stats.status == "incomplete" and stats.published_image_occurrences == 0
    success = OcrRun()
    success.recognize(lambda b:"Pump 9", b"img")
    success.recognize(lambda b:"", b"img")
    assert success.publish(lambda:2) == 2
    assert success.status == "published" and success.published_image_occurrences == 1
    # Actual rotated/clipped PDF raster plus controlled renderer/OCR failures.
    import pymupdf as fitz
    from unittest.mock import patch
    with fitz.open() as pdf:
        page = pdf.new_page(width=120,height=200)
        page.draw_rect((0,100,50,130),color=(1,0,0),fill=(1,0,0))
        page.set_rotation(90)
        region = fitz.Rect(-20,100,50,130)
        label = f"fixture.pdf#page=1&bbox={tuple(region)}"
        checks = OcrRun()
        def read_png(blob):
            pix = fitz.Pixmap(blob)
            assert pix.height > pix.width > 0
            assert pix.pixel(pix.width//2,pix.height//2)[:3] == (255,0,0)
            return "label"
        def render(rect=region, ocr=read_png):
            c = Chunk("fixture.pdf","Example")
            pdf_image_text(c,page,rect,label,lambda blob: checks.recognize(ocr,blob),checks)
            return c
        assert render().content == ["label"]
        assert not render(fitz.Rect(1,2,1,20)).content
        assert not render(fitz.Rect(300,300,400,400)).content
        assert (checks.attempted,checks.pdf_render_skipped) == (1,2)
        original_encode = fitz.Pixmap.tobytes
        sizes = []
        error = RuntimeError("code=4: Invalid bandwriter header dimensions/setup")
        def flakey_encode(pix,*args,**kwargs):
            sizes.append(pix.width)
            if len(sizes)==1: raise error
            return original_encode(pix,*args,**kwargs)
        with patch.object(fitz.Pixmap,"tobytes",flakey_encode):
            assert render().content == ["label"]
        assert len(sizes)==2 and sizes[0]>sizes[1]
        with patch.object(fitz.Pixmap,"tobytes",side_effect=error) as encoder:
            c = render()
            assert not c.content and c.unreadable_image_refs==[label] and encoder.call_count==2
        assert (checks.attempted,checks.pdf_render_skipped)==(2,3)
        try:
            render(ocr=failed_ocr)
        except RuntimeError as exc:
            assert "OCR failed" in str(exc) and isinstance(exc.__cause__,ValueError)
        else:
            raise AssertionError("An OCR service failure must not be skipped")
    # Actual unsupported raster conversion, invalid bytes and exact parser error.
    from PIL import Image
    bmp = BytesIO()
    Image.new("RGB",(64,32),"red").save(bmp,format="BMP")
    image_bytes = normalized_ocr_image(bmp.getvalue())
    with Image.open(BytesIO(image_bytes)) as im:
        assert im.format == "PNG" and im.size == (64,32) and im.getpixel((1,1)) == (255,0,0)
    for bad in (b"",b"not an image"):
        try: normalized_ocr_image(bad)
        except ImageFormatRejected: pass
        else: raise AssertionError("Invalid image must be rejected before OCR")
    rejection = [{"error_message":"Unsupported file format: unknown","page_id":0}]
    try: check_ocr_status({"error_status":rejection})
    except ImageFormatRejected: pass
    else: raise AssertionError("Exact reported parser error was not classified")
    try: check_ocr_status({"error_status":rejection+[{"error_message":"endpoint unavailable"}]})
    except RuntimeError: pass
    else: raise AssertionError("Mixed OCR errors must not be treated as format failures")
    format_stats = OcrRun()
    def format_ocr(blob):
        def reader(b):
            normalized_ocr_image(b)
            check_ocr_status({"error_status":rejection})
        return format_stats.recognize(reader,blob)
    def unsupported_picture_fixture(name,blob):
        c=Chunk(name,"Slide 10",extra={"slide_number":10})
        c.add("Operator notes")
        c.table([["Alarm","Limit"],["ABC","42"]])
        image_text(c,f"{name}#slide=10&shape=6146",blob,format_ocr)
        yield c
    result, vectors, counts = Pipeline({".pptx":unsupported_picture_fixture},
                                    lambda text:[0.5]).run([("fixture.pptx",bmp.getvalue()),
                                                            ("invalid.pptx",b"bad")])
    assert len(result["chunks"]) == len(vectors) == len(result["image_format_reviews"]) == 2
    assert all(c["tables"] and "Alarm: ABC | Limit: 42" in c["content"] for c in result["chunks"])
    assert result["image_format_reviews"][0]["reference"] == "fixture.pptx#slide=10&shape=6146"
    assert all(c["image_format_reviews"] for c in result["chunks"])
    assert (format_stats.attempted,format_stats.input_format_rejected,format_stats.errors)==(2,2,0)
    print("Contract checks passed")

if RUN_OFFLINE_CHECKS:
    contract_checks()
if RUN:
    run_notebook(spark)
```

## Implementation notes

One model for all formats. Content is always a list of real text fragments; structured fields remain separate. Source headings, row coordinates and image filenames alone are not substitutes for searchable content. Successful OCR that returns no text logs the source region and preserves its image reference when the chunk has searchable text. Unsupported or invalid embedded image inputs are normalized to validated PNG when possible. An unconvertible or explicitly format-rejected image is logged and saved under the scratch JSON top-level image_format_reviews list; the remainder of the document is still searchable. These are review-required incomplete image extractions, not successful OCR. A genuine OCR service failure still stops the run. Review non-text images manually rather than invent descriptions. PowerPoint slides with no text after supported extraction are excluded with an exact slide-number warning, not embedded as placeholders; inspect those slides for visual-only or unsupported content.

No intermediate source files are overwritten. PDFs group numbered top-level sections; an unheaded preamble is retained, not silently dropped. Scans and embedded images use the OCR callback. The image reference addresses the source and page/slide/part rather than a collision-prone extracted filename. Raw input remains the authoritative image store. Adjust a downstream image viewer if it expects physical extracted-image paths.

If exact existing PDF headings, document IDs, revision metadata, custom keys, or Word conversion behavior are contractual, prefer this adapter over swapping extractors. Supply the original **in-memory read-only** per-document builder and a callback resolving each image to its exact source bytes. Do not call an old global runner that overwrites its own output or silently drops pages. Validate that the old extractor emitted all expected source pages, including image-only pages. If images were saved under ambiguous filenames across documents, fix image lookup upstream before using this adapter. Pass the resulting reader in the suffix registry instead of the independent reader in the cell.

Requires permission to read a Unity Catalog volume, invoke the BGE endpoint and, for images, use the managed parser. Check site policy, regional availability, DBR 17.3+ / supported serverless environment 3+, costs and supported image formats. Reference: [Azure Databricks ai_parse_document](https://learn.microsoft.com/en-us/azure/databricks/sql/language-manual/functions/ai_parse_document). Use extracted text/captions only; a generated figure description is not OCR. No network-service fallback. Table HTML in OCR is reduced to readable text rather than embedding markup. Complex scanned tables require header/row fidelity testing; keep original image reference.

## Pilot acceptance / boundaries
- Compare the source manifest, sample JSON fields, actual pages, sheets and slide order against the reference. Input folder is recursively inventoried; unsupported types halt instead of being silently ignored. Use a clean fixture volume, without temporary Office files or generated artifacts.
- Same output envelope, original typed Delta columns, endpoint and retrieval-ready semantics, not a promise of identical chunk boundaries. Direct DOCX processing does not reproduce Word-to-PDF pagination or floating text boxes; PPT notes/SmartArt/chart rendering and Excel drawing objects are not covered. PDF layout/reading order and repeated headers require fixture checks. Add format-specific source metadata if your workspace depends on custom metadata extraction; preserving a document's ID/revision requires the original extractor, not guessing. Skip and report visual-only sections with no searchable text after successful OCR, and PowerPoint slides with no searchable text after supported extraction. If a source has no searchable chunks left, stop before requesting embeddings or writing outputs.
- Test one native PDF table, mixed paragraph/table page, scanned page, labeled image, Word doc, Excel sheet and slide deck. Verify an actual value/label appears in chunk content before approving model calls. Verify long content stays within the endpoint token limit using its tokenizer before production; do not silently truncate long chunks. This reference-sized driver implementation is not for unbounded datasets.
- JSON and Delta are two separate stores, not a distributed transaction. Only treat the run as complete after both readback checks pass. If Delta fails after JSON upload, that scratch JSON is an incomplete run; do not promote it. Reusing a run name refuses overwrite; a fresh run name produces a separate snapshot, not duplicates in an existing table. No automatic promotion, retries, or production writes. Review image_format_reviews before accepting a scratch run; an unreadable entire source still blocks publication.


## Cell 2: Image OCR embedding report

Run this cell after Cell 1 in the same Python session. It does not call OCR or the embedding endpoint. Each OCR input check (including pre-validation and parser format rejections) is counted once per occurrence (an image placement or scanned-page region, not a unique file or a separate image vector). Multiple occurrences can contribute text to the same chunk vector. Header images skipped before OCR are not counted.

```python
stats = globals().get("OCR_RUN")
if stats is None:
    print("No pipeline run in this Python session.")
else:
    print(f"PDF regions not rendered (excluded from OCR attempts): {stats.pdf_render_skipped}")
    print(f"OCR inputs checked: {stats.attempted} | With text: {stats.with_text} | "
          f"No text: {stats.no_text} | Format rejected: {stats.input_format_rejected} | "
          f"Service/other errors: {stats.errors}")
    if stats.input_format_rejected:
        print("Review the image_format_reviews list in scratch JSON if published, and source warnings above.")
    if stats.status == "published":
        print(f"Images/scanned regions whose OCR text contributed to verified chunk embeddings: "
              f"{stats.published_image_occurrences}")
    else:
        print("Run aborted or incomplete; no verified image embedding count.")
```

## Cell 3: Recover saved chunks after a Delta table write failure

Run only this cell after the `errorifexists` failure. It reads the already saved scratch JSON and copies it into the original `chunk_data/output/` directory. It does not repeat OCR or embeddings or write any Delta table. If the original `chunks.json` already exists, use a separate recovered file; do not replace the reference dataset. Inspect the recovered chunks and review image-format warnings before downstream use.

```python
import json
from contextlib import closing
from io import BytesIO
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound

SOURCE = "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/scratch/pilot_001/chunks.json"
OUTPUT_DIR = "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output"

def recover_chunks(files):
    with closing(files.download(SOURCE).contents) as source:
        raw = source.read()
    payload = json.loads(raw)
    chunks = payload.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("Scratch JSON contains no chunks")
    if any(not isinstance(c, dict) or not isinstance(c.get("content"), list)
           or not any(isinstance(t, str) and t.strip() for t in c["content"])
           for c in chunks):
        raise ValueError("Scratch JSON has a chunk without searchable content")
    target = OUTPUT_DIR + "/chunks.json"
    try:
        files.get_metadata(target)
    except NotFound:
        pass
    else:
        target = OUTPUT_DIR + "/chunks_pilot_001_recovered.json"
    files.create_directory(OUTPUT_DIR)
    files.upload(target, BytesIO(raw), overwrite=False)
    with closing(files.download(target).contents) as saved:
        if saved.read() != raw:
            raise IOError("Recovered JSON readback mismatch")
    print(f"Saved {len(chunks)} chunks to {target}")
    print(f"Image-format reviews: {len(payload.get('image_format_reviews', []))}")
    return target

RECOVERED_CHUNKS_PATH = recover_chunks(WorkspaceClient().files)
```



## Cell 4: Inspect image-containing chunks

Run this cell after Cell 3. It reads the recovered JSON only. OCR text is merged into content alongside native text; compare the displayed content with the referenced source images to verify OCR quality. A populated image reference alone is not evidence that OCR produced text.

```python
import json
from contextlib import closing
from databricks.sdk import WorkspaceClient

path = globals().get("RECOVERED_CHUNKS_PATH", "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks_pilot_001_recovered.json")
with closing(WorkspaceClient().files.download(path).contents) as f:
    data = json.load(f)

image_chunks = [c for c in data["chunks"] if c.get("images")]
print("Image-containing chunks:", len(image_chunks))

for c in image_chunks[:5]:
    print("\nDocument:", c["document_metadata"]["document_name"])
    print("Images:", c["images"])
    print("Content:", "\n".join(c["content"]))
```



## Cell 5: View source image beside saved chunk content

Run after Cell 4 (or independently). This previews up to three PDF image regions with their associated full saved content. The image is rendered directly from the original PDF at its recorded page and bounding box; no OCR or embedding requests and no writes are made. The right-hand panel contains the merged chunk content, not isolated OCR output. Compare the text visible in the image against the saved content. Change SAMPLE_OFFSET to inspect further examples.

```python
import ast
import base64
import html
import json
import math
import re
from contextlib import closing
from pathlib import PurePosixPath
import pymupdf as fitz
from databricks.sdk import WorkspaceClient

INPUT_DIR = "/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents"
JSON_PATH = globals().get("RECOVERED_CHUNKS_PATH", "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks_pilot_001_recovered.json")
SAMPLE_OFFSET = 0
SAMPLE_COUNT = 3

def pdf_image_samples(payload):
    seen = set()
    for c in payload["chunks"]:
        name = c["document_metadata"]["document_name"]
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".pdf":
            continue
        for ref in c.get("images", []):
            if not isinstance(ref, str):
                continue
            m = re.fullmatch(re.escape(name) + r"#page=(\d+)&bbox=(\([^()]+\))", ref)
            if not m or ref in seen:
                continue
            try:
                box = ast.literal_eval(m.group(2))
                if len(box) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in box):
                    continue
            except (ValueError, SyntaxError, TypeError, OverflowError):
                continue
            seen.add(ref)
            yield c, name, int(m.group(1)), box, ref

def render_region(files, name, page_number, bbox):
    with closing(files.download(INPUT_DIR + "/" + name).contents) as f:
        pdf = f.read()
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        if not 1 <= page_number <= len(doc):
            raise ValueError("Invalid source page")
        page = doc[page_number - 1]
        clip = (fitz.Rect(bbox) * page.rotation_matrix) & page.rect
        if clip.is_empty or clip.is_infinite or not all(map(math.isfinite, clip)):
            raise ValueError("Invalid source image region")
        scale = min(2.5, 1800 / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
        return base64.b64encode(pix.tobytes("png")).decode("ascii")

files = WorkspaceClient().files
with closing(files.download(JSON_PATH).contents) as f:
    payload = json.load(f)
samples = list(pdf_image_samples(payload))
print(f"PDF image references available: {len(samples)}")
for c, name, page_number, bbox, ref in samples[SAMPLE_OFFSET:SAMPLE_OFFSET + SAMPLE_COUNT]:
    try:
        encoded = render_region(files, name, page_number, bbox)
    except Exception as exc:
        print(f"Could not render {ref}: {exc}")
        continue
    content = html.escape("\n".join(c["content"]))
    label = html.escape(ref)
    displayHTML(f"""
    <h4>{label}</h4>
    <div style="display:flex;gap:16px;align-items:flex-start">
      <div style="width:50%;min-width:0;border:1px solid #bfc8d2;padding:10px;box-sizing:border-box">
        <strong>Original PDF image region</strong><br>
        <img src="data:image/png;base64,{encoded}" style="max-width:100%;height:auto;margin-top:8px">
      </div>
      <div style="width:50%;min-width:0;border:1px solid #bfc8d2;padding:10px;box-sizing:border-box">
        <strong>Saved chunk content (native + OCR text)</strong>
        <pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:550px;overflow:auto">{content}</pre>
      </div>
    </div>""")
```



## Cell 6: Compare individual images with OCR-only text

Standalone diagnostic: run only this cell, even in a fresh Python session. It reads the recovered JSON, recreates the same bounded PDF raster and OCR helpers from Cell 1, and makes at most three managed OCR requests (usage charges may apply). It does not require Cell 1 or Cell 5 to have run, generate embeddings, or modify data. The displayed text is fresh OCR output, not historical per-image provenance. Change SAMPLE_OFFSET to inspect additional groups.

```python
# Run only with workspace approval; at most three managed OCR requests.
SAMPLE_OFFSET = 0
ALLOW_SAMPLE_OCR = True
if not ALLOW_SAMPLE_OCR:
    raise RuntimeError("Sample OCR is not enabled.")

def run_ocr_audit():
    import ast, base64, html, json, math, re
    from contextlib import closing
    from dataclasses import dataclass, field
    from io import BytesIO
    from pathlib import PurePosixPath
    from html.parser import HTMLParser
    from databricks.sdk import WorkspaceClient
    import pymupdf as fitz

    INPUT_DIR = "/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents"
    JSON_PATH = globals().get("RECOVERED_CHUNKS_PATH", "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks_pilot_001_recovered.json")

    def words(x):
        return "" if x is None else str(x).strip()

    @dataclass
    class Chunk:
        name: str
        section: str
        pages: list = field(default_factory=list)
        content: list = field(default_factory=list)
        tables: list = field(default_factory=list)
        images: list = field(default_factory=list)
        metadata: dict = field(default_factory=dict)
        extra: dict = field(default_factory=dict)
        unreadable_image_refs: list = field(default_factory=list, repr=False)
        image_format_reviews: list = field(default_factory=list, repr=False)

        def add(self, value):
            value = words(value)
            if value:
                self.content.append(value)

        def table(self, rows, **attributes):
            rows = [list(row) for row in rows]
            self.tables.append(dict(data=rows, **attributes))
            if not rows:
                return
            # Preserve even single-row/headerless tables; don't assume every first row is a header.
            header = [words(v) for v in rows[0]]
            self.add(" | ".join(x for x in header if x))
            for row in rows[1:]:
                self.add(" | ".join(
                    f"{header[i] if i < len(header) and header[i] else 'Column '+str(i+1)}: {words(v)}"
                    for i, v in enumerate(row) if words(v)))

        def wire(self):
            if not self.content or not any(words(x) for x in self.content):
                raise ValueError(f"No searchable text: {self.name} / {self.section} / {self.pages}")
            record = dict(section=self.section, pages=self.pages, content=self.content,
                          tables=self.tables, images=self.images,
                          document_metadata={**self.metadata, "document_name": self.name}, **self.extra)
            if self.image_format_reviews:
                record["image_format_reviews"] = list(self.image_format_reviews)
            return record

    class ImageFormatRejected(ValueError):
        """Only a specific input image is unsupported; never an OCR service outage."""

    def normalized_ocr_image(blob):
        """Decode actual raster bytes, validate dimensions, encode a bounded RGB PNG."""
        from PIL import Image, ImageOps, UnidentifiedImageError
        import warnings
        if not blob:
            raise ImageFormatRejected("empty image bytes")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(blob)) as image:
                    if image.format in {"WMF", "EMF", "EPS", "PDF"}:
                        raise ImageFormatRejected(f"{image.format} vector image requires a supported renderer")
                    w, h = image.size
                    if min(w, h) <= 0 or w*h > 50_000_000:
                        raise ImageFormatRejected(f"image dimensions outside decode limit: {w}x{h}")
                    if getattr(image, "n_frames", 1) != 1:
                        raise ImageFormatRejected("multi-frame image requires manual review")
                    image.load()  # Force decoding before submitting anything to OCR.
                    image = ImageOps.exif_transpose(image)
                    scale = min(1, 8192/max(image.size), math.sqrt(16_000_000/(image.width*image.height)))
                    if scale < 1:
                        image.thumbnail((max(1,int(image.width*scale)),max(1,int(image.height*scale))),
                                        Image.Resampling.LANCZOS)
                    rgba = image.convert("RGBA")
                    rgb = Image.new("RGB", rgba.size, "white")
                    rgb.paste(rgba, mask=rgba.getchannel("A"))
                    out = BytesIO()
                    rgb.save(out, format="PNG")
                    return out.getvalue()
        except ImageFormatRejected:
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
                Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise ImageFormatRejected(f"invalid or unsupported image: {type(exc).__name__}: {exc}") from exc

    def check_ocr_status(data):
        errors = data.get("error_status")
        if not errors:
            return
        # The parser may return per-page error objects. Do not swallow mixed or unknown failures.
        if isinstance(errors,list) and all(
                isinstance(e,dict) and isinstance(e.get("error_message"),str)
                and e["error_message"].strip().casefold().startswith("unsupported file format:")
                for e in errors):
            raise ImageFormatRejected(f"parser rejected normalized image: {errors}")
        raise RuntimeError(str(errors))

    def image_text(chunk, ref, blob, recognize):
        chunk.images.append(ref)
        try:
            text = words(recognize(blob))
        except ImageFormatRejected as exc:
            chunk.unreadable_image_refs.append(ref)
            reason = str(exc)
            chunk.image_format_reviews.append({"document_name":chunk.name,"reference":ref,"reason":reason})
            print(f"WARNING: Image format rejected; manual review required: {chunk.name} / {ref}. "
                  f"Reason: {reason}. Continuing with searchable document text.", flush=True)
            return
        except Exception as exc:
            raise RuntimeError(f"OCR failed for {chunk.name} / {ref}: {exc}") from exc
        if text:
            chunk.add(text)
        else:
            chunk.unreadable_image_refs.append(ref)
            print(f"WARNING: OCR returned no readable text for {chunk.name} / {ref}. "
                  "Review the original region if it contains important information.", flush=True)

    def pdf_image_text(chunk, page, region, ref, recognize, stats=None):
        """Render only the visible image area; OCR errors are not rendering errors."""
        import pymupdf as fitz

        def review(reason):
            chunk.images.append(ref)
            chunk.unreadable_image_refs.append(ref)
            if stats is not None:
                stats.pdf_render_skipped += 1
            print(f"WARNING: PDF region not rendered; OCR not attempted: {ref}. "
                  f"Reason: {reason}. Review the original region.", flush=True)

        if not all(map(math.isfinite, region)) or region.is_empty or region.is_infinite:
            return review("invalid source rectangle")
        clip = (region * page.rotation_matrix) & page.rect
        if clip.is_empty or not all(map(math.isfinite, clip)):
            return review("region does not intersect this page")

        # Bound the raster before allocating it, leaving room for outward pixel rounding.
        w, h = clip.width, clip.height
        dpi = min(200, int(72 * min(8190 / w, 8190 / h, 3998 / math.sqrt(w * h))))
        if dpi < 1:
            return review("area exceeds raster size limit even at 1 DPI")
        reason = "empty or oversized raster"
        for resolution in dict.fromkeys((dpi, max(1, dpi // 2))):
            extent = (clip * fitz.Matrix(resolution / 72, resolution / 72)).irect
            if not (0 < extent.width <= 8192 and 0 < extent.height <= 8192
                    and extent.width * extent.height <= 16_000_000):
                continue
            pix = None
            try:
                pix = page.get_pixmap(clip=clip, dpi=resolution)
                if not (0 < pix.width <= 8192 and 0 < pix.height <= 8192
                        and pix.width * pix.height <= 16_000_000):
                    continue
                png = pix.tobytes("png")
            except Exception as exc:
                if "invalid bandwriter header dimensions/setup" not in str(exc).lower():
                    raise RuntimeError(f"PDF render failed for {ref} at {resolution} DPI: {exc}") from exc
                reason = f"{type(exc).__name__} at {resolution} DPI: {exc}"
                continue
            finally:
                pix = None
            if resolution < 200:
                print(f"PDF region rendered at {resolution} DPI: {ref}", flush=True)
            image_text(chunk, ref, png, recognize)
            return
        review(reason)

    class TableText(HTMLParser):
        def __init__(self):
            super().__init__(); self.parts=[]
        def handle_data(self,data):
            self.parts.append(data)
        def handle_endtag(self,tag):
            if tag in ("td","th"): self.parts.append(" | ")
            if tag=="tr": self.parts.append("\n")

    class DatabricksIO:
        def __init__(self, client, spark, endpoint):
            self.client,self.spark,self.endpoint=client,spark,endpoint

        def ocr(self,blob):
            from pyspark.sql import functions as F
            blob = normalized_ocr_image(blob)
            # Do not pass arbitrary document text into SQL.
            raw=self.spark.createDataFrame([(bytearray(blob),)],"content binary").select(
                F.expr("CAST(ai_parse_document(content) AS STRING)").alias("j")).first().j
            data=json.loads(raw)
            check_ocr_status(data)
            items=[]
            for e in data["document"]["elements"]:
                value=words(e.get("content"))
                if not value: continue
                if e["type"]=="table":
                    parser=TableText(); parser.feed(value); value="".join(parser.parts).strip()
                if e["type"]!="figure": items.append(value)
            return "\n".join(items)

    def pdf_image_samples(payload):
        seen = set()
        for c in payload["chunks"]:
            name = c["document_metadata"]["document_name"]
            rel = PurePosixPath(name)
            if rel.is_absolute() or ".." in rel.parts or rel.suffix.lower() != ".pdf":
                continue
            for ref in c.get("images", []):
                if not isinstance(ref, str):
                    continue
                m = re.fullmatch(re.escape(name) + r"#page=(\d+)&bbox=(\([^()]+\))", ref)
                if not m or ref in seen:
                    continue
                try:
                    box = ast.literal_eval(m.group(2))
                    if len(box) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in box):
                        continue
                except (ValueError, SyntaxError, TypeError, OverflowError):
                    continue
                seen.add(ref)
                yield c, name, int(m.group(1)), box, ref

    files = WorkspaceClient().files
    with closing(files.download(JSON_PATH).contents) as f:
        payload = json.load(f)
    samples = list(pdf_image_samples(payload))
    print(f"PDF image references available: {len(samples)}")

    audit_io = DatabricksIO(WorkspaceClient(), spark, "databricks-bge-large-en")
    sample_start = SAMPLE_OFFSET

    for saved_chunk, name, page_number, bbox, ref in samples[sample_start:sample_start + 3]:
        captured = {}
        audit_chunk = Chunk(name, "OCR-only sample")

        def recognize_sample(blob):
            captured["image"] = blob
            return audit_io.ocr(blob)

        try:
            with closing(audit_io.client.files.download(INPUT_DIR + "/" + name).contents) as f:
                pdf = f.read()
            with fitz.open(stream=pdf, filetype="pdf") as doc:
                pdf_image_text(audit_chunk, doc[page_number - 1], fitz.Rect(bbox), ref, recognize_sample)
            ocr_text = "\n".join(audit_chunk.content)
            if audit_chunk.image_format_reviews:
                status = "Image format rejected: " + audit_chunk.image_format_reviews[0]["reason"]
            elif ocr_text:
                status = "OCR returned readable text"
                status += " | Exact text block in saved chunk: " + str(ocr_text in saved_chunk["content"])
            elif "image" in captured:
                status = "OCR returned no readable text"
            else:
                status = "Image region could not be rendered; OCR not attempted"
        except Exception as exc:
            ocr_text = ""
            status = "Sample failed: " + str(exc)

        encoded = base64.b64encode(captured.get("image", b"")).decode("ascii")
        image_html = (f'<img src="data:image/png;base64,{encoded}" style="max-width:100%;height:auto">'
                      if encoded else "<p>Image unavailable</p>")
        displayHTML(f"""
        <h4>{html.escape(ref)}</h4>
        <p>{html.escape(status)}</p>
        <div style="display:flex;gap:16px;align-items:flex-start">
          <div style="width:50%;min-width:0;border:1px solid #bfc8d2;padding:10px;box-sizing:border-box">
            <strong>Image submitted to OCR</strong><br>{image_html}
          </div>
          <div style="width:50%;min-width:0;border:1px solid #bfc8d2;padding:10px;box-sizing:border-box">
            <strong>Fresh OCR result for this image only</strong>
            <pre style="white-space:pre-wrap;overflow-wrap:anywhere;max-height:550px;overflow:auto">{html.escape(ocr_text or "(No OCR text)")}</pre>
          </div>
        </div>""")

run_ocr_audit()
```


## Cell 7: Verify Gold Delta SQL table creation

This standalone diagnostic creates a one-row scratch Delta table using SQL, avoiding the unsupported errorifexists DataFrame write mode. It does not modify existing tables, chunks or embeddings. The randomly named scratch test table is retained so its contents can be inspected.

```python
from uuid import uuid4

table = f"wholesale_gold_rag_dev.rag_solution.scratch_write_test_{uuid4().hex[:8]}"
spark.sql(f"CREATE TABLE {table} USING DELTA AS SELECT 1 AS test_id")
print("Scratch table:", table)
display(spark.table(table))
```


## Cell 8: Validate the corrected Delta writer with the actual output schema

Standalone, one synthetic row only. This checks the same DataFrame-to-temporary-view-to-Delta SQL path and typed columns used by the corrected ingestion code. It makes no OCR or embedding calls. A newly named scratch table is retained for inspection.

```python
import json
import re
from uuid import uuid4

def create_gold_delta(spark, rows, table):
    # Use SQL CTAS: this Serverless workspace supports CREATE TABLE, not errorifexists.
    from uuid import uuid4
    if not re.fullmatch(r"[a-zA-Z_]\w*\.[a-zA-Z_]\w*\.scratch_\w+", table):
        raise ValueError("Expected catalog.schema.scratch_<new_run>")
    if not rows:
        raise ValueError("Refusing empty Delta write")
    if spark.catalog.tableExists(table):
        raise FileExistsError(table)
    quoted_table = ".".join(f"{chr(96)}{part}{chr(96)}" for part in table.split("."))
    view = "alarm_delta_input_" + uuid4().hex
    frame = spark.createDataFrame(rows, "chunk_number long, chunk_json string, embedding array<float>")
    frame.createOrReplaceTempView(view)
    try:
        # No REPLACE and no IF NOT EXISTS: a collision must fail, never overwrite or append.
        spark.sql(f"CREATE TABLE {quoted_table} USING DELTA AS SELECT chunk_number, chunk_json, embedding FROM {view}").collect()
    finally:
        spark.catalog.dropTempView(view)
    from pyspark.sql import functions as F
    snap = spark.table(table)
    result = snap.agg(F.count("*"), F.countDistinct("chunk_number"), F.count("embedding"),
                      F.min(F.size("embedding")), F.max(F.size("embedding"))).first()
    n = len(rows)
    d = len(rows[0][2])
    if tuple(result) != (n,n,n,d,d):
        raise RuntimeError("Reject scratch table: persisted parity failed")
    return n

test_table = f"wholesale_gold_rag_dev.rag_solution.scratch_delta_schema_test_{uuid4().hex[:8]}"
test_rows = [(0, json.dumps({"content":["Test chunk"]}), [0.25, 0.5, 0.75])]
assert create_gold_delta(spark, test_rows, test_table) == 1
print("PASS - Gold Delta table created with the actual chunk and embedding schema:", test_table)
spark.table(test_table).printSchema()
display(spark.table(test_table))
```


## Cell 9: Recover Gold Delta table from the saved 6,160 chunks (no OCR rerun)

Run only after Cell 8 succeeds and managed embedding usage is approved. The prior run saved chunks but not embedding vectors, so embeddings must be regenerated using the same endpoint. Progress is checkpointed in scratch files after every 100 vectors; rerunning resumes from validated checkpoints. All output names remain under scratch. No existing Gold table is replaced or appended to. Review the three image-format issues separately before production promotion.

```python
import hashlib
import json
import math
import re
from contextlib import closing
from io import BytesIO
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound

SOURCE_JSON = "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks_pilot_001_recovered.json"
TARGET_TABLE = "wholesale_gold_rag_dev.rag_solution.scratch_embedded_chunks_pilot_001_recovered"
ENDPOINT = "databricks-bge-large-en"
EXPECTED_CHUNKS = 6160
BATCH_SIZE = 100

def create_gold_delta(spark, rows, table):
    # Use SQL CTAS: this Serverless workspace supports CREATE TABLE, not errorifexists.
    from uuid import uuid4
    if not re.fullmatch(r"[a-zA-Z_]\w*\.[a-zA-Z_]\w*\.scratch_\w+", table):
        raise ValueError("Expected catalog.schema.scratch_<new_run>")
    if not rows:
        raise ValueError("Refusing empty Delta write")
    if spark.catalog.tableExists(table):
        raise FileExistsError(table)
    quoted_table = ".".join(f"{chr(96)}{part}{chr(96)}" for part in table.split("."))
    view = "alarm_delta_input_" + uuid4().hex
    frame = spark.createDataFrame(rows, "chunk_number long, chunk_json string, embedding array<float>")
    frame.createOrReplaceTempView(view)
    try:
        # No REPLACE and no IF NOT EXISTS: a collision must fail, never overwrite or append.
        spark.sql(f"CREATE TABLE {quoted_table} USING DELTA AS SELECT chunk_number, chunk_json, embedding FROM {view}").collect()
    finally:
        spark.catalog.dropTempView(view)
    from pyspark.sql import functions as F
    snap = spark.table(table)
    result = snap.agg(F.count("*"), F.countDistinct("chunk_number"), F.count("embedding"),
                      F.min(F.size("embedding")), F.max(F.size("embedding"))).first()
    n = len(rows)
    d = len(rows[0][2])
    if tuple(result) != (n,n,n,d,d):
        raise RuntimeError("Reject scratch table: persisted parity failed")
    return n

def recover_gold_embeddings(spark, client):
    if spark.catalog.tableExists(TARGET_TABLE):
        raise FileExistsError(f"{TARGET_TABLE} already exists; inspect it before any further write.")
    with closing(client.files.download(SOURCE_JSON).contents) as f:
        raw = f.read()
    source_hash = hashlib.sha256(raw).hexdigest()
    payload = json.loads(raw)
    chunks = payload.get("chunks")
    if not isinstance(chunks, list) or len(chunks) != EXPECTED_CHUNKS:
        raise ValueError(f"Expected {EXPECTED_CHUNKS} recovered chunks; refusing a partial input.")
    if any(not isinstance(c, dict) or not isinstance(c.get("content"), list)
           or not all(isinstance(t, str) for t in c["content"])
           or not any(t.strip() for t in c["content"]) for c in chunks):
        raise ValueError("Invalid or empty searchable chunk content")

    checkpoint_dir = ("/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/scratch/"
                      f"pilot_001_vectors_{source_hash[:16]}")
    client.files.create_directory(checkpoint_dir)
    rows = []
    dimension = None
    def validated_vector(vector):
        nonlocal dimension
        vec = [float(v) for v in vector]
        if not vec or not all(math.isfinite(v) and abs(v) <= 3.4028234e38 for v in vec):
            raise ValueError("Invalid or empty float32 vector")
        if not any(vec) or (dimension is not None and len(vec) != dimension):
            raise ValueError("Zero vector or inconsistent dimension")
        dimension = len(vec)
        return vec

    for start in range(0, len(chunks), BATCH_SIZE):
        stop = min(start + BATCH_SIZE, len(chunks))
        checkpoint = f"{checkpoint_dir}/vectors_{start:05d}_{stop:05d}.json"
        try:
            with closing(client.files.download(checkpoint).contents) as saved:
                record = json.load(saved)
        except NotFound:
            vectors = []
            for i in range(start, stop):
                text = "\n".join(chunks[i]["content"])
                response = client.serving_endpoints.query(name=ENDPOINT, input=text)
                if not response.data or len(response.data) != 1:
                    raise ValueError(f"Expected one embedding result for chunk {i}")
                vectors.append(validated_vector(response.data[0].embedding))
            record = dict(source_hash=source_hash, endpoint=ENDPOINT, start=start, stop=stop, vectors=vectors)
            encoded = json.dumps(record, allow_nan=False).encode()
            client.files.upload(checkpoint, BytesIO(encoded), overwrite=False)
            with closing(client.files.download(checkpoint).contents) as saved:
                if saved.read() != encoded:
                    raise IOError(f"Checkpoint readback mismatch: {checkpoint}")
        else:
            if (record.get("source_hash"), record.get("endpoint"), record.get("start"), record.get("stop")) != (source_hash, ENDPOINT, start, stop):
                raise ValueError(f"Checkpoint metadata mismatch: {checkpoint}")
            vectors = record.get("vectors")
            if not isinstance(vectors, list) or len(vectors) != stop - start:
                raise ValueError(f"Checkpoint vector count mismatch: {checkpoint}")
            vectors = [validated_vector(v) for v in vectors]

        rows.extend((i, json.dumps(chunks[i], ensure_ascii=False), vectors[i-start]) for i in range(start, stop))
        print(f"Embeddings ready: {stop}/{len(chunks)}", flush=True)

    if len(rows) != len(chunks):
        raise RuntimeError("Refusing partial Gold table")
    count = create_gold_delta(spark, rows, TARGET_TABLE)
    print(f"PASS - {count} chunks and embeddings persisted to {TARGET_TABLE}")

recover_gold_embeddings(spark, WorkspaceClient())
```



## Cell 10: Validate Vector Search synchronization and query the recovered Gold table

Run first with ENDPOINT_NAME empty to validate the 6,160 source rows and list existing Vector Search endpoints (read-only). Enter an approved existing STANDARD endpoint name and rerun to create a separate triggered Delta Sync scratch index. Creating an index and its initial sync may incur costs; only run that step with workspace approval. This enables change data feed only on the recovered scratch source if needed. It does not create an endpoint, overwrite an index, regenerate embeddings, or change the production table. The search test uses a stored vector directly. References: [Azure Databricks AI Search setup](https://learn.microsoft.com/en-us/azure/databricks/ai-search/create-ai-search) and [Databricks SDK Vector Search indexes](https://databricks-sdk-py.readthedocs.io/en/stable/workspace/vectorsearch/vector_search_indexes.html).

```python
import time
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound
from databricks.sdk.service.vectorsearch import (
    DeltaSyncVectorIndexSpecRequest, EmbeddingVectorColumn,
    PipelineType, VectorIndexType
)
from pyspark.sql import functions as F

SOURCE_TABLE = "wholesale_gold_rag_dev.rag_solution.scratch_embedded_chunks_pilot_001_recovered"
INDEX_NAME = "wholesale_gold_rag_dev.rag_solution.scratch_embedded_chunks_pilot_001_recovered_idx"
ENDPOINT_NAME = ""  # Fill in one approved existing ONLINE STANDARD endpoint after discovery.

def test_vector_search(spark, client):
    source = spark.table(SOURCE_TABLE)
    stats = source.agg(F.count("*"), F.countDistinct("chunk_number"), F.count("embedding"),
                       F.min(F.size("embedding")), F.max(F.size("embedding"))).first()
    count, distinct, vectors, min_dim, max_dim = stats
    if not (count == distinct == vectors == 6160 and min_dim == max_dim and min_dim > 0):
        raise ValueError(f"Unexpected Gold table counts/dimensions: {tuple(stats)}")
    print(f"Gold table verified: {count} chunks, {min_dim}-dimension embeddings")

    endpoints = list(client.vector_search_endpoints.list_endpoints())
    print("Existing Vector Search endpoints:")
    for endpoint in endpoints:
        print(endpoint.name, endpoint.endpoint_type, endpoint.endpoint_status.state if endpoint.endpoint_status else "Unknown")
    if not ENDPOINT_NAME:
        print("Read-only check complete. Set ENDPOINT_NAME to an approved ONLINE STANDARD endpoint and rerun to test sync.")
        return
    selected = next((e for e in endpoints if e.name == ENDPOINT_NAME), None)
    if selected is None:
        raise ValueError("Selected endpoint was not found; no endpoint was created.")
    def enum_value(value):
        return getattr(value, "value", value)
    if enum_value(selected.endpoint_type) != "STANDARD" or not selected.endpoint_status or enum_value(selected.endpoint_status.state) != "ONLINE":
        raise ValueError("Select an ONLINE STANDARD endpoint for this test.")

    try:
        idx = client.vector_search_indexes.get_index(INDEX_NAME)
    except NotFound:
        # Only the fixed recovered scratch table may be altered by this diagnostic.
        spark.sql(f"ALTER TABLE {SOURCE_TABLE} SET TBLPROPERTIES (delta.enableChangeDataFeed = true)").collect()
        idx = client.vector_search_indexes.create_index(
            name=INDEX_NAME,
            endpoint_name=ENDPOINT_NAME,
            primary_key="chunk_number",
            index_type=VectorIndexType.DELTA_SYNC,
            delta_sync_index_spec=DeltaSyncVectorIndexSpecRequest(
                source_table=SOURCE_TABLE,
                pipeline_type=PipelineType.TRIGGERED,
                embedding_vector_columns=[EmbeddingVectorColumn(name="embedding", embedding_dimension=int(min_dim))]
            )
        )
        print("Created scratch Delta Sync index:", INDEX_NAME)
    else:
        spec = idx.delta_sync_index_spec
        if (idx.endpoint_name != ENDPOINT_NAME or idx.primary_key != "chunk_number" or not spec
            or spec.source_table != SOURCE_TABLE or enum_value(spec.pipeline_type) != "TRIGGERED"
            or [(v.name, v.embedding_dimension) for v in (spec.embedding_vector_columns or [])] != [("embedding", int(min_dim))]):
            raise ValueError("Existing index does not match the expected scratch configuration.")
        print("Reusing matching scratch index:", INDEX_NAME)

    # Creation starts the initial sync. A later rerun checks the same index; never creates another.
    deadline = time.monotonic() + 300
    while True:
        idx = client.vector_search_indexes.get_index(INDEX_NAME)
        status = idx.status
        state = enum_value(getattr(status, "detailed_state", None))
        indexed_count = getattr(status, "indexed_row_count", None)
        print(f"Index state: {state}, ready: {getattr(status, 'ready', None)}, indexed: {indexed_count}/{count}", flush=True)
        if "FAILED" in str(state).upper() or getattr(status, "failed_status", None):
            raise RuntimeError(f"Index sync failed: {getattr(status, 'message', state)}")
        if status and status.ready and indexed_count == count:
            break
        if time.monotonic() >= deadline:
            print("Initial sync is still pending. Rerun this cell later using the same endpoint; it will reuse the index.")
            return
        time.sleep(15)

    sample = source.select("chunk_number", "embedding").orderBy("chunk_number").first()
    response = client.vector_search_indexes.query_index(
        index_name=INDEX_NAME,
        columns=["chunk_number", "chunk_json"],
        query_vector=list(sample.embedding),
        num_results=5
    )
    results = response.result.data_array if response.result else None
    if not results:
        raise RuntimeError("Index is ready but returned no search results.")
    print(f"PASS: {indexed_count} indexed chunks; vector query returned {len(results)} results.")
    print("Query chunk:", sample.chunk_number)
    print("Returned chunk IDs:", [row[0] for row in results])

test_vector_search(spark, WorkspaceClient())
```

