import json
from pathlib import Path
from app.embeddings.embedding import Embedding
from app.storage.vector_store import VectorStore


class IndexRunError(ValueError):
    def __init__(self, message, skips, stage):
        super().__init__(message)
        self.skips = skips
        self.stage = stage


class Indexer:
    def __init__(self, embedding=None, store=None):
        self.__embedding = embedding or Embedding()
        self.__store = store or VectorStore()
    def index(self, path, *, authoritative=False):
        if not authoritative: raise ValueError('Confirm complete extraction with --authoritative')
        raw = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(raw, dict) or not isinstance(raw.get('chunks'), list): raise ValueError('Expected {"chunks": [...]}')
        chunks = raw['chunks']
        extraction_skips = raw.get('skipped_documents', [])
        if not isinstance(extraction_skips, list) or any(
            not isinstance(entry, dict) or not all(
                isinstance(entry.get(key), str) and entry[key].strip()
                for key in ('source_id', 'reason'))
            for entry in extraction_skips
        ):
            raise ValueError('Invalid skipped_documents entries')
        skips = [dict(entry, stage='extraction') for entry in extraction_skips]
        try:
            prepared = self.__embedding.encode(chunks=chunks)
        except Exception as exc:
            raise IndexRunError(str(exc), skips, 'preparation') from exc
        skips.extend(prepared['skipped'])
        if not prepared['records'] or prepared['skipped']:
            raise IndexRunError('Coverage incomplete: empty corpus or textless chunks', skips, 'preparation')
        try:
            result = self.__store.execute('publish', model=prepared['model'],
                                          records=prepared['records'], embed=lambda text: self.__embedding.encode(text)['vectors'][0])
        except Exception as exc:
            raise IndexRunError(str(exc), skips, 'publication') from exc
        if isinstance(result, dict):
            result.update(processed_documents=len({item['source_id'] for item in prepared['records']}),
                          skips=skips)
        return result
