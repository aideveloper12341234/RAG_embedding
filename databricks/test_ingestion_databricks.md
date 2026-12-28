# Test the refactored ingestion in Databricks

Use the `test_ingestion` Python notebook with Serverless compute. Paste one code block per cell, in order. No Azure Repos connection, Databricks Job, or separate .env file is required.

## Cell 1 — Install dependencies

```python
%pip install -r "/Workspace/Users/z161219@constellation.com/alarm-rag-api/ingestion_test/databricks/ingestion/requirements.txt"
```

If Databricks asks you to restart Python after installation, do that before Cell 2.

## Cell 2 — Verify imported code and discover available resources (read-only)

```python
from pathlib import Path
import sys
from databricks.sdk import WorkspaceClient

repo = Path("/Workspace/Users/z161219@constellation.com/alarm-rag-api/ingestion_test/databricks")
assert (repo / "ingestion/run.py").is_file(), "Check the imported folder path"
sys.path.insert(0, str(repo))

from ingestion.run import main

client = WorkspaceClient()

spark.sql("SHOW TABLES IN wholesale_ingest_dev.bronze_sharepoint_monarchv1").show(truncate=False)
spark.sql("SHOW TABLES IN wholesale_gold_rag_dev.rag_solution").show(truncate=False)

endpoints = list(client.vector_search_endpoints.list_endpoints())
print("Existing Vector Search endpoints:")
for endpoint in endpoints:
    print(endpoint.name, endpoint.endpoint_type,
          endpoint.endpoint_status.state if endpoint.endpoint_status else "Unknown")
if not endpoints:
    print("No visible endpoints. Ask the infrastructure owner for the approved ONLINE STANDARD endpoint.")
```

## Cell 3 — Check the existing Bronze tracking table and endpoints (read-only)

```python
from databricks.sdk import WorkspaceClient

client = WorkspaceClient()
tracking_table = "wholesale_ingest_dev.bronze_sharepoint_monarchv1.sharepoint_file_state"
spark.sql(f"DESCRIBE TABLE {tracking_table}").show(100, truncate=False)

spark.table(tracking_table).groupBy("incremental_status", "is_active").count().show(truncate=False)

required = {"document_id", "source_version", "path", "acl_json", "arrival_status", "confirmed_deleted"}
actual = set(spark.table(tracking_table).columns)
missing = sorted(required - actual)
print("Missing ingestion manifest columns:", missing)
print("Manifest compatible:", not missing)

endpoints = list(client.vector_search_endpoints.list_endpoints())
print("Visible Vector Search endpoints:")
for endpoint in endpoints:
    print(endpoint.name, endpoint.endpoint_type,
          endpoint.endpoint_status.state if endpoint.endpoint_status else "Unknown")
if not endpoints:
    print("No visible Vector Search endpoints. Full ingestion requires an approved endpoint.")
```

Confirmed on 29 Dec: 237 UNCHANGED and 1 CHANGED active records (238 total). The existing table has source_key, drive_id, item_id, bronze_path, sha256, last_modified, incremental_status and is_active. Reuse those through an approved compatibility view; the table does not expose acl_json. Confirm stable identity, landed-version and confirmed-deletion semantics with the upstream owner; do not infer deletion from is_active alone. Do not supply an invented endpoint.


## Cell 4 — Set the runtime environment and validate configuration

The Bronze and Gold volume paths and BGE settings are from the pilot. Confirm the proposed manifest, Gold/state tables and index with the resource owners. Replace the endpoint placeholder with an approved existing endpoint. Do not use the existing scratch tables for this run.

