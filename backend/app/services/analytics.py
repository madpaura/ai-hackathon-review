"""Embeddings, clustering, similarity, ranking and outlier detection over all ideas."""
from __future__ import annotations

import hashlib
import logging
import statistics

import numpy as np
from sqlalchemy import select

from .. import settings_store
from ..db import SessionLocal
from ..llm.base import LLMError
from ..llm.factory import embedding_provider, get_llm
from ..models import Idea
from . import fields, jobs, prompts, taxonomy

log = logging.getLogger(__name__)


def idea_text(idea: Idea) -> str:
    r = lambda role: fields.by_role(idea, role)  # noqa: E731
    parts = [idea.ai_title, idea.ai_summary, r("problem"), r("users"), r("impact"), r("plan"),
             *(v for _, v in fields.unroled_long(idea)), " ".join(idea.ai_keywords or []), r("keywords")]
    return "\n".join(p for p in parts if p)


def _local_embeddings(texts: list[str]) -> np.ndarray:
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer
    vec = TfidfVectorizer(stop_words="english", ngram_range=(1, 2), min_df=1, max_features=20000, sublinear_tf=True)
    X = vec.fit_transform(texts)
    n_comp = min(64, X.shape[0] - 1, X.shape[1] - 1)
    if n_comp >= 2:
        X = TruncatedSVD(n_components=n_comp, random_state=0).fit_transform(X)
    else:
        X = X.toarray()
    return X


def embed_all(ideas: list[Idea]) -> np.ndarray:
    texts = [idea_text(i) or i.project_id for i in ideas]
    try:
        p, provider_name = embedding_provider()
    except LLMError as e:
        log.warning("embedding connection unusable (%s); using local TF-IDF", e)
        p, provider_name = None, "local"
    if p is not None:
        try:
            todo = []
            for i, t in zip(ideas, texts):
                h = hashlib.sha256(f"{provider_name}|{t}".encode()).hexdigest()
                if i.embedding_hash != h or not i.embedding:
                    todo.append((i, t, h))
            for k in range(0, len(todo), 64):
                batch = todo[k:k + 64]
                vecs = p.embed([t for _, t, _ in batch])
                for (i, _, h), v in zip(batch, vecs):
                    i.embedding, i.embedding_hash = v, h
            return np.array([i.embedding for i in ideas], dtype=float)
        except (LLMError, NotImplementedError) as e:
            log.warning("embedding provider %s failed (%s); using local TF-IDF", provider_name, e)
    return _local_embeddings(texts)


def _embedding_source() -> str:
    try:
        return embedding_provider()[1]
    except LLMError:
        return "local TF-IDF"


