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

The embeddings remain in the notebook variable `embedded_chunks`.
