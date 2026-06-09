"""
NetworkX-based graph memory for job application errors.
Nodes: ATS platforms, companies, error categories, form fields.
Persists to storage/error_graph.json between runs.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import networkx as nx

from models.schemas import ApplicationStatus, ErrorCategory

if TYPE_CHECKING:
    from models.schemas import JobApplication

GRAPH_PATH = Path("storage/error_graph.json")


class ErrorGraph:
    def __init__(self, graph_path: Path | str = GRAPH_PATH) -> None:
        self.graph_path = Path(graph_path)
        self.g: nx.DiGraph = nx.DiGraph()
        self.load()

    # ─────────────────────────────────────────────
    # Node helpers
    # ─────────────────────────────────────────────

    def _ensure_ats_node(self, ats_type: str) -> None:
        if not self.g.has_node(ats_type):
            self.g.add_node(ats_type, node_type="ats_platform",
                            success_count=0, fail_count=0, field_fixes={})

    def _ensure_company_node(self, company: str) -> None:
        if not self.g.has_node(company):
            self.g.add_node(company, node_type="company",
                            success_count=0, fail_count=0)

    def _ensure_error_node(self, category: ErrorCategory) -> None:
        key = category.value
        if not self.g.has_node(key):
            self.g.add_node(key, node_type="error_category",
                            count=0, last_seen="")

    def _ensure_field_node(self, ats_type: str, field_name: str) -> str:
        key = f"{ats_type}::{field_name}"
        if not self.g.has_node(key):
            self.g.add_node(key, node_type="form_field",
                            ats_type=ats_type, field_name=field_name,
                            learned_value="", occurrence_count=0)
        return key

    # ─────────────────────────────────────────────
    # Core recording
    # ─────────────────────────────────────────────

    def record_result(
        self,
        app: "JobApplication",
        ats_type: str,
        error_category: Optional[ErrorCategory],
    ) -> None:
        """Record a single application result into the graph."""
        company = app.job.company
        succeeded = app.status == ApplicationStatus.APPLIED

        self._ensure_ats_node(ats_type)
        self._ensure_company_node(company)

        # Company → ATS edge
        if not self.g.has_edge(company, ats_type):
            self.g.add_edge(company, ats_type, edge_type="uses", weight=0)
        self.g[company][ats_type]["weight"] += 1

        if succeeded:
            self.g.nodes[ats_type]["success_count"] += 1
            self.g.nodes[company]["success_count"] += 1
        else:
            self.g.nodes[ats_type]["fail_count"] += 1
            self.g.nodes[company]["fail_count"] += 1

            if error_category:
                self._ensure_error_node(error_category)
                err_key = error_category.value
                self.g.nodes[err_key]["count"] += 1
                self.g.nodes[err_key]["last_seen"] = datetime.utcnow().isoformat()

                # ATS → error_category edge
                if not self.g.has_edge(ats_type, err_key):
                    self.g.add_edge(ats_type, err_key, edge_type="failed_with", weight=0)
                self.g[ats_type][err_key]["weight"] += 1

    def record_field_fix(self, ats_type: str, field_name: str, value: str) -> None:
        """Store a learned field value for a given ATS platform."""
        self._ensure_ats_node(ats_type)
        field_key = self._ensure_field_node(ats_type, field_name)

        self.g.nodes[field_key]["learned_value"] = value
        self.g.nodes[field_key]["occurrence_count"] += 1

        if not self.g.has_edge(ats_type, field_key):
            self.g.add_edge(ats_type, field_key, edge_type="requires_field", weight=0)
        self.g[ats_type][field_key]["weight"] += 1

        # Also cache in the ats node for fast lookup
        self.g.nodes[ats_type]["field_fixes"][field_name] = value

    # ─────────────────────────────────────────────
    # Querying
    # ─────────────────────────────────────────────

    def get_failing_ats_platforms(
        self, min_failures: int = 3, min_fail_rate: float = 0.8
    ) -> list[str]:
        """Return ATS platforms with consistently high failure rates."""
        results = []
        for node, data in self.g.nodes(data=True):
            if data.get("node_type") != "ats_platform":
                continue
            total = data["success_count"] + data["fail_count"]
            if total >= min_failures:
                fail_rate = data["fail_count"] / total
                if fail_rate >= min_fail_rate:
                    results.append(node)
        return results

    def get_field_overrides(self, ats_type: str) -> dict[str, str]:
        """Return learned field values for a given ATS platform."""
        if not self.g.has_node(ats_type):
            return {}
        return dict(self.g.nodes[ats_type].get("field_fixes", {}))

    def get_graph_summary(self) -> dict:
        """Return a serializable summary for the LLM prompt."""
        ats_stats: list[dict] = []
        error_stats: list[dict] = []
        company_stats: list[dict] = []

        for node, data in self.g.nodes(data=True):
            ntype = data.get("node_type")
            if ntype == "ats_platform":
                total = data["success_count"] + data["fail_count"]
                ats_stats.append({
                    "platform": node,
                    "success": data["success_count"],
                    "fail": data["fail_count"],
                    "total": total,
                    "fail_rate": round(data["fail_count"] / total, 2) if total else 0,
                    "field_fixes": data.get("field_fixes", {}),
                })
            elif ntype == "error_category":
                error_stats.append({
                    "category": node,
                    "count": data["count"],
                    "last_seen": data["last_seen"],
                })
            elif ntype == "company":
                total = data["success_count"] + data["fail_count"]
                if data["fail_count"] >= 2:
                    company_stats.append({
                        "company": node,
                        "success": data["success_count"],
                        "fail": data["fail_count"],
                        "fail_rate": round(data["fail_count"] / total, 2) if total else 0,
                    })

        total_apps = sum(d["success_count"] + d["fail_count"]
                         for _, d in self.g.nodes(data=True)
                         if d.get("node_type") == "ats_platform")
        total_success = sum(d["success_count"]
                            for _, d in self.g.nodes(data=True)
                            if d.get("node_type") == "ats_platform")

        return {
            "total_applications": total_apps,
            "overall_success_rate": round(total_success / total_apps, 2) if total_apps else 0,
            "ats_platforms": sorted(ats_stats, key=lambda x: x["fail_rate"], reverse=True),
            "error_categories": sorted(error_stats, key=lambda x: x["count"], reverse=True),
            "high_fail_companies": sorted(company_stats, key=lambda x: x["fail_rate"], reverse=True)[:10],
            "graph_nodes": self.g.number_of_nodes(),
            "graph_edges": self.g.number_of_edges(),
        }

    # ─────────────────────────────────────────────
    # Persistence
    # ─────────────────────────────────────────────

    def save(self) -> None:
        """Serialize graph to JSON."""
        self.graph_path.parent.mkdir(parents=True, exist_ok=True)
        data = nx.node_link_data(self.g)
        with open(self.graph_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, default=str)

    def load(self) -> None:
        """Deserialize graph from JSON. No-op if file doesn't exist."""
        if not self.graph_path.exists():
            return
        try:
            with open(self.graph_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.g = nx.node_link_graph(data, directed=True)
            # Ensure field_fixes dicts are real dicts (JSON deserializes them correctly)
        except Exception:
            self.g = nx.DiGraph()
