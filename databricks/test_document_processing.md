# test_document_processing

## Cell 1

```python
from pathlib import Path


DOCUMENTS_DIR = Path("/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents/")

for file in sorted(DOCUMENTS_DIR.iterdir()):
    if file.is_file():
        print(file.name)

print("\nTotal files:", sum(1 for f in DOCUMENTS_DIR.iterdir() if f.is_file()))
```

## Cell 2

```python
%pip install pymupdf openpyxl python-pptx pandas python-docx
```

## Cell 3

```python
from pathlib import Path
DOCUMENTS_DIR = Path("/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents/")


OUTPUT_DIR = Path("/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/")
CHUNKS_PATH = Path("/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks.json")
```

## Cell 4

```python
import sys, importlib
APP_ROOT = "/Workspace/Users/z161219@constellation.com/alarm-rag-api"
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)
importlib.invalidate_caches()

from app.convert_docx import process_word_files
word_files = process_word_files()
print(" word files extracted:", len(word_files))
```

## Cell 5

```python
from app.convert_excel import process_excel_files
process_excel_files()
```

## Cell 6

```python
import importlib
import app.extract
import app.extract_pptx
import app.chunk

importlib.reload(app.extract)
importlib.reload(app.extract_pptx)
importlib.reload(app.chunk)

from app.chunk import process_all_documents
all_chunks = process_all_documents()
```

## Cell 7

```python
import json
from databricks.sdk import WorkspaceClient

# Serverless compute gets HTTP 403 from the storage account behind this volume (storage firewall),
# so direct file access (open / dbutils.fs) fails. The Files API reads the file through the control plane instead.
w = WorkspaceClient()
resp = w.files.download(str(CHUNKS_PATH))
data = json.loads(resp.contents.read().decode("utf-8"))
chunks = data["chunks"]

print("total chunks:", len(chunks))
```

## Cell 8

```python
from collections import Counter
print(Counter(
    chunk["document_metadata"]["document_name"].split(".")[-1].lower()
    for chunk in chunks
))
```


## Cell 9

```python
print(json.dumps(chunks[0], indent=2, ensure_ascii=False))
```

## Cell 10

```python
import json
from pathlib import Path
from databricks.sdk import WorkspaceClient

CHUNKS_PATH = Path("/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/chunks.json")

resp = WorkspaceClient().files.download(str(CHUNKS_PATH))
data = json.loads(resp.contents.read().decode("utf-8"))

chunks = data["chunks"]

print("Total chunks:", len(chunks))

for i in range(min(3, len(chunks))):
    print(f"\nCHUNK {i+1}")
    print("Content type:", type(chunks[i].get("content")))
    print("Section:", chunks[i].get("section"))
    print("Tables:", chunks[i].get("tables"))
    print("Metadata:", chunks[i].get("document_metadata"))
```


## Cell 11

```python
%pip install rank-bm25 --index-url https://pypi.org/simple
```

## Cell 12

```python
import importlib
import app.bm25_retriever

importlib.reload(app.bm25_retriever)

from app.bm25_retriever import BM25Retriever
```

## Cell 13

```python
import json
from databricks.sdk import WorkspaceClient

resp = WorkspaceClient().files.download(str(CHUNKS_PATH))
chunks = json.loads(resp.contents.read().decode("utf-8")).get("chunks", [])
retriever = BM25Retriever(chunks)

print("BM25 index created!")
print("Number of indexed chunks:", len(retriever.chunks))
```


## Cell 14

