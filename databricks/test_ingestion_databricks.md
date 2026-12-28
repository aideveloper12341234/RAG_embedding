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

Stop here and share the output. This cell does not create or modify anything. Reuse the existing table only if its columns and authoritative access/version/deletion semantics match; otherwise use an approved compatibility view. Do not supply an invented endpoint.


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

assert main(["--check-config"]) == 0, "Fix configuration before proceeding"

required = {"document_id", "source_version", "path", "acl_json", "arrival_status", "confirmed_deleted"}
manifest = spark.table(os.environ["BRONZE_MANIFEST_TABLE"])
assert required.issubset(manifest.columns), f"Manifest missing columns: {required - set(manifest.columns)}"
print("Bronze manifest schema available.")
```

Stop if the manifest or approved endpoint is missing. The upstream engineer owns the manifest and infrastructure engineer owns endpoint/index provisioning. Do not fabricate ACLs or fallback to production resources.

## Cell 5 — First-time initialization (only if new table creation is approved)

Run this cell only if the Gold and ingestion-state tables have not been created. It creates missing tables but does not process documents. The infrastructure owner must then provision the matching triggered Delta Sync index.

```python
from ingestion.config import Config
from ingestion.run import build_pipeline

assert main(["--check-config"]) == 0
build_pipeline(Config.from_env(), spark=spark, client=client, initialize_tables=True)
print("Gold and ingestion-state tables initialized.")
```

## Cell 6 — Run actual ingestion

Run once the approved manifest, tables, OCR usage and matching Vector Search index are ready. This is the same entrypoint as `python ingestion/run.py`.

```python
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

