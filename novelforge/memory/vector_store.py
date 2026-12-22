"""scene_vec 向量存取 + 暴力余弦检索（§06.4.3 向量召回回退实现）。

§06 设计指向 sqlite-vec(vec0) 虚表；但它是可选加载扩展，未必安装。本实现用
v15 的 scene_vec 普通表把 embedding 以 JSON 存，召回时把候选行 embedding 取回
内存做暴力余弦——单库场景量有界（百~数千），暴力足够且零依赖。

未来快路替换：若 sqlite-vec 可用，可在 upsert/search 内改走 vec0 KNN，
scene_vec 表契约与调用方签名保持不变。
"""
from __future__ import annotations

from collections.abc import Iterable
import json
import sqlite3

from .embedding import Embedder, cosine

_UPSERT_SCENE_VEC_SQL = (
    "INSERT INTO scene_vec(scene_id, chapter, dim, vec_json, model, version)"
    " VALUES(?,?,?,?,?,?)"
    " ON CONFLICT(scene_id) DO UPDATE SET"
    "   chapter=excluded.chapter, dim=excluded.dim, vec_json=excluded.vec_json,"
    "   model=excluded.model, version=excluded.version,"
    "   created_at=datetime('now')"
)

_UPDATE_SCENE_META_SQL = (
    "UPDATE l2_scenes SET embedding_model=?, embedding_dim=?,"
    " embedding_version=?, indexed_at=datetime('now') WHERE id=?"
)


class SceneVectorStore:
    """L2 场景摘要的向量索引。embedder 负责文本→向量；本类只管存取与检索。"""

    def __init__(self, conn: sqlite3.Connection, embedder: Embedder) -> None:
        self._conn = conn
        self._emb = embedder

    def upsert(self, scene_id: str, chapter: int, text: str) -> dict[str, object]:
        """为某场景写入/更新 embedding，并返回实际落库的模型元数据。"""
        vec = self._emb.embed([text])[0]
        dim = len(vec)
        if dim <= 0:
            raise ValueError("embedding 返回空向量")
        self._conn.execute(
            _UPSERT_SCENE_VEC_SQL,
            (scene_id, chapter, dim, json.dumps(vec),
             self._emb.name, self._emb.version),
        )
        self._conn.execute(
            _UPDATE_SCENE_META_SQL,
            (self._emb.name, dim, self._emb.version, scene_id),
        )
        return {"dim": dim, "model": self._emb.name, "version": self._emb.version}

    def upsert_batch(
        self,
        items: Iterable[tuple[str, int, str]],
        *,
        batch_size: int = 64,
    ) -> int:
        """分批为多个场景写入/更新 embedding 与元数据（在调用方事务内执行）。

        Parameters
        ----------
        items:
            ``(scene_id, chapter, text)`` 三元组序列。
        batch_size:
            每批传给 ``embedder.embed()`` 的最大条数，须为正整数。

        Returns
        -------
        实际写入的场景总数。
        """
        if isinstance(batch_size, bool) or batch_size <= 0:
            raise ValueError("batch_size 必须为正整数")
        records = list(items)
        if not records:
            return 0

        indexed = 0
        for start in range(0, len(records), batch_size):
            chunk = records[start : start + batch_size]
            texts = [text for _, _, text in chunk]
            vecs = self._emb.embed(texts)
            if len(vecs) != len(chunk):
                raise ValueError(
                    f"embedding 返回数量不匹配：期望 {len(chunk)}，实际 {len(vecs)}"
                )
            model_name = self._emb.name
            model_version = self._emb.version
            vec_rows: list[tuple[object, ...]] = []
            scene_rows: list[tuple[object, ...]] = []
            for (scene_id, chapter, _text), vec in zip(chunk, vecs):
                dim = len(vec)
                if dim <= 0:
                    raise ValueError("embedding 返回空向量")
                vec_rows.append(
                    (scene_id, chapter, dim, json.dumps(vec), model_name, model_version)
                )
                scene_rows.append((model_name, dim, model_version, scene_id))
            self._conn.executemany(_UPSERT_SCENE_VEC_SQL, vec_rows)
            self._conn.executemany(_UPDATE_SCENE_META_SQL, scene_rows)
            indexed += len(chunk)
        return indexed

    def search(self, query: str, as_of: int, limit: int = 8) -> list[tuple[str, float]]:
        """返回 [(scene_id, cosine_score), ...]，按分数降序，最多 limit 条。

        只检索 chapter<=as_of 的场景（防剧透，与硬召回 as-of 语义一致）。
        维度不匹配的旧向量（换过 embedder）跳过，不污染结果。
        """
        qvec = self._emb.embed([query])[0]
        rows = self._conn.execute(
            "SELECT v.scene_id, v.dim, v.vec_json, v.model, v.version,"
            " s.embedding_model, s.embedding_dim, s.embedding_version, s.indexed_at"
            " FROM scene_vec v JOIN l2_scenes s ON s.id=v.scene_id"
            " WHERE v.chapter<=?",
            (as_of,),
        ).fetchall()
        scored: list[tuple[str, float]] = []
        for r in rows:
            if (
                r["dim"] != self._emb.dim
                or (r["model"] or "") != self._emb.name
                or (r["version"] or "") != self._emb.version
                or r["embedding_dim"] != r["dim"]
                or (r["embedding_model"] or "") != (r["model"] or "")
                or (r["embedding_version"] or "") != (r["version"] or "")
                or not r["indexed_at"]
            ):
                continue
            try:
                vec = json.loads(r["vec_json"])
            except Exception:
                continue
            scored.append((r["scene_id"], cosine(qvec, vec)))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:limit]
