# Load and embed chunks

Run these as two separate cells in the same Databricks notebook.

## Cell 1 — load chunks

```python
import json
from databricks.sdk import WorkspaceClient

chunks_path = (
    "/Volumes/wholesale_gold_rag_dev/rag_solution/"
    "chunk_data/output/chunks.json"
)

client = WorkspaceClient()
response = client.files.download(chunks_path)
data = json.loads(response.contents.read().decode("utf-8"))

# The team's sample uses a "chunks" key.
chunks = data["chunks"]

print(f"Successfully loaded {len(chunks)} chunks.")
print("First chunk fields:", list(chunks[0].keys()) if chunks else "No chunks found")
```

## Cell 2 — create embeddings

```python
endpoint = "databricks-bge-large-en"
embedded_chunks = []

for number, chunk in enumerate(chunks, start=1):
    content = chunk.get("content", "")

    # Some chunks contain a list of text sections.
    if isinstance(content, list):
        content = "\n".join(str(part) for part in content)

    if not isinstance(content, str) or not content.strip():
        print(f"Skipped chunk {number}: no text")
        continue

    response = client.serving_endpoints.query(
        name=endpoint,
        input=content,
    )

    if not response.data or not response.data[0].embedding:
        raise ValueError(f"No embedding returned for chunk {number}")

    embedded_chunks.append({
        **chunk,
        "embedding": response.data[0].embedding,
    })

    print(f"Embedded {len(embedded_chunks)} of {len(chunks)} chunks")

print(f"Finished. Created {len(embedded_chunks)} embeddings.")
```

## Cell 3 — save to a Gold Delta table

Run this after cells 1 and 2. It creates the table if needed and appends each full chunk and its embedding to an existing compatible table. Change the table name if your team provides one. Running it again adds duplicate rows.

```python
from pyspark.sql import SparkSession
import json

gold_table = "wholesale_gold_rag_dev.rag_solution.embedded_chunks_dev"

if not embedded_chunks:
    raise ValueError("No embeddings to save. Run cell 2 first.")

rows = []
for index, chunk in enumerate(embedded_chunks):
    chunk_data = {key: value for key, value in chunk.items() if key != "embedding"}
    rows.append((
        index,
        json.dumps(chunk_data, ensure_ascii=False),
        [float(value) for value in chunk["embedding"]],
    ))

spark = SparkSession.builder.getOrCreate()
df = spark.createDataFrame(
    rows,
    "chunk_number long, chunk_json string, embedding array<float>",
)
df.write.format("delta").mode("append").saveAsTable(gold_table)

print(f"Saved {len(rows)} embedded chunks to {gold_table}")
```

This cell needs permission to create a table and working access to the Gold managed storage. `chunk_json` retains the original chunk text and metadata. A subsequent indexing step will need a stable unique ID and the text and filter metadata exposed as columns.

## Cell 4 — inspect chunks with empty content

This standalone cell loads the sample again and prints each chunk whose `content` is missing or empty. The displayed chunk number is its position in the JSON file, starting at 1.

```python
import json
from databricks.sdk import WorkspaceClient

path = "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks.json"

response = WorkspaceClient().files.download(path)
data = json.loads(response.contents.read().decode("utf-8"))
chunks = data["chunks"]

empty_chunks = []
for number, chunk in enumerate(chunks, start=1):
    content = chunk.get("content")
    if isinstance(content, list):
        content = "\n".join(str(part) for part in content if part is not None)
    if not isinstance(content, str) or not content.strip():
        empty_chunks.append((number, chunk))

print(f"Total chunks: {len(chunks)}")
print(f"Empty or missing content: {len(empty_chunks)}")

for number, chunk in empty_chunks:
    print(f"\nChunk {number}: {chunk}")
```

## Cell 5 — summarize chunks with empty content

This standalone cell counts chunks with empty `content` by table/image category and source document type. The counts are chunks, not documents.

```python
import json
from collections import Counter
from pathlib import PurePosixPath
from databricks.sdk import WorkspaceClient

path = (
    "/Volumes/wholesale_gold_rag_dev/rag_solution/"
    "chunk_data/output/chunks.json"
)

response = WorkspaceClient().files.download(path)
data = json.loads(response.contents.read().decode("utf-8"))
chunks = data["chunks"]

categories = Counter()
document_types = Counter()

for chunk in chunks:
    content = chunk.get("content")
    if isinstance(content, list):
        content = "\n".join(str(part) for part in content if part is not None)

    if isinstance(content, str) and content.strip():
        continue

    has_tables = bool(chunk.get("tables"))
    has_images = bool(chunk.get("images"))

    if has_tables and has_images:
        categories["Tables and images"] += 1
    elif has_tables:
        categories["Tables only"] += 1
    elif has_images:
        categories["Images only"] += 1
    else:
        categories["Neither tables nor images"] += 1

    metadata = chunk.get("document_metadata") or {}
    filename = metadata.get("document_name") or metadata.get("file_location") or ""
    extension = PurePosixPath(str(filename)).suffix.lower()

    type_name = {
        ".pdf": "PDF",
        ".xlsx": "Excel workbook",
        ".xlsm": "Excel workbook",
        ".docx": "Word",
        ".pptx": "PowerPoint",
    }.get(extension, extension or "Unknown")

    document_types[type_name] += 1

print(f"Total chunks: {len(chunks)}")
print(f"Chunks with empty content: {sum(categories.values())}")

print("\nEmpty content by category:")
for name in ("Tables only", "Images only", "Tables and images", "Neither tables nor images"):
    print(f"  {name}: {categories[name]}")

print("\nEmpty content by source document type:")
for name, count in sorted(document_types.items()):
    print(f"  {name}: {count}")
```