```python
import os

os.environ.update({
    "BRONZE_ROOT": "/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents",
    "BRONZE_MANIFEST_TABLE": "wholesale_ingest_dev.bronze_sharepoint_monarchv1.rag_document_manifest",
    "GOLD_TABLE": "wholesale_gold_rag_dev.rag_solution.alarm_document_chunks",
    "INGESTION_STATE_TABLE": "wholesale_gold_rag_dev.rag_solution.alarm_ingestion_state",
    "GOLD_ARTIFACT_ROOT": "/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/output/alarm_document_versions",
    "EMBEDDING_ENDPOINT": "databricks-bge-large-en",
    "EMBEDDING_DIMENSION": "1024",
    "EMBEDDING_BATCH_SIZE": "100",
    "INGESTION_RECIPE_VERSION": "v2",
    "VECTOR_SEARCH_ENDPOINT": "<approved-existing-online-standard-endpoint>",
    "VECTOR_SEARCH_INDEX": "wholesale_gold_rag_dev.rag_solution.alarm_document_chunks_index",
    "ALLOW_MANAGED_OCR": "true",
    "MAX_DOCUMENT_BYTES": "104857600",
})

ready_for_ingestion = False
required = {"document_id", "source_version", "path", "acl_json", "arrival_status", "confirmed_deleted"}
manifest_name = os.environ["BRONZE_MANIFEST_TABLE"]
endpoint_name = os.environ["VECTOR_SEARCH_ENDPOINT"]

if endpoint_name.startswith("<"):
    print("STOP: supply the approved existing ONLINE STANDARD Vector Search endpoint.")
elif not any(
    e.name == endpoint_name
    and getattr(e.endpoint_type, "value", e.endpoint_type) == "STANDARD"
    and e.endpoint_status
    and getattr(e.endpoint_status.state, "value", e.endpoint_status.state) == "ONLINE"
    for e in client.vector_search_endpoints.list_endpoints()
):
    print("STOP: the configured endpoint is not a visible ONLINE STANDARD endpoint.")
elif not spark.catalog.tableExists(manifest_name):
    print("STOP: the approved compatible Bronze manifest/view is not available:", manifest_name)
else:
    missing = required - set(spark.table(manifest_name).columns)
    if missing:
        print("STOP: missing manifest columns:", sorted(missing))
    else:
        ready_for_ingestion = main(["--check-config"]) == 0
        print("Configuration ready:", ready_for_ingestion)
```

Stop if the manifest or approved endpoint is missing. The upstream engineer owns the manifest and infrastructure engineer owns endpoint/index provisioning. Do not fabricate ACLs or fallback to production resources.

## Cell 5 — First-time initialization (only if new table creation is approved)

Run this cell only if the Gold and ingestion-state tables have not been created. It creates missing tables but does not process documents. The infrastructure owner must then provision the matching triggered Delta Sync index.

```python
from ingestion.config import Config
from ingestion.run import build_pipeline

assert ready_for_ingestion, "Complete Cell 4 first"
build_pipeline(Config.from_env(), spark=spark, client=client, initialize_tables=True)
print("Gold and ingestion-state tables initialized.")
```

## Cell 6 — Run actual ingestion

Run once the approved manifest, tables, OCR usage and matching Vector Search index are ready. This is the same entrypoint as `python ingestion/run.py`.

```python
assert ready_for_ingestion, "Complete Cell 4 first"
client.vector_search_indexes.get_index(os.environ["VECTOR_SEARCH_INDEX"])
status = main([])
assert status == 0, f"Ingestion reported failure (exit code {status}); inspect logs"
```

## Cell 7 — Verify Gold output (read-only)

```python
gold = spark.table(os.environ["GOLD_TABLE"])
gold.selectExpr(
    "count(*) AS chunk_count",
    "count(DISTINCT chunk_id) AS unique_chunks",
    "min(size(embedding)) AS min_embedding_dimension",
    "max(size(embedding)) AS max_embedding_dimension"
).show()
```

## Cell 8 — Run again without any source changes

```python
assert main([]) == 0
```

The second run should report `published: 0` and unchanged documents. A previous pending index synchronization may still be retried.

## Optional cell — Retry pending index synchronization only

```python
assert main(["--sync-only"]) == 0
```

## Alternative: scratch-only ingestion test without Vector Search

Use these cells instead of Cells 4–8 while the production manifest and index are unavailable. They use the imported refactored reader, OCR, token-bound chunker and BGE embedding service on up to three approved pilot documents. They save only to new, uniquely named scratch Gold resources using the proven SQL CTAS method. This is not the production incremental job or an access-controlled retrieval dataset. Confirm the scratch table/volume is restricted to approved pilot users; never index these test outputs. No existing Bronze/Gold tables are modified.

### Scratch Cell A — Select a small sample from the existing Bronze file state

```python
from pyspark.sql import functions as F
from databricks.sdk import WorkspaceClient

client = WorkspaceClient()
bronze_root = "/Volumes/wholesale_ingest_dev/bronze_sharepoint_monarchv1/rttrading_operations_files/Gen Dispatch Documents"
tracking_table = "wholesale_ingest_dev.bronze_sharepoint_monarchv1.sharepoint_file_state"
sample_limit = 3
max_bytes = 10 * 1024 * 1024

sample = (
    spark.table(tracking_table)
    .filter(F.col("is_active") == True)
    .withColumn("path", F.regexp_replace("bronze_path", "^dbfs:", ""))
    .filter(F.col("path").startswith(bronze_root + "/"))
    .filter(F.lower("path").rlike(r"\.(pdf|docx|xlsx|xlsm|pptx)$"))
    .filter(F.col("size_bytes").between(1, max_bytes))
    .select("source_key", "path", "sha256", "size_bytes")
    .orderBy("size_bytes", "path")
    .limit(sample_limit)
    .collect()
)
print("Selected documents:", len(sample))
assert sample, "No approved sample files matched the Bronze path"
```