def _normalize(X: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(X, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return X / norms


def cluster(X: np.ndarray) -> np.ndarray:
    n = X.shape[0]
    if n < 4:
        return np.zeros(n, dtype=int)
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score
    best, best_labels = -1.0, np.zeros(n, dtype=int)
    for k in range(2, min(12, n // 2) + 1):
        labels = KMeans(n_clusters=k, n_init=10, random_state=0).fit_predict(X)
        if len(set(labels)) < 2:
            continue
        s = silhouette_score(X, labels, metric="cosine")
        if s > best:
            best, best_labels = s, labels
    return best_labels


def name_clusters(ideas: list[Idea], labels: np.ndarray) -> dict[int, str]:
    groups: dict[int, list[Idea]] = {}
    for i, lab in zip(ideas, labels):
        groups.setdefault(int(lab), []).append(i)
    blocks, ctx = [], {}
    for cid, members in sorted(groups.items()):
        lines = [f"- {m.title} | {', '.join((m.ai_keywords or [])[:6])}" for m in members[:15]]
        blocks.append(f"### Cluster {cid} ({len(members)} ideas)\n" + "\n".join(lines))
        ctx[cid] = " ".join(idea_text(m) for m in members[:15])
    with SessionLocal() as db:
        pv = prompts.active(db, "cluster_names")
    try:
        data = get_llm().json(pv.system, prompts.render(pv.template, clusters="\n\n".join(blocks)),
                              prompts.CLUSTER_SCHEMA, task="cluster_names", fast=True, ctx={"clusters": ctx})
        names = {int(c["cluster_id"]): c["label"] for c in data.get("clusters", []) if "cluster_id" in c}
    except LLMError as e:
        log.warning("cluster naming failed: %s", e)
        names = {}
    return {cid: names.get(cid) or f"Cluster {cid + 1}" for cid in groups}


def run(force_themes: bool = False, themes: bool = True, similarity: bool = True) -> dict:
    """Recompute themes/clusters, similarity, ranks and outliers for all active ideas.

    themes=False keeps every idea's current theme; similarity=False keeps the current similar-ideas and
    duplicate flags (and skips embeddings). Ranking always runs: it is cheap and makes no AI calls.
    """
    dup_threshold = float(settings_store.get("duplicate_threshold") or 0.85)
    top_pct = float(settings_store.get("tier_top_pct") or 20)
    bottom_pct = float(settings_store.get("tier_bottom_pct") or 20)
    with SessionLocal() as db:
        ideas = list(db.scalars(select(Idea).where(Idea.status != "WITHDRAWN").order_by(Idea.id)))
        n = len(ideas)
        if n == 0:
            return {"ideas": 0}
        use_themes = taxonomy.enabled(db)
        need_vectors = similarity or (themes and not use_themes)
        X = _normalize(embed_all(ideas)) if need_vectors else None
        if need_vectors:
            jobs.job_log(f"Embeddings for {n} ideas via {_embedding_source()}")
        theme_stats = None
        if themes and use_themes:
            db.commit()  # keep embeddings; classification writes through its own sessions
            theme_stats = taxonomy.classify(force=force_themes)
            db.expire_all()
            jobs.job_log(f"Themes: {theme_stats['classified']} classified, {theme_stats['unchanged']} unchanged"
                         + (f", {theme_stats['failed']} failed" if theme_stats["failed"] else ""),
                         "warning" if theme_stats["failed"] else "info")
            for e in theme_stats["errors"]:
                jobs.job_log(f"Themes: {e}", "warning")
        elif themes:
            labels = cluster(X)
            names = name_clusters(ideas, labels)
            jobs.job_log(f"Automatic clustering: {len(set(labels.tolist()))} clusters")
            for idx, i in enumerate(ideas):
                i.cluster_id, i.cluster_label = int(labels[idx]), names[int(labels[idx])]
                i.theme_secondary, i.theme_confidence, i.theme_reason, i.theme_hash = "", None, "", ""
        # theme sizes from whatever labels the ideas now carry
        size_of: dict[str, int] = {}
        for i in ideas:
            size_of[i.cluster_label or ""] = size_of.get(i.cluster_label or "", 0) + 1
        for i in ideas:
            i.cluster_size = size_of[i.cluster_label or ""]
        if similarity:
            S = X @ X.T
            np.fill_diagonal(S, -1)
            for idx, idea in enumerate(ideas):
                order = np.argsort(-S[idx])[:5] if n > 1 else []
                idea.similar = [{"id": ideas[j].id, "project_id": ideas[j].project_id, "title": ideas[j].title,
                                 "similarity": round(float(S[idx, j]), 3)} for j in order]
                if n > 1:
                    j = int(order[0])
                    idea.nearest_idea_id, idea.max_similarity = ideas[j].id, round(float(S[idx, j]), 3)
                else:
                    idea.nearest_idea_id, idea.max_similarity = None, None
            # Duplicates: absolute threshold (calibrated for semantic embeddings) OR, for any embedding type,
            # a mutual-nearest pair whose similarity is a clear outlier among all nearest-neighbour similarities.
            nn = S.max(axis=1) if n > 1 else np.zeros(n)
            nn_mean, nn_sd = (float(nn.mean()), float(nn.std())) if n > 2 else (1.0, 0.0)
            for idx, idea in enumerate(ideas):
                if n < 2:
                    idea.duplicate_flag = False
                    continue
                j = int(np.argmax(S[idx]))
                mutual = int(np.argmax(S[j])) == idx
                outlier = nn_sd > 0 and nn[idx] >= nn_mean + 2 * nn_sd and nn[idx] >= 0.3
                idea.duplicate_flag = bool(nn[idx] >= dup_threshold or (mutual and outlier))
            jobs.job_log(f"Similarity: {sum(i.duplicate_flag for i in ideas)} possible duplicate(s) "
                         f"(threshold {dup_threshold})")

        scored = [i for i in ideas if i.ai_score is not None]
        vals = [i.ai_score for i in scored]
        mean = statistics.fmean(vals) if vals else 0
        sd = statistics.pstdev(vals) if len(vals) > 1 else 0
        scored.sort(key=lambda i: (-i.ai_score, i.id))
        m = len(scored)
        for r, idea in enumerate(scored, 1):
            idea.prev_rank = idea.rank_overall
            idea.rank_overall = r
            idea.percentile = round(100.0 * (m - r) / (m - 1), 1) if m > 1 else 100.0
            idea.tier = "Top" if idea.percentile >= 100 - top_pct else "Bottom" if idea.percentile <= bottom_pct else "Middle"
            idea.z_score = round((idea.ai_score - mean) / sd, 2) if sd else 0.0
            crit = [v.get("score") for v in (idea.ai_scores or {}).values() if isinstance(v, dict)
                    and isinstance(v.get("score"), (int, float))]
            flags = []
            if idea.z_score >= 1.75:
                flags.append("high")
            elif idea.z_score <= -1.75:
                flags.append("low")
            if len(crit) > 2 and statistics.pstdev(crit) >= 2.5:
                flags.append("inconsistent")
            idea.outlier_flag = ",".join(flags)
        for i in ideas:
            if i.ai_score is None:
                i.rank_overall = i.percentile = i.z_score = None
                i.tier, i.outlier_flag = "", ""
        by_cluster: dict[int, list[Idea]] = {}
        for i in scored:
            by_cluster.setdefault(i.cluster_id, []).append(i)
        for members in by_cluster.values():
            for r, i in enumerate(members, 1):  # already sorted by score
                i.rank_in_cluster = r
        db.commit()
        jobs.job_log(f"Ranking: {m} scored ideas ranked; {sum(1 for i in ideas if i.tier == 'Top')} top tier, "
                     f"{sum(1 for i in ideas if i.outlier_flag)} outlier(s)")
        out = {"ideas": n, "scored": m, "clusters": len(size_of), "duplicates": sum(i.duplicate_flag for i in ideas)}
        if theme_stats is not None:
            out["themes"] = theme_stats
        return out
