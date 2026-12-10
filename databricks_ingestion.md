# Bronze-to-Gold document ingestion

Save the Python block as `ingest_documents.py` and run it as a Databricks Python script task. Install `databricks-sdk`, `openpyxl`, `python-docx`, `python-pptx`, and `pymupdf` in the task environment. Set `EMBEDDING_ENDPOINT` to your approved text embedding endpoint and use the same model for retrieval. The job identity needs Bronze volume read access, permission to query the endpoint, and permission to create or replace data in the dedicated Gold table.

The extraction follows the project handoff: Excel uses cached values with first-row headers and row metadata, PowerPoint reads slide text and tables including grouped shapes, and Word uses the direct DOCX extraction that passed in the dev notebook. PDFs use their embedded text. Image-only content requires a separate OCR step. This implementation builds a full dev snapshot each run. A file or embedding failure stops the job before it replaces Gold. Run only one instance at a time.

```python
from collections import Counter
from hashlib import sha256
from math import isfinite
import json
from pathlib import Path
import textwrap

from databricks.sdk import WorkspaceClient
from docx import Document
import fitz
from openpyxl import load_workbook
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pyspark.sql import SparkSession


# 1. Configure the source, destination, and embedding model.

BRONZE = Path(
    "/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/"
    "rttrading_operations_files/Gen Dispatch Documents"
)
GOLD_TABLE = "wholesale_gold_rag_dev.rag_solution.document_chunks_dev"
EMBEDDING_ENDPOINT = "SET_EMBEDDING_ENDPOINT"
BATCH_SIZE = 16
MAX_CHARS = 800

EXCEL_FIELDS = {
    "name of alarm": "alarm_name",
    "alarm text/description": "description",
    "condition logic": "condition_logic",
}


# 2. Extract text and its location within the document.

def table_lines(table):
    for row in table.rows:
        values = [cell.text.strip() for cell in row.cells]
        if any(values):
            yield " | ".join(values)


def word_sections(path):
    with path.open("rb") as file:
        doc = Document(file)
    lines = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        lines.extend(table_lines(table))
    yield "Body", "\n".join(lines), {}


def excel_sections(path):
    with path.open("rb") as file:
        workbook = load_workbook(file, data_only=True, read_only=True)
        try:
            for sheet in workbook.worksheets:
                rows = sheet.iter_rows(values_only=True)
                headers = next(rows, ())
                for number, row in enumerate(rows, start=2):
                    lines, fields = [], {}
                    for column, value in enumerate(row, start=1):
                        if value is None or not str(value).strip():
                            continue
                        raw = headers[column - 1] if column <= len(headers) else None
                        header = (str(raw).strip() if raw is not None else "") or f"Column_{column}"
                        lines.append(f"{header}: {value}")
                        field = EXCEL_FIELDS.get(header.casefold())
                        if field:
                            fields[field] = str(value)
                    if lines:
                        yield (
                            f"{sheet.title}, row {number}",
                            "\n".join(lines),
                            {"sheet": sheet.title, "row": number, **fields},
                        )
        finally:
            workbook.close()


def iter_shapes(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from iter_shapes(shape.shapes)
        else:
            yield shape


def powerpoint_sections(path):
    with path.open("rb") as file:
        deck = Presentation(file)
        for number, slide in enumerate(deck.slides, start=1):
            title_shape = slide.shapes.title
            title = title_shape.text.strip() if title_shape is not None else ""
            lines = []
            for shape in iter_shapes(slide.shapes):
                if shape.has_text_frame and shape.text_frame.text.strip():
                    lines.append(shape.text_frame.text.strip())
                if shape.has_table:
                    lines.extend(table_lines(shape.table))
            yield f"Slide {number}", "\n".join(lines), {"slide": number, "title": title}


def pdf_sections(path):
    with fitz.open(stream=path.read_bytes(), filetype="pdf") as pdf:
        for number, page in enumerate(pdf, start=1):
            yield f"Page {number}", page.get_text(sort=True), {"page": number}


EXTRACTORS = {
    ".docx": word_sections,
    ".xlsx": excel_sections,
    ".xlsm": excel_sections,
    ".pptx": powerpoint_sections,
    ".pdf": pdf_sections,
}


# 3. Chunk text and attach source metadata.

def build_records():
    records = []
    document_counts = Counter()
    for path in sorted(BRONZE.rglob("*")):
        suffix = path.suffix.lower()
        if suffix not in EXTRACTORS or path.name.startswith("~$") or not path.is_file():
            continue

        first_record = len(records)
        relative_path = path.relative_to(BRONZE).as_posix()
        try:
            for section, content, details in EXTRACTORS[suffix](path):
                for part in textwrap.wrap(content, width=MAX_CHARS):
                    ordinal = len(records) - first_record
                    record_key = f"{relative_path}:{ordinal}"
                    records.append({
                        "chunk_id": sha256(record_key.encode("utf-8")).hexdigest(),
                        "document_name": path.name,
                        "source_path": str(path),
                        "document_type": suffix.lstrip("."),
                        "section": section,
                        "chunk_number": ordinal + 1,
                        "content": part,
                        "metadata_json": json.dumps(details, ensure_ascii=False),
                        "embedding_endpoint": EMBEDDING_ENDPOINT,
                    })
        except Exception as exc:
            raise RuntimeError(f"Could not extract {relative_path}") from exc

        if len(records) == first_record:
            raise ValueError(f"No extractable text in {relative_path}")
        document_counts[suffix] += 1

    if not records:
        raise ValueError(f"No supported documents found under {BRONZE}")
    print(f"Loaded {sum(document_counts.values()):,} documents from {BRONZE}")
    for label, extensions in (
        ("Word", (".docx",)),
        ("PDF", (".pdf",)),
        ("Excel", (".xlsx", ".xlsm")),
        ("PowerPoint", (".pptx",)),
    ):
        count = sum(document_counts[extension] for extension in extensions)
        print(f"  {label}: {count:,}")
    return records


# 4. Create embeddings in batches and check the result.

def embed_records(records):
    client = WorkspaceClient()
    dimension = None
    for start in range(0, len(records), BATCH_SIZE):
        batch = records[start:start + BATCH_SIZE]
        response = client.serving_endpoints.query(
            name=EMBEDDING_ENDPOINT,
            input=[row["content"] for row in batch],
        )
        vectors = {item.index: item.embedding for item in (response.data or [])}
        if set(vectors) != set(range(len(batch))) or len(response.data or []) != len(batch):
            raise RuntimeError(f"Incomplete embedding response at chunk offset {start}")

        for index, record in enumerate(batch):
            vector = vectors[index]
            if not vector or any(not isfinite(value) for value in vector):
                raise RuntimeError(f"Invalid embedding for {record['chunk_id']}")
            if dimension is None:
                dimension = len(vector)
            if len(vector) != dimension:
                raise RuntimeError("Embedding dimensions changed during the run")
            record["embedding"] = [float(value) for value in vector]


# 5. Publish the completed snapshot to the dedicated Gold Delta table.

def main():
    if EMBEDDING_ENDPOINT == "SET_EMBEDDING_ENDPOINT":
        raise ValueError("Set EMBEDDING_ENDPOINT before running this job")

    records = build_records()
    embed_records(records)
    spark = SparkSession.builder.getOrCreate()
    schema = (
        "chunk_id string, document_name string, source_path string, "
        "document_type string, section string, chunk_number int, content string, "
        "metadata_json string, embedding_endpoint string, embedding array<float>"
    )
    frame = spark.createDataFrame(records, schema=schema)
    frame.write.format("delta").mode("overwrite").saveAsTable(GOLD_TABLE)
    document_count = len({record["source_path"] for record in records})
    print(f"Saved to Gold Delta table {GOLD_TABLE}")
    print(f"  Source documents represented: {document_count:,}")
    print(f"  Text chunks with source metadata: {len(records):,}")
    print(f"  Embeddings: {len(records):,} ({len(records[0]['embedding']):,} dimensions each)")


if __name__ == "__main__":
    main()
```

[Azure Databricks embedding endpoint reference](https://learn.microsoft.com/azure/databricks/machine-learning/model-serving/query-embedding-models)