### Scratch Cell B — Run the imported extraction, OCR, chunking and embedding classes

This invokes the same live managed OCR and BGE services as the ingestion pipeline. Run only for the approved test sample.

```python
from contextlib import closing
import hashlib
import posixpath
import json
from ingestion.readers.document_reader import DocumentReader
from ingestion.ocr.managed_ocr import ManagedOCR
from ingestion.chunking.token_budget import TokenBudget
from ingestion.chunking.contracts import chunk_text, digest
from ingestion.embeddings.service import EmbeddingService

reader = DocumentReader(ManagedOCR(spark, enabled=True).extract)
embedder = EmbeddingService(client, "databricks-bge-large-en", 1024, 100)
scratch_rows = []
scratch_errors = []
for row in sample:
    try:
        path = row.path
        assert path.startswith(bronze_root + "/") and posixpath.normpath(path) == path
        response = client.files.download(path)
        with closing(response.contents) as stream:
            data = stream.read(max_bytes + 1)
        assert 0 < len(data) <= max_bytes
        if row.sha256:
            assert hashlib.sha256(data).hexdigest() == row.sha256.lower(), "Source hash mismatch"
        original_chunks = reader.read(path[len(bronze_root) + 1:], data)
        chunks = [
            segment
            for i, chunk in enumerate(original_chunks)
            for segment in TokenBudget.split(chunk, chunk_text(chunk), i)
        ]
        texts = [chunk_text(chunk) for chunk in chunks]
        vectors = embedder.embed(texts)
        assert len(chunks) == len(vectors)
        doc_rows = []
        for i, (chunk, vector) in enumerate(zip(chunks, vectors)):
            doc_rows.append((
                digest([path, i]), path, i,
                json.dumps(chunk, ensure_ascii=False, allow_nan=False),
                vector,
            ))
        scratch_rows.extend(doc_rows)
        print("Processed document:", len(chunks), "chunks")
    except Exception as exc:
        scratch_errors.append(type(exc).__name__)
        print("Document failed:", type(exc).__name__)

print("Chunks and embeddings ready:", len(scratch_rows))
print("Failed documents:", len(scratch_errors))
assert scratch_rows, "No chunks generated"
assert not scratch_errors, "Fix the sample errors before publishing test output"
```

### Scratch Cell C — Save chunks JSON and embeddings in a new scratch Gold table

Run only if scratch storage has been approved and restricted. These are test artifacts, not production Gold or a Vector Search index. This creates new uniquely named resources, never overwrites an earlier run.

```python
from uuid import uuid4
from io import BytesIO

assert scratch_rows and not scratch_errors, "Complete Scratch Cell B first"
run_id = uuid4().hex[:12]
scratch_dir = f"/Volumes/wholesale_gold_rag_dev/rag_solution/chunk_data/scratch/refactored_test_{run_id}"
scratch_json = scratch_dir + "/chunks.json"
scratch_table = f"wholesale_gold_rag_dev.rag_solution.scratch_refactored_ingestion_{run_id}"

client.files.create_directory(scratch_dir)
payload = json.dumps({"chunks": [json.loads(row[3]) for row in scratch_rows]}, ensure_ascii=False).encode("utf-8")
client.files.upload(scratch_json, BytesIO(payload), overwrite=False)
with closing(client.files.download(scratch_json).contents) as stream:
    assert stream.read() == payload, "Scratch JSON readback mismatch"

df = spark.createDataFrame(
    scratch_rows,
    "chunk_id string, source_path string, chunk_number long, chunk_json string, embedding array<float>"
)
view = f"scratch_refactored_{run_id}"
df.createOrReplaceTempView(view)
try:
    spark.sql(f"CREATE TABLE {scratch_table} USING DELTA AS SELECT * FROM {view}")
finally:
    spark.catalog.dropTempView(view)

saved = spark.table(scratch_table)
saved.selectExpr(
    "count(*) AS chunk_count",
    "count(DISTINCT chunk_id) AS unique_chunks",
    "min(size(embedding)) AS min_dimension",
    "max(size(embedding)) AS max_dimension"
).show()
assert saved.count() == len(scratch_rows)
print("PASS - scratch chunks and embeddings saved")
print("Gold JSON:", scratch_json)
print("Gold Delta table:", scratch_table)
```

No Vector Search endpoint or production manifest is required for these scratch component tests. They do not verify the real incremental ledger, ACL filtering, or index synchronization.