```python
signal = {
    "alarm_name": "ERCOT USBitCoin Curtailment - Wolf Hollow 2",
    "description": "US Bitcoin Curtailment Off",
    "event": "DEVICE CHANGE OF STATE",
    "value": "0",
    "key": "",
    "point_type": "",
    "severity": "1",
    "class": "",
    "group": "",
    "eor_group": "",
    "origin_site": ""
}

# signal = {
#     "alarm_name": "random signal",
#     "description": "arbitary signal detected",
#     "event": "random",
#     "value": "0",
#     "key": "",
#     "point_type": "",
#     "severity": "2",
#     "class": "",
#     "group": "",
#     "eor_group": "",
#     "origin_site": ""
# }

results = retriever.search(signal, top_k=5)

print("\nSearch status:", results["message"])
print(results["results"][0].keys())
print(results["results"][0]["chunk"].keys())
if not results["results"]:
    print("No relevant chunks found.")
else:
    for i, result in enumerate(results["results"], start=1):
        chunk = result["chunk"]
        metadata = chunk.get("document_metadata", {})

        print(f"\nResult {i}")
        print("Document:", metadata.get("document_name"))
        print("File Location:", result["file_location"])
        print("BM25 Score:", result["bm25_score"])
        print("Modified Date:", result["modified_date"])
        print("Procedure:", result["is_procedure"])
        print("Reason:", result["procedure_reasons"])
        print("Section:", chunk.get("section"))
        print("Pages:", chunk.get("pages"))
        print("Content:", chunk.get("content"))
```

## Cell 15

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


## Cell 16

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

## Cell 17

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


## Cell 18

```python
display(spark.table("wholesale_gold_rag_dev.rag_solution.embedded_chunks_dev"))
```

## Cell 19

```python
spark.table("wholesale_gold_rag_dev.rag_solution.embedded_chunks_dev").printSchema()
```

## Cell 20

```python
from pyspark.sql import functions as F
table_name = "wholesale_gold_rag_dev.rag_solution.embedded_chunks_dev"

df = spark.table(table_name)

print("Total rows:", df.count())
print("Distinct chunk numbers:", df.select("chunk_number").distinct().count())
print("Null check numbers:", df.filter(F.col("chunk_number").isNull()).count())
print("Null embeddings:", df.filter(F.col("embedding").isNull()).count())

df.select(F.size("embedding").alias("embedding dimension")).distinct().show()
```

## Cell 21

```python
display(df.select("chunk_number", "chunk_json").limit(3))
```


## Cell 22

```python
from databricks.sdk import WorkspaceClient

client = WorkspaceClient()
```

## Cell 23

```python
import numpy as np

endpoint = "databricks-bge-large-en"

signal = {
    "alarm_name": "ERCOT USBitCoin Curtailment - Wolf Hollow 2",
    "description": "US Bitcoin Curtailment Off",
    "event": "DEVICE CHANGE OF STATE",
    "value": "0",
    "severity": "1",
}

query_text = "\n".join(f"{key}: {value}"
                       for key, value in signal.items()
                       if value)

response = client.serving_endpoints.query(
    name=endpoint,
    input=query_text,
)

query_embedding = np.array(response.data[0].embedding, dtype=np.float32)

print("Embedding dimension:", len(query_embedding))
```

## Cell 24

```python
import numpy as np
import json

df =spark.table("wholesale_gold_rag_dev.rag_solution.embedded_chunks_dev")

rows = df.select(
    "chunk_number",
    "chunk_json",
    "embedding",
).collect()

chunk_embeddings = np.array([row.embedding for row in rows], dtype=np.float32)

query_norm = np.linalg.norm(query_embedding)
chunk_norms = np.linalg.norm(chunk_embeddings, axis=1)

similarities = np.dot(chunk_embeddings, query_embedding) / (chunk_norms * query_norm)

top_indices = np.argsort(similarities)[::-1][:5]

for rank, index in enumerate(top_indices, start=1):
    row = rows[index]
    chunk = json.loads(row["chunk_json"])
    metadata = chunk.get("document_metadata", {})
    print(f"\nResult {rank}")
    print("Document:", metadata.get("document_name"))
    print("Chunk number:", row["chunk_number"])
    print("Content:", chunk.get("content"))
    print("Similarity score:", round(float(similarities[index]), 4))
    print("Section:", chunk.get("section"))
```

## Cell 25

```python
print("BM25 results:")
print(results["results"][0]["chunk"]["document_metadata"])

print("\nSemantic results:")
print(json.loads(rows[top_indices[0]]["chunk_json"])["document_metadata"])
```

## Cell 26

```python
import json

def get_chunk_key(chunk):
    return(
        chunk.get("document_metadata", {}).get("document_name"),
        chunk.get("section"),
        chunk.get("sheet_name"),

    )
```
