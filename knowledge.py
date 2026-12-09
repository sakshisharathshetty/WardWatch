"""ChromaDB knowledge base for WardWatch: patient records + clinical guidelines.

Rebuilt in memory at every start-up. Uses ChromaDB's built-in embedding model
(all-MiniLM-L6-v2), so no cloud service is needed.
"""
import re
from pathlib import Path

import chromadb

DATA = Path(__file__).parent / "data"
GUIDELINES_DIR = DATA / "guidelines"


class KnowledgeBase:
    def __init__(self):
        self.client = chromadb.EphemeralClient()
        for name in ("patient_records", "guidelines"):
            try:
                self.client.delete_collection(name)
            except Exception:
                pass
        self.records = self.client.create_collection("patient_records", metadata={"hnsw:space": "cosine"})
        self.guides = self.client.create_collection("guidelines", metadata={"hnsw:space": "cosine"})
        self.guideline_files = {}

    # ---------- loading ----------
    def add_patient(self, patient: dict):
        paras = patient.get("history") or []
        if isinstance(paras, str):
            paras = [p.strip() for p in re.split(r"\n\s*\n", paras) if p.strip()]
        if not paras:
            return
        self.records.upsert(
            ids=[f"{patient['id']}-{i}" for i in range(len(paras))],
            documents=paras,
            metadatas=[{"patient_id": patient["id"], "source": f"{patient['name']} - record {i + 1}"}
                       for i in range(len(paras))],
        )

    def remove_patient(self, patient_id: str):
        self.records.delete(where={"patient_id": patient_id})

    def load_guidelines(self):
        ids, docs, metas = [], [], []
        for path in sorted(GUIDELINES_DIR.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            self.guideline_files[path.name] = text
            title = path.stem
            m = re.search(r"^#\s+(.+)$", text, re.M)
            if m:
                title = m.group(1).strip()
            for i, part in enumerate(re.split(r"^##\s+", text, flags=re.M)[1:]):
                heading, _, body = part.partition("\n")
                body = body.strip()
                if not body:
                    continue
                ids.append(f"{path.stem}-{i}")
                docs.append(f"{title} - {heading.strip()}: {body}")
                metas.append({"file": path.name, "source": f"{path.name} › {heading.strip()}"})
        if ids:
            self.guides.upsert(ids=ids, documents=docs, metadatas=metas)

    def count(self) -> int:
        return self.records.count() + self.guides.count()

    # ---------- search ----------
    def search(self, patient_id: str | None, question: str, n_records: int = 2, n_guides: int = 3) -> list:
        out = []
        if patient_id:
            have = len(self.records.get(where={"patient_id": patient_id})["ids"])
            if have:
                r = self.records.query(query_texts=[question], n_results=min(n_records, have),
                                       where={"patient_id": patient_id})
                out += self._rows(r, "patient_record")
        n = min(n_guides, self.guides.count())
        if n:
            g = self.guides.query(query_texts=[question], n_results=n)
            out += self._rows(g, "guideline")
        return out

    @staticmethod
    def _rows(res, kind):
        rows = []
        for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
            rows.append({
                "kind": kind,
                "source": meta.get("source", ""),
                "text": doc,
                "similarity": round(max(0.0, 1 - float(dist)), 3),
            })
        return rows
